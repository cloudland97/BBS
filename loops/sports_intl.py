import asyncio
import logging
from datetime import datetime, timedelta, timezone

from discord.ext import tasks

from loops.context import LoopContext, deliver_or_release
from utils import get_subscribers_for_source
from utils.cards import ACCENT_SPURS, Card
from utils.db_storage import clear_notification_sent, has_notification_key, mark_notification_sent
from utils.decorators import loop_error_handler
from utils.espn_intl import (
    SETTLE,
    WINDOW,
    espn_days,
    fetch_senior_matches,
    fetch_spurs_squad,
    parse_spurs_players,
)
from utils.espn_kor import fetch_espn_summary, ko_competition
from utils.failure_alert import record_failure, record_success
from utils.fotmob import ko_player_name, ko_team_name
from utils.i18n import t as _t_i18n

logger = logging.getLogger(__name__)

_CATEGORY = "spurs_intl"
_SOURCE = "ESPN A-match"
_INCOMPLETE_RETRY = timedelta(hours=12)
_CONCURRENCY = 4

_ctx: "LoopContext | None" = None
_checked: dict[str, datetime] = {}


def setup(ctx: "LoopContext") -> None:
    global _ctx
    _ctx = ctx

    from utils.loop_registry import register, get_definition

    register(spurs_intl_loop, get_definition("spurs_intl_loop"))


def _player_line(p: dict) -> str:
    line = _t_i18n("spurs_intl_player").format(name=ko_player_name(p["name"]), minutes=p["minutes"])
    if p["goals"] > 0:
        line += f" ⚽{p['goals']}"
    if p["assists"] > 0:
        line += f" 🅰️{p['assists']}"
    return line


def _match_line(m: dict) -> str:
    teams = (
        f"{ko_team_name(m['home'])} {m['home_score']}-{m['away_score']} {ko_team_name(m['away'])}"
    )
    league = ko_competition(m["league"])
    return f"{teams} · {league}" if league else teams


def _match_section(m: dict) -> str:
    return "\n".join([_match_line(m), *map(_player_line, m["players"])])


def build_intl_card(sections: list[str]) -> Card:
    title = _t_i18n("spurs_intl_title")
    lines = " / ".join(s.partition("\n")[0] for s in sections)
    return Card(ACCENT_SPURS, title, sections=sections, summary=f"{title} {lines}")


async def _due_matches(now: datetime) -> tuple[list[dict], int]:
    boards = await asyncio.gather(*[fetch_senior_matches(day) for day in espn_days(now)])
    matches = {m["id"]: m for board in boards for m in board or []}
    due = [
        m
        for m in matches.values()
        if m["kickoff"] + SETTLE <= now
        and now - m["kickoff"] <= WINDOW
        and m["id"] not in _checked
        and not has_notification_key(_CATEGORY, m["id"])
    ]
    return sorted(due, key=lambda m: m["kickoff"]), sum(board is None for board in boards)


async def _find_sections(
    due: list[dict], squad: set[str], now: datetime
) -> tuple[list[tuple[str, str]], int]:
    sem = asyncio.Semaphore(_CONCURRENCY)

    async def _inspect(match: dict) -> str | None:
        async with sem:
            summary = await fetch_espn_summary(match["id"], "all")
        if summary is None:
            raise LookupError("summary unavailable")
        parsed = parse_spurs_players(summary, squad)
        if parsed is None:
            return None
        # A claimed or checked match is never read again, so wait for the full rosters first.
        if now - match["kickoff"] < _INCOMPLETE_RETRY:
            if parsed["bad_rows"]:
                raise ValueError(f"{parsed['bad_rows']} unreadable player rows")
            if not parsed["both_rosters"]:
                return None
        if parsed["players"]:
            return _match_section(parsed)
        _checked[match["id"]] = match["kickoff"]
        return None

    results = await asyncio.gather(*[_inspect(m) for m in due], return_exceptions=True)
    fresh, failed = [], 0
    for match, result in zip(due, results, strict=True):
        if isinstance(result, BaseException):
            failed += 1
            logger.warning(
                "spurs_intl match %s failed: %s %s", match["id"], type(result).__name__, result
            )
        elif result is not None:
            fresh.append((match["id"], result))
    return fresh, failed


def _release(keys: list[str]) -> None:
    for key in keys:
        clear_notification_sent(_CATEGORY, key)


async def _send(fresh: list[tuple[str, str]], uids: list[int]) -> None:
    claimed: list[str] = []
    try:
        for key, _section in fresh:
            if mark_notification_sent(_CATEGORY, key):
                claimed.append(key)
        card = build_intl_card([section for key, section in fresh if key in claimed])
    except Exception:
        _release(claimed)
        raise
    if not claimed:
        return
    result = await deliver_or_release(
        _ctx,
        category=_CATEGORY,
        key=None,
        uids=uids,
        builder=lambda: card,
        label="spurs_intl",
        source="spurs",
        claim=False,
        counter_key="batch:" + ",".join(claimed),
        give_up_after_s=3 * 3600,
    )
    if result.status == "released":
        _release(claimed)
    elif result.status == "sent":
        logger.info("spurs_intl sent: %d matches -> %d users", len(claimed), result.delivered)


@tasks.loop(hours=1)
@loop_error_handler("spurs_intl_loop")
async def spurs_intl_loop():
    if _ctx is None:
        return
    uids = get_subscribers_for_source("spurs")
    if not uids:
        return
    now = datetime.now(timezone.utc)
    for key in [k for k, kickoff in _checked.items() if now - kickoff > 2 * WINDOW]:
        del _checked[key]

    due, failed_days = await _due_matches(now)
    failures = [f"{failed_days} scoreboard days"] if failed_days else []
    fresh: list[tuple[str, str]] = []
    if due:
        squad = await fetch_spurs_squad()
        if squad is None:
            failures.append("squad")
        else:
            fresh, failed = await _find_sections(due, squad, now)
            if failed:
                failures.append(f"{failed} match summaries")
    if failures:
        record_failure(_SOURCE, after_s=6 * 3600, detail=", ".join(failures))
    else:
        record_success(_SOURCE)
    if fresh:
        await _send(fresh, uids)
