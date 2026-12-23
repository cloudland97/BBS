"""Market background loops: market_loop, ark_loop, rate_alert_loop."""

import asyncio
import logging
import time
from datetime import date as _date
from datetime import datetime, timedelta
from datetime import time as _time

from discord.ext import tasks

from config import (
    BOK_MEETINGS,
    ET,
    FED_MEETINGS,
    KOSPI_CLOSE_CATCHUP_UNTIL_HM,
    KOSPI_CLOSE_HM,
    KOSPI_OPEN_HM,
    KST,
)
from utils import (
    ark_card,
    fetch_ark_trades,
    fetch_market_data,
    get_ark_subscribers,
    get_market_subscribers_for_time,
)
from utils.ark_fetch import check_arkfunds_health, _ark_trades_cache
from utils.cards import ACCENT_MARKET, Card
from utils.i18n import t as _t
from utils.market_format import build_market_card
from utils.market_calendar import (
    get_nasdaq_close_kst,
    get_nasdaq_open_kst,
    get_us_holiday_name,
    is_krx_trading_day,
    is_nasdaq_trading_day,
    refresh_krx_holidays,
)
from utils.market_rates import _RATE_KEY_RE, _last_recorded_rate

from utils.db_storage import (
    has_notification_key,
    mark_notification_sent,
    notification_keys_with_prefix,
)
from utils.decorators import loop_error_handler
from loops.context import (
    LoopContext,
    alert_window_release,
    clear_zero_delivery,
    deliver_or_release,
    within_catchup_horizon,
    within_window,
)

# Hard timeout for the ark_loop body to prevent indefinite hangs.
# Covers the worst-case stacked timeouts: arkfunds trades+holdings (30s each),
# stockcircle scrape (2x 30s), cathiesark (30s), YF trade prices (many 10s gathered).
_ARK_LOOP_TIMEOUT_SEC = 180
_ARK_SEND_WATCHDOG_SEC = 900

# ark_loop is once-daily, so its 24h heartbeat gap is by design; external monitors
# rely on utils.loop_registry.stale_threshold_sec to scale the staleness limit per loop.

logger = logging.getLogger(__name__)

KR_TIMES = {KOSPI_OPEN_HM, KOSPI_CLOSE_HM}

# Module-level context — set via setup()
_ctx: "LoopContext | None" = None


def setup(ctx: "LoopContext") -> None:
    """Store shared context needed by loops in this module."""
    global _ctx
    _ctx = ctx

    from utils.loop_registry import register, get_definition

    register(market_loop, get_definition("market_loop"))
    register(ark_loop, get_definition("ark_loop"))
    register(rate_alert_loop, get_definition("rate_alert_loop"))


_CLOSE_LABEL = "mkt_label_kospi_close"
# Catch-up retries are spaced and capped so a persistent failure cannot refetch every
# 30 s until KOSPI_CLOSE_CATCHUP_UNTIL_HM (see docs/DECISIONS.md morning catch-up).
_CATCHUP_RETRY_SEC = 300
_CATCHUP_MAX_ATTEMPTS = 6
_ZERO_DELIVERY_GIVE_UP_S = _CATCHUP_MAX_ATTEMPTS * _CATCHUP_RETRY_SEC
_catchup_attempts: dict[str, int] = {}
_catchup_next_try: dict[str, float] = {}


def _note_close_failure(label_key: str, state_key: str, in_catchup: bool) -> None:
    """Refund a catch-up attempt lost to a dropped socket; page once (ERROR reaches Telegram) when the last one fails."""
    if label_key != _CLOSE_LABEL:
        return
    if in_catchup and not _discord_up():
        _catchup_attempts[state_key] = max(_catchup_attempts.get(state_key, 1) - 1, 0)
        return
    if _catchup_attempts.get(state_key, 0) == _CATCHUP_MAX_ATTEMPTS:
        _catchup_attempts[state_key] += 1
        logger.error(
            "market_loop: KOSPI close %s not delivered after %d catch-up attempts",
            state_key,
            _CATCHUP_MAX_ATTEMPTS,
        )


def _discord_up() -> bool:
    """False while the gateway socket is down (same signal as keep_alive_loop); a bot without ``ws`` counts as up."""
    bot = _ctx.bot
    if not hasattr(bot, "ws"):
        return True
    ws = bot.ws
    return ws is not None and ws.open


@tasks.loop(seconds=30)
@loop_error_handler("market_loop")
async def market_loop():
    if _ctx is None:
        return
    now = datetime.now(KST)
    now_et = datetime.now(ET)

    # KRX holidays (Nager.Date, once a day, fail-open) gate KOSPI alerts on real trading days.
    await refresh_krx_holidays(now.year)

    alert_times: dict[str, str] = {}
    if is_krx_trading_day(now.date()):
        alert_times[KOSPI_OPEN_HM] = "mkt_label_kospi_open"
        alert_times[KOSPI_CLOSE_HM] = "mkt_label_kospi_close"
    if is_nasdaq_trading_day(now_et):
        alert_times[get_nasdaq_open_kst()] = "mkt_label_nasdaq_open"
        alert_times[get_nasdaq_close_kst()] = "mkt_label_nasdaq_close"

    us_holiday_name = None
    # The DM goes out at 09:00 KST about tonight's session, whose ET date is today's KST
    # date; now_et at 09:00 KST is still the previous ET evening.
    tonight_et = datetime.combine(now.date(), _time(12), tzinfo=ET)
    if tonight_et.weekday() < 5 and not is_nasdaq_trading_day(tonight_et):
        us_holiday_name = get_us_holiday_name(tonight_et)

    if not alert_times and not us_holiday_name:
        return

    today_key = now.strftime("%Y-%m-%d")

    if us_holiday_name and now.weekday() < 5:
        holiday_state_key = f"{today_key}:us_holiday"
        holiday_dt = now.replace(hour=9, minute=0, second=0, microsecond=0)
        if within_window(now, holiday_dt) and mark_notification_sent("market", holiday_state_key):
            uids = get_market_subscribers_for_time("us")
            holiday_name = us_holiday_name
            result = await deliver_or_release(
                _ctx,
                category="market",
                key=holiday_state_key,
                uids=uids,
                builder=lambda: (
                    "\U0001f4c5 " + _t("nasdaq_closed_holiday").format(name=holiday_name)
                ),
                label="NASDAQ holiday",
                source="market_us",
                claim=False,
                give_up_after_s=_ZERO_DELIVERY_GIVE_UP_S,
            )
            if result.status == "released":
                alert_window_release("market", holiday_state_key)
            elif result.status == "sent":
                logger.info(
                    "NASDAQ holiday alert sent: %s -> %d users",
                    us_holiday_name,
                    result.delivered,
                )

    if not alert_times:
        return

    def _in_catchup(hm: str, label: str) -> bool:
        return label == _CLOSE_LABEL and within_catchup_horizon(
            now, int(hm[:2]), int(hm[3:]), KOSPI_CLOSE_CATCHUP_UNTIL_HM
        )

    # Early exit if no alert_hm falls within current 2-min window or catch-up horizon (saves disk I/O)
    if not any(
        within_window(
            now, now.replace(hour=int(hm[:2]), minute=int(hm[3:]), second=0, microsecond=0)
        )
        or _in_catchup(hm, label)
        for hm, label in alert_times.items()
    ):
        return

    for alert_hm, label_key in alert_times.items():
        h, m = map(int, alert_hm.split(":"))
        alert_dt = now.replace(hour=h, minute=m, second=0, microsecond=0)
        in_catchup = _in_catchup(alert_hm, label_key)
        if not (within_window(now, alert_dt) or in_catchup):
            continue

        state_key = f"{today_key}:{alert_hm}"
        if in_catchup and has_notification_key("market", state_key):
            continue
        if not _discord_up():
            # Leave the key unclaimed so the window or catch-up can still serve it.
            logger.debug("market_loop: discord down, deferring %s", label_key)
            continue
        if in_catchup:
            tries = _catchup_attempts.get(state_key, 0)
            not_yet = time.monotonic() < _catchup_next_try.get(state_key, 0)
            if tries >= _CATCHUP_MAX_ATTEMPTS or not_yet:
                continue
        if not mark_notification_sent("market", state_key):
            continue
        if in_catchup:
            _catchup_attempts[state_key] = tries + 1
            _catchup_next_try[state_key] = time.monotonic() + _CATCHUP_RETRY_SEC
            logger.info("market_loop: catch-up sending %s for %s", label_key, today_key)

        try:
            data = await fetch_market_data(fresh=True)
            is_kr = alert_hm in KR_TIMES
            time_type = "kr" if is_kr else "us"
            uids = get_market_subscribers_for_time(time_type)
            from utils.market_presenters import fetch_market_extras

            treasury = await fetch_market_extras()
            result = await deliver_or_release(
                _ctx,
                category="market",
                key=state_key,
                uids=uids,
                builder=lambda: build_market_card(
                    data,
                    _t(label_key),
                    show_exrate=True,
                    show_rates=True,
                    show_reer=False,
                    treasury=treasury,
                ),
                label="market_scheduled",
                source=f"market_{time_type}",
                claim=False,
                give_up_after_s=_ZERO_DELIVERY_GIVE_UP_S,
            )
        except Exception as e:
            logger.error("market_loop send failed: %s %s", type(e).__name__, e)
            # Fetch never reached the send, so nothing was delivered.
            alert_window_release("market", state_key)
            _note_close_failure(label_key, state_key, in_catchup)
            continue

        if result.status == "released":
            # Release the claim so a failed/undelivered send does not
            # silently skip the alert.
            alert_window_release("market", state_key)
            _note_close_failure(label_key, state_key, in_catchup)
            continue
        if result.status == "gave_up" and label_key == _CLOSE_LABEL and not _discord_up():
            # A socket that drops a few seconds after the check sends to 0 users
            # (2026-11-24), so the close stays open for catch-up instead; with the
            # socket up, 0 users means everyone is DM-blocked and the key stays claimed.
            alert_window_release("market", state_key)
            clear_zero_delivery("market", state_key)
            _note_close_failure(label_key, state_key, in_catchup)
            continue
        if result.status != "sent":
            # gave_up keeps the day key claimed.
            continue

        logger.info("market alert sent: %s (%s) -> %d users", label_key, alert_hm, result.delivered)

        _close_chart: dict[str, tuple[str, str]] = {
            "mkt_label_kospi_close": ("^KS11", "KOSPI"),
            "mkt_label_nasdaq_close": ("^IXIC", "NASDAQ"),
        }
        if label_key in _close_chart:
            chart_symbol, chart_label = _close_chart[label_key]
            try:
                from utils import fetch_yf_history, generate_market_chart
                from utils.delivery import send_dms_file as _send_dms_file
                from utils.market_fetch import pin_history_to_quote

                history = await fetch_yf_history(chart_symbol, "1mo", "1d")
                if history:
                    pin_history_to_quote(
                        chart_symbol, history, (data.get("yf") or {}).get(chart_symbol)
                    )
                    buf = await asyncio.to_thread(
                        generate_market_chart, chart_label, history, "1mo"
                    )
                    if buf is not None:
                        file_bytes = buf.read()
                        delivered = await _send_dms_file(
                            _ctx.bot,
                            uids,
                            f"{chart_symbol.lstrip('^')}_1mo.png",
                            file_bytes,
                            "market_chart",
                        )
                        logger.info(
                            "market close chart sent: %s -> %d/%d users",
                            chart_symbol,
                            delivered,
                            len(uids),
                        )
            except Exception as _chart_err:
                logger.error(
                    "market close chart DM failed (%s): %s %s",
                    chart_symbol,
                    type(_chart_err).__name__,
                    _chart_err,
                )


_ARK_RETRY_LAST_HOUR = 23  # KST hour of the last same-day retry after a failed 20:00 run
_ARK_MAX_AGE_DAYS = 3  # trade dates older than this are never DM'd
_ark_running = False


@tasks.loop(time=_time(20, 0, tzinfo=KST))
@loop_error_handler("ark_loop")
async def ark_loop():
    global _ark_running
    if _ctx is None:
        return
    if _ark_running:
        # A boot catch-up run may still be inside its hourly retries.
        logger.info("ark_loop: a previous run is still retrying, skip")
        return

    from utils.failure_alert import record_failure, record_success

    _ark_running = True
    # Fixed for the whole run: hourly retries that cross the next 20:00 must not switch paths.
    slot = _ark_slot_date()
    try:
        while True:
            try:
                ok = await _ark_loop_body(slot)
            except asyncio.TimeoutError:
                logger.error(
                    "ark_loop aborted: exceeded %ds hard timeout (network stall suspected)",
                    _ARK_LOOP_TIMEOUT_SEC,
                )
                ok = False
            except Exception as e:
                logger.error("ark_loop attempt failed: %s %s", type(e).__name__, e)
                ok = False
            if ok:
                record_success("ARK trades")
                return
            now = datetime.now(KST)
            next_try = (now + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
            if next_try.date() != now.date() or next_try.hour > _ARK_RETRY_LAST_HOUR:
                record_failure(
                    "ARK trades", after_s=0, detail=f"no ARK DM by {now:%H:%M} KST, gave up"
                )
                return
            logger.info("ark_loop: attempt failed, retrying at %s KST", f"{next_try:%H:%M}")
            await asyncio.sleep((next_try - now).total_seconds())
    finally:
        _ark_running = False


def _ark_slot_date() -> _date:
    """KST date of the latest 20:00 slot, so a boot catch-up of a Sunday slot stays weekly."""
    from utils.loop_registry import get_definition, previous_scheduled_run

    hm = get_definition("ark_loop").daily_at or "20:00"
    # The lead keeps a scheduled fire that wakes a moment before 20:00 on its own day.
    return previous_scheduled_run(datetime.now(KST) + timedelta(minutes=10), hm).date()


async def _report_missing_ark_names(tickers: list[str]) -> None:
    """Tell the operator once per ticker about ARK tickers shown without a Korean name."""
    try:
        from utils.ark_names import unknown_ark_tickers
        from utils.tg_notify import notify_missing_ark_names

        new = [
            t
            for t in unknown_ark_tickers(tickers)
            if not has_notification_key("ops", f"ark_name_missing:{t}")
        ]
        # Mark only after Telegram accepted it, so an outage re-reports on the next send.
        if new and await notify_missing_ark_names(new):
            for t in new:
                mark_notification_sent("ops", f"ark_name_missing:{t}")
    except Exception as e:
        logger.warning("missing ARK name report failed: %s %s", type(e).__name__, e)


async def _deliver_ark_day(data: dict, trade_date: str) -> bool:
    """Send one trade date's ARK card; False when it must be retried (send failed or zero delivery)."""
    from utils.ark_format import _merged_day_trades

    await _report_missing_ark_names(
        [
            t[0]
            for t in _merged_day_trades(
                trade_date, data.get("by_etf", {}), data.get("trade_prices", {})
            )
        ]
    )
    result = await deliver_or_release(
        _ctx,
        category="ark",
        key=trade_date,
        uids=get_ark_subscribers(),
        builder=lambda: ark_card(data, traded_only=True),
        label="ARK",
        source="ark",
        give_up_after_s=2 * 60 * 60,
    )
    if result.status == "sent":
        logger.info("ARK alert sent: %s -> %d users", trade_date, result.delivered)
    elif result.status not in ("skipped", "duplicate"):
        logger.error(
            "ARK alert send failed (%s): status=%s delivered=%d",
            trade_date,
            result.status,
            result.delivered,
        )
        return False
    return True


async def _ark_fetch_phase() -> "tuple[bool | None, list[tuple[dict, str]], bool]":
    """Fetch and assemble what to send: (final result or None, [(card data, trade date)] oldest first, ok)."""
    from utils.ark_fetch import _fetch_ark_raw, _fetch_trade_prices
    from utils.db_storage import has_notification_key

    # Force fresh fetch — prevents stale cache from /bbs ARK button presses earlier in the day
    _ark_trades_cache.clear()

    # force: a cached "down" verdict from earlier in the day must not cost this attempt.
    if not await check_arkfunds_health(force=True):
        logger.info("ark_loop: arkfunds.io is down")
        return False, [], False

    data = await fetch_ark_trades()
    dates = data.get("dates", [])
    if not dates:
        logger.warning("ark_loop: ARK fetch returned no trade dates")
        return False, [], False

    latest_trade_date = dates[0]
    today = datetime.now(KST).date()
    try:
        latest = _date.fromisoformat(latest_trade_date)
    except ValueError:
        logger.warning("ark_loop: unparseable trade date %s, skip DM", latest_trade_date)
        return False, [], False  # never DM a garbage key
    # Stale guard: trades older than 3 days are history (e.g. after a bot restart).
    if (today - latest).days > _ARK_MAX_AGE_DAYS:
        logger.info("ark_loop: stale trade date %s, skip DM", latest_trade_date)
        return True, [], True

    # Weekdays before the latest date that never got a DM (an outage day) are sent first.
    gap = [
        d.isoformat()
        for d in (today - timedelta(days=n) for n in range(_ARK_MAX_AGE_DAYS, 0, -1))
        if d.weekday() < 5 and d < latest and not has_notification_key("ark", d.isoformat())
    ]
    ok = True
    sends: list[tuple[dict, str]] = []
    if gap:
        older = await _fetch_ark_raw(
            lookback_days=7, date_selector=lambda ds: sorted(d for d in ds if d in gap)
        )
        if older.get("failed"):
            ok = False
        for trade_date in older.get("dates", []):
            prices = await _fetch_trade_prices(older["by_etf"], [trade_date])
            day = {**data, "dates": [trade_date], "by_etf": older["by_etf"], "trade_prices": prices}
            sends.append((day, trade_date))

    sends.append((data, latest_trade_date))
    return None, sends, ok


async def _ark_weekly_fetch(monday: str, friday: str) -> "tuple[dict, dict] | None":
    """Fetch the week's trades and prices; None when the fetch failed."""
    from utils.ark_fetch import _fetch_ark_raw, _fetch_trade_prices

    raw = await _fetch_ark_raw(
        lookback_days=8,
        date_selector=lambda ds: sorted(d for d in ds if monday <= d <= friday),
    )
    if raw.get("failed"):
        return None
    prices = await _fetch_trade_prices(raw["by_etf"], raw["dates"]) if raw.get("dates") else {}
    return raw, prices


async def _ark_weekly(sunday: _date) -> bool:
    """Send the Mon-Fri ARK summary for the Sunday slot, once per week; False when it must be retried."""
    from utils.ark_fetch import fetch_latest_closes
    from utils.ark_format import ark_weekly_card, weekly_card_tickers, weekly_top_buy_tickers
    from utils.db_storage import has_notification_key
    from utils.market_calendar import is_nasdaq_trading_day

    monday = sunday - timedelta(days=6)
    friday = sunday - timedelta(days=2)
    key = "weekly:" + monday.isoformat()
    if has_notification_key("ark", key):
        return True
    fetched = await asyncio.wait_for(
        _ark_weekly_fetch(monday.isoformat(), friday.isoformat()), timeout=_ARK_LOOP_TIMEOUT_SEC
    )
    if fetched is None:
        logger.warning("ark weekly: fetch failed")
        return False
    raw, prices = fetched
    dates = raw.get("dates", [])
    # arkfunds.io can lag a day: wait for Friday through the hourly retries, then send what exists.
    # No wait when Friday had no US session, or on a catch-up run after the Sunday slot's day.
    now = datetime.now(KST)
    waitable = now.date() == sunday and now.hour < _ARK_RETRY_LAST_HOUR
    friday_open = is_nasdaq_trading_day(datetime(friday.year, friday.month, friday.day))
    if friday.isoformat() not in dates and waitable and friday_open:
        logger.info("ark weekly: %s not in the feed yet, retrying later", friday)
        return False
    if not dates:
        logger.info("ark weekly: no trades for week of %s", monday)
        return True
    latest: dict | None = None
    try:
        latest = await asyncio.wait_for(
            fetch_latest_closes(weekly_top_buy_tickers(raw["by_etf"], dates, prices)), timeout=8
        )
    except Exception as e:
        logger.warning("ark weekly: latest closes unavailable, no scorecard: %s", type(e).__name__)
    await _report_missing_ark_names(weekly_card_tickers(raw["by_etf"], dates, prices))
    result = await deliver_or_release(
        _ctx,
        category="ark",
        key=key,
        uids=get_ark_subscribers(),
        builder=lambda: ark_weekly_card(raw["by_etf"], dates, prices, latest),
        label="ARK weekly",
        source="ark",
        give_up_after_s=2 * 60 * 60,
    )
    if result.status == "sent":
        logger.info("ARK weekly sent: %s -> %d users", key, result.delivered)
    elif result.status not in ("skipped", "duplicate"):
        logger.error(
            "ARK weekly send failed: status=%s delivered=%d", result.status, result.delivered
        )
        return False
    return True


async def _ark_loop_body(slot: _date) -> bool:
    """One ARK attempt; only the fetch is time-boxed, since a cancelled send leaves its dedupe key claimed."""
    # The Sunday slot runs only the weekly summary; Mon-Sat slots only the daily trade DMs.
    weekly = slot.weekday() == 6
    if weekly:
        sends, ok = [], True
    else:
        final, sends, ok = await asyncio.wait_for(_ark_fetch_phase(), timeout=_ARK_LOOP_TIMEOUT_SEC)
        if final is not None:
            return final
    from utils.failure_alert import record_failure, record_success

    # A watchdog, not a timeout: cancelling a send would leave its claimed dedupe key behind.
    watchdog = asyncio.get_running_loop().call_later(
        _ARK_SEND_WATCHDOG_SEC,
        lambda: record_failure("ARK DM fan-out", after_s=0, detail="sends running 15+ min"),
    )
    try:
        for day, trade_date in sends:
            ok = await _deliver_ark_day(day, trade_date) and ok
        if weekly:
            ok = await _ark_weekly(slot) and ok
    finally:
        watchdog.cancel()
    record_success("ARK DM fan-out")
    return ok


# rate_alert_loop: on/right after meeting days the 1h rate cache is bypassed (fetch every
# 3 min); otherwise a 10 min gate + 1h cache still catches a change within ~1h.

_RATE_POLL_FAST_SEC = 180  # cadence while a meeting window is active (cache bypassed)
_RATE_POLL_SLOW_SEC = 600  # normal attempt gate; 1h TTL cache absorbs most calls
_next_rate_poll: dict[str, float] = {}  # key -> monotonic timestamp of next allowed fetch


def _in_meeting_window(meetings, today) -> bool:
    """True on a scheduled meeting day or the day after (source pages can lag)."""
    return any(0 <= (today - m).days <= 1 for m in meetings)


# A rate change is breaking news only while it is actually new. Both sources
# report the decision date as YY.MM.DD; anything older than this is history the
# subscriber has already lived through, so it is recorded but never DM'd.
_RATE_MAX_AGE_DAYS = 7


# (bank, decision date) pairs whose "not within N days" skip was already logged.
_rate_skip_logged: set[tuple[str, str]] = set()


def _has_new_format_history(key: str) -> bool:
    """True when a prev/cur/date key (not a legacy value-only key) was already recorded for this source."""
    for stored in notification_keys_with_prefix("market", f"rate_{key}_"):
        match = _RATE_KEY_RE.match(stored)
        if match is not None and match.group("source") == key:
            return True
    return False


def _decision_is_recent(date_str: str, today: _date) -> bool:
    """True when *date_str* (YY.MM.DD) is within the alerting window; an unparseable/missing date fails closed."""
    if not date_str:
        return False
    try:
        decided = datetime.strptime(date_str, "%y.%m.%d").date()
    except ValueError:
        return False
    return 0 <= (today - decided).days <= _RATE_MAX_AGE_DAYS


def _rate_card(date_str: str, subtitle: str, line: str) -> Card:
    """Rate-change DM card titled by the YY.MM.DD decision date; the summary is the change line."""
    decided = datetime.strptime(date_str, "%y.%m.%d")
    title = _t("card_rate_title").format(m=decided.month, d=decided.day)
    return Card(
        ACCENT_MARKET,
        title,
        subtitle,
        [line],
        summary=f"{title} · " + line.replace("**", ""),
    )


@tasks.loop(seconds=60)
@loop_error_handler("rate_alert_loop")
async def rate_alert_loop():
    """Detect BOK/FED rate changes and DM immediately (BOK->kr, FED->us subscribers)."""
    if _ctx is None:
        return
    now = datetime.now(KST)

    # Daily REER cache clear at 09:00 KST so scheduled market DMs pick up new monthly data
    if within_window(now, now.replace(hour=9, minute=0, second=0, microsecond=0)):
        try:
            from utils.market_fetch import _reer_cache

            _reer_cache.clear()
        except Exception as e:
            logger.debug("rate_alert_loop: REER cache clear failed: %s", e)

    from utils.market_rates import (
        _fetch_bok_rate_from_web,
        _fetch_fed_rate_from_fomc,
        _rate_cache,
    )

    # Route by subscription time slot: BOK -> KOSPI-time ('kr') subscribers,
    # FED -> NASDAQ-time ('us') subscribers. mode='all' receives both.
    sources = (
        ("bok", "rate_alert_bok", "kr", BOK_MEETINGS, _fetch_bok_rate_from_web, now.date()),
        (
            "fed",
            "rate_alert_fed",
            "us",
            FED_MEETINGS,
            _fetch_fed_rate_from_fomc,
            datetime.now(ET).date(),
        ),
    )
    from utils.failure_alert import record_failure, record_success

    for key, label_key, time_type, meetings, fetcher, today in sources:
        mono = time.monotonic()
        if mono < _next_rate_poll.get(key, 0.0):
            continue
        # A list with no future date has no meeting window left: decision-day polling stays
        # slow and the market card loses its "next meeting" tag.
        list_source = f"{key.upper()} meeting list"
        if max(meetings) < today:
            record_failure(list_source, after_s=0, detail=_t("tg_detail_meeting_list_empty"))
        else:
            record_success(list_source)
        fast = _in_meeting_window(meetings, today)
        _next_rate_poll[key] = mono + (_RATE_POLL_FAST_SEC if fast else _RATE_POLL_SLOW_SEC)
        if fast:
            _rate_cache.invalidate(key)  # force a fresh scrape during the decision window

        pair = await fetcher()  # (current, prev, date_str) tuple or None
        if pair is None:
            continue
        cur, prev = pair[0], pair[1]
        if cur is None:
            continue
        date_str = pair[2] if len(pair) > 2 and pair[2] else ""

        if prev is None or abs(cur - prev) < 0.001:
            # ECOS-only fallback reports cur as both sides of the pair, so a genuine
            # cut looks like "no change" here; compare against the last recorded value instead.
            recorded = _last_recorded_rate(key)
            if recorded is None:
                # No prior value and no stored key to compare against: record what
                # this source reports now, or the loop stays blind to it forever.
                seed_key = f"rate_{key}_{cur:.2f}_{cur:.2f}_{date_str}"
                if mark_notification_sent("market", seed_key):
                    logger.warning(
                        "rate source %s reported no previous value (fallback in "
                        "use) and nothing was recorded yet; seeding %.2f%% "
                        "without a DM",
                        key,
                        cur,
                    )
                continue
            if abs(cur - recorded) < 0.001:
                # A legacy value-only match is not history: seed the new format so
                # the next real change is DM'd instead of seeded silently.
                if not _has_new_format_history(key):
                    seed_key = f"rate_{key}_{cur:.2f}_{cur:.2f}_{date_str}"
                    if mark_notification_sent("market", seed_key):
                        logger.info("rate alert seeded for %s from legacy key (%.2f%%)", key, cur)
                continue
            logger.warning(
                "rate source %s reported no previous value (fallback in use); "
                "using last recorded %.2f%% as previous for %.2f%%",
                key,
                recorded,
                cur,
            )
            prev = recorded

        # Keyed on both rate values plus the decision date, not just the new value,
        # so a cut back to an earlier-seen rate cannot collide with an existing key.
        had_prior = _has_new_format_history(key)
        state_key = f"rate_{key}_{prev:.2f}_{cur:.2f}_{date_str}"

        if not had_prior:
            # No usable history: record and stay silent. Runs before the recency
            # gate, or a legacy-only DB never seeds.
            if mark_notification_sent("market", state_key):
                logger.info(
                    "rate alert seeded for %s (%.2f%% -> %.2f%%, %s) — no DM on first observation",
                    key,
                    prev,
                    cur,
                    date_str,
                )
            continue

        if not _decision_is_recent(date_str, today):
            # Recorded silently so _last_recorded_rate follows the source and the
            # recorded-rate check in _accept_rate cannot freeze a true rate.
            mark_notification_sent("market", state_key)
            if (key, date_str) not in _rate_skip_logged:
                _rate_skip_logged.add((key, date_str))
                logger.info(
                    "rate alert skipped: %s decision date %r is not within %d days",
                    key,
                    date_str,
                    _RATE_MAX_AGE_DAYS,
                )
            continue

        if not mark_notification_sent("market", state_key):
            continue  # Already sent for this exact decision

        uids = get_market_subscribers_for_time(time_type)
        _prev, _cur, _date_str, _label_key = prev, cur, date_str, label_key
        _arrow, _word = ("▲", _t("rate_alert_up")) if cur > prev else ("▼", _t("rate_alert_down"))
        _move = f"{_arrow}{abs(cur - prev):.2f}%p {_word}"
        _subtitle = now.strftime("%H:%M")
        result = await deliver_or_release(
            _ctx,
            category="market",
            key=state_key,
            uids=uids,
            builder=lambda: _rate_card(
                _date_str,
                _subtitle,
                _t(_label_key).format(
                    old=f"{_prev:.2f}", new=f"{_cur:.2f}", move=_move, date=_date_str
                ),
            ),
            label="rate_alert",
            source=f"market_{time_type}",
            claim=False,
            # Retries ride the rate poll gate, not the loop tick.
            give_up_after_s=2 * _RATE_POLL_SLOW_SEC,
        )
        if result.status == "released":
            alert_window_release("market", state_key)
            continue
        if result.status != "sent":
            continue

        logger.info(
            "rate alert sent: %s %.2f%% -> %.2f%% (%d users)", key, prev, cur, result.delivered
        )
