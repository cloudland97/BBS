"""Build the DM card a scheduled alert would send, from live data, without sending it.

    .venv/Scripts/python.exe scripts/preview_card.py              names
    .venv/Scripts/python.exe scripts/preview_card.py market_kr    the card as text
    .venv/Scripts/python.exe scripts/preview_card.py ark --json   Discord message parts

BBS-SCV's !test runs the --json form and DMs the parts to the operator's own accounts.

It runs beside the live bot, so Telegram is off, failure_alert is stubbed and the database is an
empty throwaway: nothing here pages the operator, claims a dedupe key or reads a subscriber.
It shares the bot's API keys and IP, so a preview is refused (exit 4) while its real alert is due.

Where a preview differs from the real DM:
  market        no flow-streak line (it needs stored history)
  morning       default cities, no "today's schedule" section
  ark           averages rebuilt from scratch
  match, race   the M-30 card and the D-1 card only
  lineup        the last match, with today's injury list
  result        the last match, with today's table and next fixture
  f1_standings  no point deltas
  epic          every game free now, not only the new ones
"""

# ruff: noqa: E402
import asyncio
import base64
import json
import logging
import os
import shutil
import sys
import tempfile
import time
import traceback
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
os.environ["TG_ENV_PATH"] = os.devnull
os.chdir(_ROOT)
sys.path.insert(0, str(_ROOT))

from utils import database, failure_alert, tg_notify

# Before any fetcher is imported: several bind record_failure by name at import.
if tg_notify._TG_TOKEN is not None:
    raise RuntimeError("the Telegram token was loaded; a failed fetch would page the operator")
for _name in ("record_failure", "record_success", "notify_reseed", "_save_state"):
    setattr(failure_alert, _name, lambda *_a, **_kw: None)
_DB_PREFIX = "bbs_preview_"
# A fresh one per run: rows left by an earlier preview would read as stored history.
_DB_DIR = Path(tempfile.mkdtemp(prefix=_DB_PREFIX))
database.DB_PATH = _DB_DIR / "preview.db"

from config import F1_ICS_URL, FOOTBALL_DATA_TEAM_ID, KST, SPURS_ICS_URL
from loops import sports
from loops.market import _CLOSE_CHARTS, _ark_weekly_fetch
from loops.sports_f1 import _race_control_section
from utils import ark_fetch, http_session, log_redact, market_presenters
from utils.ark_format import ark_card, ark_weekly_card, weekly_top_buy_tickers
from utils.cards import ACCENT_F1, ACCENT_SPURS, Card, card_messages
from utils.epic_fetch import fetch_epic_free_games
from utils.epic_format import format_epic_free
from utils.f1_fetch import fetch_f1_last_result, fetch_f1_standings
from utils.f1_format import (
    f1_is_race,
    f1_session_label,
    f1_skipped,
    f1_standings_card,
    format_f1_race_result,
)
from utils.football_data import fetch_fd_match, find_fd_match_cached
from utils.fpl_fetch import fetch_fpl_availability
from utils.fpl_format import absentees_section
from utils.i18n import t
from utils.ics import fetch_ics_bytes_cached, find_next_event, find_recent_spurs_match, parse_events
from utils.lineup_chain import fetch_lineup_any
from utils.market_calendar import refresh_krx_holidays
from utils.market_fetch import fetch_market_data, fetch_yf_history, pin_history_to_quote
from utils.market_format import build_market_card, generate_market_chart
from utils.matchcentre_format import format_matchcentre_result_message, matchcentre_lineup_card
from utils.morning_fetch import fetch_morning_briefing
from utils.morning_format import format_morning_message
from utils.notify_format import notify_card
from utils.pulselive_events import fetch_pulselive_result
from utils.treasury_edgar_fetch import fetch_recent_filings
from utils.treasury_edgar_format import purchase_card

_EXIT_UNAVAILABLE = 3
_EXIT_BUSY = 4
_LOOKBACK_HOURS = 24 * 21
_STALE_DB_DIR_S = 3600
# football-data allows 10 calls a minute per key and each process counts its own 9. A 429 in the
# bot costs the M-30 card its opponent sections for good, and delays the result DM.
_SPURS_BUSY_BEFORE = timedelta(minutes=45)
_SPURS_BUSY_AFTER = timedelta(hours=5)
# One ARK preview is about 300 requests; a failed one among the bot's own at 20:00 (and at each
# hourly retry until 23:00) puts the real alert off by an hour.
_ARK_SLOT_HOURS = (20, 21, 22, 23)
_ARK_BUSY_BEFORE = timedelta(minutes=10)
_ARK_BUSY_AFTER = timedelta(minutes=15)


class Unavailable(Exception):
    """The alert has nothing to show right now (no match in range, no free game)."""


class Busy(Exception):
    """The real alert is due around now and a preview would compete with it for the same API."""


@dataclass
class Attachment:
    name: str
    data: bytes


async def _market(label_key: str) -> list:
    await refresh_krx_holidays(datetime.now(KST).year)
    data = await fetch_market_data(fresh=True)
    extras = await market_presenters.fetch_market_extras(budget=8.0)
    parts: list = [build_market_card(data, t(label_key), treasury=extras)]
    symbol, name = _CLOSE_CHARTS[label_key]
    history = await fetch_yf_history(symbol, "1mo", "1d")
    buf = None
    if history:
        pin_history_to_quote(symbol, history, (data.get("yf") or {}).get(symbol))
        buf = await asyncio.to_thread(generate_market_chart, name, history, "1mo")
    if buf is None:
        logging.warning("no chart: %s", "chart not drawn" if history else "no price history")
    else:
        parts.append(Attachment(f"{symbol.lstrip('^')}_1mo.png", buf.read()))
    return parts


async def _market_kr() -> list:
    return await _market("mkt_label_kospi_close")


async def _market_us() -> list:
    return await _market("mkt_label_nasdaq_close")


async def _morning() -> list:
    special, intl, city_rows, holidays = await fetch_morning_briefing(None, None)
    if not any(r.get("aq") or r.get("wx") for r in (*intl, *city_rows)):
        raise Unavailable("no weather or air-quality source returned data")
    return [format_morning_message(special, intl, city_rows, foreign_holidays=holidays)]


def _refuse_near_ark_slot() -> None:
    now = datetime.now(KST)
    for hour in _ARK_SLOT_HOURS:
        slot = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        if slot - _ARK_BUSY_BEFORE <= now <= slot + _ARK_BUSY_AFTER:
            raise Busy(f"the ARK alert or its retry runs at {hour}:00")


async def _ark() -> list:
    _refuse_near_ark_slot()
    if not await ark_fetch.check_arkfunds_health():
        raise Unavailable("arkfunds.io is not answering")
    data = await ark_fetch.fetch_ark_trades()
    if data.get("failed") or not data.get("dates"):
        raise Unavailable("the ARK trades fetch failed or returned no trade day")
    return [ark_card(data, traded_only=True)]


async def _ark_weekly() -> list:
    _refuse_near_ark_slot()
    today = datetime.now(KST).date()
    sunday = today - timedelta(days=(today.weekday() + 1) % 7)
    monday, friday = sunday - timedelta(days=6), sunday - timedelta(days=2)
    # The loop's 8 days reach Monday only from its own Sunday slot.
    fetched = await _ark_weekly_fetch(
        monday.isoformat(), friday.isoformat(), lookback_days=(today - monday).days + 2
    )
    if fetched is None:
        raise Unavailable("ARK weekly fetch failed")
    raw, prices = fetched
    dates = raw.get("dates", [])
    if not dates:
        raise Unavailable(f"no ARK trades in the feed for the week of {monday}")
    latest = None
    try:
        latest = await asyncio.wait_for(
            ark_fetch.fetch_latest_closes(weekly_top_buy_tickers(raw["by_etf"], dates, prices)), 8
        )
    except Exception as e:
        logging.warning("latest closes unavailable, no scorecard: %s", type(e).__name__)
    return [ark_weekly_card(raw["by_etf"], dates, prices, latest)]


async def _spurs_events() -> list:
    return parse_events(await fetch_ics_bytes_cached(SPURS_ICS_URL))


def _last_spurs_match(events: list) -> dict:
    recent = find_recent_spurs_match(events, hours=_LOOKBACK_HOURS)
    if not recent:
        raise Unavailable("no Spurs match in the last 21 days")
    return recent


def _refuse_near_spurs_match(events: list) -> None:
    now = datetime.now(KST)
    for ev in events:
        start = ev["start_kst"]
        if start - _SPURS_BUSY_BEFORE <= now <= start + _SPURS_BUSY_AFTER:
            raise Busy(f"Spurs kick off at {start:%m-%d %H:%M}")


async def _match() -> list:
    events = await _spurs_events()
    _refuse_near_spurs_match(events)
    ev = find_next_event(events)
    if not ev:
        raise Unavailable("the Spurs calendar has no upcoming match")
    start = ev["start_kst"]
    sections = await asyncio.gather(
        sports._optional_section("opponent brief", sports._opponent_brief_suffix(start)),
        sports._optional_section("h2h", sports._h2h_suffix(start)),
        sports._optional_section("odds", sports._odds_section(start)),
    )
    return [notify_card(t("notify_m30"), "", ev, [s for s in sections if s], ACCENT_SPURS)]


async def _race() -> list:
    events = parse_events(await fetch_ics_bytes_cached(F1_ICS_URL))
    ev = find_next_event([e for e in events if not f1_skipped(e) and f1_is_race(e["summary"])])
    if not ev:
        raise Unavailable("the F1 calendar has no upcoming race")
    sections = [s for s in [sports._circuit_card_suffix(ev["start_kst"], ev["summary"])] if s]
    return [notify_card(t("notify_d1"), f1_session_label(ev["summary"]), ev, sections, ACCENT_F1)]


async def _lineup() -> list:
    recent = _last_spurs_match(await _spurs_events())
    data = await fetch_lineup_any(recent["start_kst"])
    if not data:
        raise Unavailable(f"no lineup source still has {recent['summary']}")
    try:
        absentees = absentees_section(await asyncio.wait_for(fetch_fpl_availability(), 5), data)
    except Exception as e:
        logging.warning("absentees section skipped: %s", type(e).__name__)
        absentees = None
    return [matchcentre_lineup_card(data, absentees)]


async def _result() -> list:
    events = await _spurs_events()
    _refuse_near_spurs_match(events)
    recent = _last_spurs_match(events)
    kickoff = recent["start_kst"]
    match = sports._ResultMatch(kickoff, "preview", recent["summary"], events)
    card = None
    fd_match = await find_fd_match_cached(kickoff)
    if fd_match:
        detail = await fetch_fd_match(fd_match["id"])
        if detail.get("status") == "FINISHED":
            is_home = fd_match.get("homeTeam", {}).get("id") == FOOTBALL_DATA_TEAM_ID
            card = await sports._build_fd_result(match, detail, is_home)
    if card is None:
        pl = await fetch_pulselive_result(kickoff)
        if not sports._pulselive_settled(pl, kickoff):
            raise Unavailable(f"no finished result yet for {recent['summary']}")
        card = format_matchcentre_result_message(pl, "", match.next_fixture())
    if isinstance(card, Card):
        await sports._add_match_stats(kickoff, card)
    return [card]


async def _f1_result() -> list:
    race = await fetch_f1_last_result()
    if not race:
        raise Unavailable("Jolpica returned no last race")
    return [format_f1_race_result(race, extra_section=await _race_control_section(race))]


async def _f1_standings() -> list:
    drivers, constructors, round_no, _season = await fetch_f1_standings(fresh=True)
    if not drivers:
        raise Unavailable("Jolpica returned no standings")
    return [f1_standings_card(drivers, constructors, round_no)]


async def _epic() -> list:
    fetched = await fetch_epic_free_games(record=False)
    if fetched is None:
        raise Unavailable("Epic fetch failed")
    games, upcoming = fetched
    now = datetime.now(timezone.utc)
    card = format_epic_free(games, [u for u in upcoming if u["start"] > now])
    if card is None:
        raise Unavailable("no free Epic game right now")
    return [card]


async def _treasury() -> list:
    filings = (await fetch_recent_filings(n=1) or {}).get("strategy") or []
    if not filings:
        raise Unavailable("EDGAR returned no Strategy filing")
    return [purchase_card(filings[0])]


PREVIEWS = {
    "market_kr": _market_kr,
    "market_us": _market_us,
    "morning": _morning,
    "ark": _ark,
    "ark_weekly": _ark_weekly,
    "match": _match,
    "race": _race,
    "lineup": _lineup,
    "result": _result,
    "f1_result": _f1_result,
    "f1_standings": _f1_standings,
    "epic": _epic,
    "treasury": _treasury,
}


def _messages(parts: list) -> list[dict]:
    out: list[dict] = []
    for part in parts:
        if isinstance(part, Attachment):
            encoded = base64.b64encode(part.data).decode("ascii")
            out.append({"content": "", "file": {"name": part.name, "b64": encoded}})
        elif isinstance(part, Card):
            for msg in card_messages(part):
                embed = msg.get("embed")
                out.append(
                    {
                        "content": msg.get("content") or "",
                        "embed": embed.to_dict() if embed is not None else None,
                    }
                )
        else:
            out.append({"content": str(part)})
    return out


def _as_text(messages: list[dict]) -> str:
    lines: list[str] = []
    for msg in messages:
        if msg.get("content"):
            lines.append(msg["content"])
        embed = msg.get("embed") or {}
        if embed.get("title"):
            lines.append(f"# {embed['title']}")
        if embed.get("description"):
            lines.append(embed["description"])
        if msg.get("file"):
            size = len(msg["file"]["b64"]) * 3 // 4
            lines.append(f"[file {msg['file']['name']}, {size} bytes]")
        lines.append("-" * 32)
    return "\n".join(lines)


async def _build(name: str) -> list[dict]:
    try:
        return _messages(await PREVIEWS[name]())
    finally:
        # Fetchers leave warm-up tasks behind; none of them matters once the card is built.
        me = asyncio.current_task()
        for task in asyncio.all_tasks():
            if task is not me:
                task.cancel()
        await http_session.close_session()


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    names = [a for a in argv if not a.startswith("--")]
    if len(names) != 1 or names[0] not in PREVIEWS:
        print("\n".join(PREVIEWS))
        return 2 if names else 0
    handler = logging.StreamHandler(sys.stderr)
    logging.basicConfig(level=logging.WARNING, handlers=[handler])
    log_redact.install(handler)
    database.init_db()
    try:
        messages = asyncio.run(_build(names[0]))
    except Unavailable as e:
        print(str(e), file=sys.stderr)
        return _EXIT_UNAVAILABLE
    except Busy as e:
        print(str(e), file=sys.stderr)
        return _EXIT_BUSY
    except Exception:
        # The interpreter's own traceback skips the log filter, and an HTTP error carries its URL:
        # the calendar links are secrets, and BBS-SCV shows this stream to the operator.
        print(log_redact.redact(traceback.format_exc()), file=sys.stderr)
        return 1
    finally:
        database.close_db()
    print(json.dumps(messages, ensure_ascii=False) if "--json" in argv else _as_text(messages))
    return 0


def _drop_db_dirs() -> None:
    shutil.rmtree(_DB_DIR, ignore_errors=True)
    cutoff = time.time() - _STALE_DB_DIR_S
    for old in Path(tempfile.gettempdir()).glob(_DB_PREFIX + "*"):
        try:
            stale = old.stat().st_mtime < cutoff
        except OSError:
            continue
        if stale:
            shutil.rmtree(old, ignore_errors=True)


if __name__ == "__main__":
    try:
        code = main(sys.argv[1:])
    finally:
        _drop_db_dirs()
    sys.exit(code)
