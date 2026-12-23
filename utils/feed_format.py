"""Daily Feed — line formatters and the V2 card builder (Discord render layer)."""

import logging
import time
from datetime import datetime, timedelta

import discord

from config import ARK_ETFS, ET, KST

from utils.ark_names import ark_name_ko
from utils.cards import ACCENT_PANEL, Card, card_container, heading
from utils.contracts import CoinQuote, ExrateData, MarketQuote, MorningAir, MorningWeather
from utils.formatters import abbrev_count, as_number
from utils.i18n import t as _t
from utils.market_assets import EXRATE_ARROW, EXRATE_SPEC
from utils.market_format import krw_per_don_from_usd_oz, mstr_avg_ok

logger = logging.getLogger(__name__)

FEED_COLOR = ACCENT_PANEL

# Last-good rendered text per section formatter. On a render failure, or when the
# section's fetch returned None, this shows a prefixed prior text instead of nothing.
# Bounded: only _KNOWN_SECTIONS are cached, and entries older than
# _SECTION_CACHE_MAX_AGE_SEC are dropped.
_KNOWN_SECTIONS = (
    "_fmt_morning",
    "_fmt_market",
    "_fmt_exchange",
    "_fmt_schedule",
    "_fmt_ark",
)
_SECTION_CACHE_MAX_AGE_SEC = 24 * 3600
_last_good_section_text: dict[str, tuple[str, float]] = {}

_HEADLINE_LIMIT = 300


def _md(d) -> str:
    """'12/20' without zero padding."""
    return f"{d.month}/{d.day}"


def _weekday(d) -> str:
    return _t("feed_weekdays")[d.weekday()]


def _stale_date_tag(d) -> str:
    """' (MM/DD)' when date *d* is not today's KST date, else ''."""
    return "" if d == datetime.now(KST).date() else f" ({d:%m/%d})"


def _aqi_word(raw) -> str:
    """AQI grade word on the US AQI bands; '' when the station reported nothing."""
    aqi = as_number(raw)
    if aqi is None:
        return ""
    if aqi <= 50:
        return _t("feed_aqi_good")
    if aqi <= 100:
        return _t("feed_aqi_moderate")
    if aqi <= 150:
        return _t("feed_aqi_bad")
    return _t("feed_aqi_very_bad")


def _fmt_temp(t) -> str:
    """Format temperature rounded to whole degrees, like the morning DM."""
    if t is None:
        return "-"
    return f"{round(float(t))}°"


def _fmt_daily_temps(wx: dict) -> str:
    """High/low pair, else the current reading alone (the daily min is not the current temp)."""
    tmx, tmn, tmp = wx.get("tmx"), wx.get("tmn"), wx.get("tmp")
    if tmx is None and tmn is None and tmp is not None:
        return _fmt_temp(tmp)
    return f"{_fmt_temp(tmx)}/{_fmt_temp(tmn)}"


def _city_cells(label: str, sky: str | None, aq: dict | None) -> tuple[str | None, str | None]:
    """(city + sky and temperatures, city + AQI word); a half with nothing to say is None."""
    word = _aqi_word(aq.get("aqi")) if aq else ""
    return (f"{label} {sky}" if sky else None, f"{label} {word}" if word else None)


def _intl_sky(wx: dict | None) -> str | None:
    if not wx:
        return None
    from utils.morning_format import _wmo_icon

    return f"{_wmo_icon(wx.get('wcode'))} {_fmt_temp(wx.get('tmax'))}/{_fmt_temp(wx.get('tmin'))}"


def _fmt_morning(data) -> str:
    if not data:
        return ""
    wx: MorningWeather | None = data.get("wx")
    seoul_sky = None
    if wx:
        from utils.morning_format import _kma_icon

        seoul_sky = f"{_kma_icon(wx.get('sky'), wx.get('pty'))} {_fmt_daily_temps(wx)}"
    aq: MorningAir | None = data.get("aq")
    cells = [
        _city_cells(_t("feed_city_seoul"), seoul_sky, aq),
        _city_cells(_t("feed_city_kyoto"), _intl_sky(data.get("kyoto_wx")), data.get("kyoto_aq")),
        _city_cells(
            _t("feed_city_qingdao"), _intl_sky(data.get("qingdao_wx")), data.get("qingdao_aq")
        ),
    ]
    # Weather on one line, air quality on a subtext line that names what the words grade.
    skies = " · ".join(sky for sky, _ in cells if sky)
    air = " · ".join(word for _, word in cells if word)
    if air:
        air = f"-# {_t('feed_air')} {air}"
    return "\n".join(line for line in (skies, air) if line)


def _fmt_chg(chg: float) -> str:
    """'▲1.9%' / '▼0.1%' at the shown precision; '0.0%' with no arrow when it rounds flat."""
    r = round(chg, 1) + 0.0
    if abs(r) < 0.1:
        return "0.0%"
    return f"{'▲' if r > 0 else '▼'}{abs(r):.1f}%"


_SYM_LABEL = {"^KS11": "feed_mkt_kospi", "^IXIC": "feed_mkt_nasdaq"}
_SYM_TZ = {"^KS11": KST, "^IXIC": ET}


def _quote_basis(sym: str, info: MarketQuote) -> str:
    """Prior-close word pre-open, else 'M/D' when the session is not today in the market's zone."""
    if info.get("prior_close"):
        return _t("feed_mkt_prev_close")
    ts = info.get("time")
    if not isinstance(ts, int):
        return ""
    tz = _SYM_TZ.get(sym, KST)
    d = datetime.fromtimestamp(ts, tz).date()
    return "" if d == datetime.now(tz).date() else _md(d)


def _fmt_streaks(investors: dict | None) -> str:
    """Subtext line for KOSPI foreign/institution runs of 3+ days; '' when neither qualifies."""
    streak = (((investors or {}).get("kospi") or {}).get("streak")) or {}
    cells = []
    for key, who in (("foreign", "inv_foreign"), ("inst", "inv_inst")):
        s = streak.get(key) or {}
        if s.get("days", 0) >= 3:
            fmt = _t("feed_streak_buy" if (s.get("sum") or 0) > 0 else "feed_streak_sell")
            cells.append(fmt.format(who=_t(who), n=s["days"]))
    return f"-# {_t('feed_name_kospi')} " + " · ".join(cells) if cells else ""


def _fmt_mstr(filing) -> str:
    """Subtext line for the latest Strategy 8-K (date, BTC traded, average cost); '' if unusable."""
    if not isinstance(filing, dict) or not mstr_avg_ok(filing.get("total_avg_price")):
        return ""
    try:
        d = datetime.strptime(filing.get("date") or "", "%Y-%m-%d")
        qty = int(filing["acquired"])
    except (TypeError, ValueError, KeyError):
        return ""
    return "-# " + _t("feed_mstr").format(
        date=_md(d), trade=f"{qty:+,}", avg=f"${filing['total_avg_price']:,.0f}"
    )


def _fmt_market(data, mstr=None, fx_lines: str = "") -> str:
    """One or two related quotes per line: indices (+ KOSPI streak), *fx_lines*, oil, metals, BTC
    (+ Strategy), then one subtext line saying which values are not today's."""
    if not data:
        return ""
    yf: dict[str, MarketQuote | None] = data.get("yf") or {}

    def _cell(label: str, quote, price_text) -> str | None:
        if not isinstance(quote, dict) or not isinstance(quote.get("price"), (int, float)):
            return None
        # change_pct is None when the source gave no usable previous close.
        chg = quote.get("change_pct")
        move = "" if chg is None else f" {_fmt_chg(chg)}"
        return f"{label} **{price_text(quote['price'])}**{move}"

    def _row(*cells: str | None) -> str:
        return " · ".join(c for c in cells if c)

    indices, basis = [], []
    for sym, name in (("^KS11", "feed_name_kospi"), ("^IXIC", "feed_name_nasdaq")):
        q = yf.get(sym)
        indices.append(_cell(_t(_SYM_LABEL[sym]), q, lambda p: f"{p:,.0f}"))
        day = _quote_basis(sym, q) if indices[-1] else ""
        if day:
            basis.append(f"{_t(name)} {day}")
    exrate = data.get("exrate")
    fx_day = _fx_date_tag(exrate) if fx_lines else ""
    if fx_day:
        basis.append(f"{_t('feed_name_fx')} {fx_day}")

    # Metals per don in KRW, same formula as the market card; change % is the USD-quoted move.
    usd_krw = ((exrate or {}).get("rates") or {}).get("USD")
    gold = silver = None
    if isinstance(usd_krw, (int, float)) and usd_krw > 0:
        gold = _cell(
            _t("feed_mkt_gold"),
            yf.get("GC=F"),
            lambda p: _t("feed_gold_man").format(
                v=f"{krw_per_don_from_usd_oz(p, usd_krw) / 10_000:,.1f}"
            ),
        )
        silver = _cell(
            _t("feed_mkt_silver"),
            yf.get("SI=F"),
            lambda p: _t("feed_silver_won").format(v=f"{krw_per_don_from_usd_oz(p, usd_krw):,.0f}"),
        )
    coin: dict[str, CoinQuote] = data.get("coin") or {}
    # One index per line: both on one line wrap beside the section button (seen live 2026-12-20).
    lines = [
        indices[0] or "",
        _fmt_streaks(data.get("investors")),
        indices[1] or "",
        fx_lines,
        _row(_cell(_t("feed_mkt_wti"), yf.get("CL=F"), lambda p: f"{p:,.2f}")),
        _row(gold, silver),
        _row(_cell(_t("feed_mkt_btc"), coin.get("BTC-USD"), lambda p: f"${p:,.0f}")),
        _fmt_mstr(mstr),
        f"-# {_t('feed_basis')} " + " · ".join(basis) if basis else "",
    ]
    return "\n".join(line for line in lines if line)


def _fx_date_tag(data: ExrateData | None) -> str:
    """'M/D' when the rates are not today's; covers all four pairs."""
    try:
        rate_day = datetime.strptime((data or {}).get("date") or "", "%Y-%m-%d").date()
    except (TypeError, ValueError, AttributeError):
        return ""
    return "" if rate_day == datetime.now(KST).date() else _md(rate_day)


def _fmt_exchange(data: ExrateData | None) -> str:
    if not data or not data.get("rates"):
        return ""
    rates = data["rates"]
    updowns = data.get("updowns") or {}
    diffs = data.get("diffs") or {}
    pairs = []
    for e in EXRATE_SPEC:
        cur = e["symbol"]
        val = rates.get(cur)
        if not isinstance(val, (int, float)):
            continue
        # The JPY value stays per 100 yen, as on the market card.
        label = _t(f"feed_mkt_{cur.lower()}")
        if cur not in diffs:
            # No smbs diff for this pair: the move is unknown, so no arrow (as the market card).
            pairs.append(f"{label} **{val:,.0f}**")
            continue
        pairs.append(f"{label} **{val:,.0f}** {EXRATE_ARROW.get(updowns.get(cur, '3'), '─')}")
    # Two pairs per line; the date goes on the market section's basis line.
    return "\n".join(" · ".join(pairs[i : i + 2]) for i in range(0, len(pairs), 2))


_F1_SESSION_NAMES = [
    ("Sprint Qualifying", "Sprint Quali"),
    ("Sprint Shootout", "Sprint Quali"),
    ("Practice 1", "FP1"),
    ("Practice 2", "FP2"),
    ("Practice 3", "FP3"),
    ("Qualifying", "Qualifying"),
    ("Sprint", "Sprint"),
    ("Race", "Race"),
]


def _f1_session_name(name: str) -> str:
    for full, short in _F1_SESSION_NAMES:
        if full.lower() in name.lower():
            return short
    return name


def _when(start: datetime, now: datetime) -> str:
    """'M/D (weekday) HH:MM', or the today word plus HH:MM on today's KST date."""
    if start.date() == now.date():
        return f"{_t('feed_today')} {start:%H:%M}"
    return f"{_md(start)} ({_weekday(start)}) {start:%H:%M}"


def _match_title(summary: str) -> str:
    """'Home vs Away' with names through the shared Korean team map; other shapes unchanged."""
    from utils.ics import plain_match_title

    title = plain_match_title(summary)
    sides = title.split(" - ")
    return " vs ".join(sides) if len(sides) == 2 else title


_SCHEDULE_HORIZON_DAYS = 60


def _fmt_schedule(data, now: datetime) -> str:
    if not data:
        return ""
    lines: list[tuple[datetime, str]] = []
    ev = data.get("spurs")
    if ev and ev.get("start_kst"):
        lines.append(
            (
                ev["start_kst"],
                f"⚽ {_when(ev['start_kst'], now)} {_match_title(ev.get('summary', ''))}",
            )
        )
    f1 = data.get("f1")
    if f1:
        gp_name, sessions = f1
        # Same 3 h window find_next_gp_sessions uses, so the race line never drops out early.
        cutoff = datetime.now(KST) - timedelta(hours=3)
        # Grand Prix (race) only: practice, qualifying and sprint sessions are not shown.
        race = next(
            (
                s
                for s in sessions or []
                if s.get("start_kst")
                and s["start_kst"] > cutoff
                and _f1_session_name(s.get("summary", "").rsplit(" - ", 1)[-1]) == "Race"
            ),
            None,
        )
        if gp_name and race:
            summary = race.get("summary", gp_name)
            if summary.startswith("F1 "):
                summary = summary[3:]
            label = summary.split(" - ", 1)[0].replace("Grand Prix", "GP")
            lines.append((race["start_kst"], f"\U0001f3ce️ {_when(race['start_kst'], now)} {label}"))
    kor = data.get("kor")
    if kor and kor.get("start_kst"):
        lines.append(
            (
                kor["start_kst"],
                f"\U0001f1f0\U0001f1f7 {_when(kor['start_kst'], now)} "
                f"{_match_title(kor.get('summary', ''))}",
            )
        )
    # The date cell has no year: an event further out reads as this month's (KOR NT 2027-12).
    horizon = now + timedelta(days=_SCHEDULE_HORIZON_DAYS)
    return "\n".join(text for start, text in sorted(lines) if start <= horizon)


def _ark_latest(data) -> tuple[str | None, dict[tuple, int]]:
    """Latest trade date and its (ticker, direction) -> summed shares across ARK_ETFS."""
    dates = (data or {}).get("dates") or []
    if not dates:
        return None, {}
    date = dates[0]
    by_etf = data.get("by_etf", {})
    merged: dict[tuple, int] = {}
    for etf in ARK_ETFS:
        for t in by_etf.get(etf, {}).get(date, []):
            key = (t.get("ticker", "?"), t.get("direction", "?").upper())
            merged[key] = merged.get(key, 0) + (t.get("shares", 0) or 0)
    return date, merged


def _ark_md(iso: str) -> str:
    """'2026-10-30' -> '10/30'; unparseable input is returned unchanged."""
    try:
        return _md(datetime.fromisoformat(iso))
    except (TypeError, ValueError):
        return str(iso)


def _ark_title_date(data) -> str:
    """Trade date for the section title; '' unless the latest date has trades to show."""
    if not data or data.get("_source_down") or data.get("failed"):
        return ""
    date, merged = _ark_latest(data)
    return _ark_md(date) if date and merged else ""


def _fmt_ark(data) -> str:
    if not data:
        return ""
    if data.get("_source_down") or data.get("failed"):
        return _t("feed_ark_down")
    date, merged = _ark_latest(data)
    if not date:
        return _t("feed_ark_none")
    if not merged:
        return _t("feed_ark_none_date").format(date=_ark_md(date))

    parts = []
    for direction, key, sign in (("BUY", "feed_ark_buy", "+"), ("SELL", "feed_ark_sell", "-")):
        side = {k: v for k, v in merged.items() if k[1] == direction}
        if side:
            (ticker, _), shares = max(side.items(), key=lambda x: abs(x[1]))
            parts.append(f"{_t(key)} **{ark_name_ko(ticker)}** {sign}{abbrev_count(abs(shares))}")
    return " · ".join(parts)


def _last_good(name: str) -> str:
    """Prefixed last-good text for *name*, or '' when none is fresh enough."""
    cached = _last_good_section_text.get(name)
    if cached is None:
        return ""
    text, cached_at = cached
    if time.monotonic() - cached_at <= _SECTION_CACHE_MAX_AGE_SEC:
        return f"{_t('feed_prev_value')} {text}"
    _last_good_section_text.pop(name, None)
    return ""


def _safe(fn, *args) -> str:
    """Section text from *fn*; last-good text on a render error or a failed (None) fetch."""
    from utils import failure_alert

    name = fn.__name__
    try:
        result = fn(*args)
    except Exception as e:
        logger.warning("feed section error (%s): %s %s", name, type(e).__name__, e, exc_info=True)
        failure_alert.record_failure(
            f"Feed section {name}", after_s=60 * 60, detail=type(e).__name__
        )
        return _last_good(name)
    failure_alert.record_success(f"Feed section {name}")
    if result:
        if name in _KNOWN_SECTIONS:
            _last_good_section_text[name] = (result, time.monotonic())
        return result
    # collect_feed_data turns a failed fetch into None.
    return _last_good(name) if args and args[0] is None else ""


def build_feed_container(
    data: dict, now: datetime, footer: discord.ui.ActionRow
) -> discord.ui.Container:
    """The feed card: header, the sections that have something to show, then *footer*."""
    from utils.util_views import _bbs_button

    def _panel_button(key: str, label_key: str, emoji: str) -> discord.ui.Item:
        return _bbs_button("cmd", key, _t(label_key), discord.ButtonStyle.secondary, emoji)

    morning = data.get("morning")
    special = (morning or {}).get("special")
    subtitle = _t("feed_updated").format(stamp=f"<t:{int(now.timestamp())}:R>")
    if special:
        subtitle += " · " + _t("feed_special").format(name=special)
    title = _t("feed_title").format(m=now.month, d=now.day, wd=_weekday(now))

    sections: list[str] = []
    accessories: dict[int, discord.ui.Item] = {}

    def _add(head: str, body: str, accessory: discord.ui.Item | None = None) -> None:
        if accessory is not None:
            accessories[len(sections)] = accessory
        sections.append(f"{heading(head)}\n{body}")

    bongnews = data.get("bongnews")
    if bongnews:
        day = data.get("bongnews_date")
        tag = _stale_date_tag(day) if day else ""
        # The first line of bongnews_latest.txt verbatim: one over-long line must not swamp the card.
        if len(bongnews) > _HEADLINE_LIMIT:
            bongnews = bongnews[: _HEADLINE_LIMIT - 1] + "…"
        _add(_t("feed_sec_news"), f"**{bongnews}**{tag}")

    weather = _safe(_fmt_morning, morning)
    if weather:
        _add(_t("feed_sec_weather"), weather)

    # Shown even when empty (feed_sched_none), unlike the other sections.
    schedule = _safe(_fmt_schedule, data.get("schedule"), now) or _t("feed_sched_none")
    _add(_t("feed_sec_sched"), schedule)

    mkt = data.get("market")
    exrate = mkt.get("exrate") if isinstance(mkt, dict) else None
    market = _safe(_fmt_market, mkt, data.get("mstr"), _safe(_fmt_exchange, exrate))
    if market:
        _add(_t("feed_sec_market"), market, _panel_button("bbmk", "feed_btn_market", "📊"))

    ark = data.get("ark")
    ark_text = _safe(_fmt_ark, ark)
    if ark_text:
        ark_head = _t("feed_sec_ark").format(date=_ark_title_date(ark)).rstrip()
        _add(ark_head, ark_text, _panel_button("bbark", "feed_btn_ark", "🌳"))

    container = card_container(
        Card(FEED_COLOR, title, subtitle=subtitle, sections=sections), accessories=accessories
    )
    container.add_item(discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))
    container.add_item(footer)
    return container
