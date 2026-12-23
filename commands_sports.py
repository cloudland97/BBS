import asyncio
import logging

import re
import time
from datetime import datetime

import discord

from config import KST, SPURS_ICS_URL, F1_ICS_URL
from utils.cache import SingleFlight
from utils.tasks import fire_and_forget
from utils.cards import ACCENT_F1, ACCENT_SPURS, Card, as_section, heading
from utils.i18n import t as _t, weekday_ko
from utils.lineup_chain import fetch_lineup_any
from utils.ui_helpers import owner_check
from utils import (
    fetch_fd_h2h,
    fetch_ics_bytes_cached,
    fetch_opponent_standing,
    fetch_pl_assists,
    fetch_pl_full_standings,
    fetch_pl_scorers,
    fetch_spurs_recent_matches,
    fetch_standings_mini,
    find_fd_match_cached,
    find_lineup_window_match,
    find_next_event,
    find_recent_spurs_match,
    format_h2h_message,
    format_matchcentre_lineup_message,
    format_opponent_brief,
    format_pl_full_standings,
    format_pl_scorers,
    format_previous_result,
    format_recent_form,
    format_standings_mini,
    bbf1_card,
    find_next_gp_sessions,
    parse_events,
    fetch_f1_standings,
    f1_standings_sections,
)
from utils.ics import _LAST_GOOD_MAX_AGE_S as _CLICK_F1_STANDINGS_MAX_STALE_S

logger = logging.getLogger(__name__)

_FD_SNAPSHOT_TTL_S = 600
_fd_snapshot: dict = {}  # kickoff iso -> (monotonic built_at, bundle)
_fd_snapshot_flight = SingleFlight()


async def _build_fd_bundle(kickoff: "datetime | None") -> dict:
    # Empty parts keep the previous snapshot's value so an upstream blip never blanks the panel.
    key = kickoff.isoformat() if kickoff else ""
    prev = _fd_snapshot.get(key, (0.0, {}))[1]
    bundle = {"recent": await fetch_spurs_recent_matches(5)}
    fd_match = await find_fd_match_cached(kickoff) if kickoff else None
    if fd_match:
        (bundle["mini"], bundle["pos"]), bundle["h2h"], bundle["opp"] = await asyncio.gather(
            fetch_standings_mini(fd_match, n=2),
            fetch_fd_h2h(fd_match["id"]),
            fetch_opponent_standing(fd_match),
        )
    merged = {k: bundle.get(k) or prev.get(k) for k in ("recent", "mini", "pos", "h2h", "opp")}
    _fd_snapshot[key] = (time.monotonic(), merged)
    while len(_fd_snapshot) > 3:
        del _fd_snapshot[next(iter(_fd_snapshot))]
    return merged


async def _fd_bundle(kickoff: "datetime | None") -> dict:
    """Panel football-data parts: the stored snapshot at once, refreshed in the background after 10 min."""
    key = kickoff.isoformat() if kickoff else ""
    snap = _fd_snapshot.get(key)
    if snap is None:
        return await _fd_snapshot_flight.run(key, lambda: _build_fd_bundle(kickoff))
    if time.monotonic() - snap[0] > _FD_SNAPSHOT_TTL_S:
        fire_and_forget(
            _fd_snapshot_flight.run(key, lambda: _build_fd_bundle(kickoff)), "bbtt_fd_refresh"
        )
    return snap[1]


# Panel clicks accept a calendar copy this old; the sports loops keep it warm.
_CLICK_ICS_MAX_STALE_S = 6 * 3600
_CLICK_PL_STATS_MAX_STALE_S = 24 * 3600


async def _fetch_bbtt_content() -> tuple[Card, "int | None", bool]:
    """Fetch and build the bbtt card. Returns (card, spurs_pos, has_next_match)."""
    spurs_bytes = await fetch_ics_bytes_cached(SPURS_ICS_URL, max_stale_s=_CLICK_ICS_MAX_STALE_S)
    sections: list[str] = []
    spurs_events = parse_events(spurs_bytes)

    live_ev = find_lineup_window_match(spurs_events)
    recent_ev = find_recent_spurs_match(spurs_events)
    spurs_ev = find_next_event(spurs_events)
    fd = await _fd_bundle(spurs_ev["start_kst"] if spurs_ev else None)
    recent_matches = fd["recent"] or []

    def card() -> Card:
        subtitle = datetime.now(KST).strftime("%H:%M")
        return Card(ACCENT_SPURS, _t("card_tt_title"), subtitle, sections)

    if not spurs_ev:
        if recent_matches:
            sections.append(as_section(format_previous_result(recent_matches[0])))
        sections.append(_t("no_spurs_sched"))
        return card(), None, False

    kickoff_str = spurs_ev["start_kst"].strftime(
        f"%m/%d ({weekday_ko(spurs_ev['start_kst'])}) %H:%M"
    )
    summary_clean = re.sub(r"^[^a-zA-Z]+", "", spurs_ev["summary"]).strip()
    opp_name = next(
        (p.strip() for p in summary_clean.split(" - ") if "ottenham" not in p),
        summary_clean,
    )
    from utils.fotmob import ko_team_name

    opp_name = ko_team_name(re.sub(r"^[^\w(]+", "", opp_name))
    sections.append(f"{heading(_t('next_match'))}\nvs **{opp_name}** · {kickoff_str} KST")

    if recent_matches:
        sections.append(as_section(format_previous_result(recent_matches[0])))

    mini_table, spurs_pos, h2h_data, opp_standing = fd["mini"], fd["pos"], fd["h2h"], fd["opp"]

    if opp_standing:
        sections.append(heading(format_opponent_brief(opp_standing)))
    h2h_text = format_h2h_message(h2h_data) if h2h_data else ""
    if h2h_text:
        sections.append(as_section(h2h_text))
    if mini_table:
        sections.append(as_section(format_standings_mini(mini_table, spurs_pos)))
    if recent_matches:
        form_text = format_recent_form(recent_matches)
        if form_text:
            sections.append(as_section("\U0001f4c8 " + form_text))

    lineup_target = live_ev or recent_ev
    if lineup_target and lineup_target["uid"] != spurs_ev["uid"]:
        lineup_data_mc = await fetch_lineup_any(lineup_target["start_kst"])
        if lineup_data_mc:
            sections.append(as_section(format_matchcentre_lineup_message(lineup_data_mc)))
    elif live_ev and live_ev["uid"] == spurs_ev["uid"]:
        lineup_data = await fetch_lineup_any(spurs_ev["start_kst"])
        if lineup_data:
            sections.append(as_section(format_matchcentre_lineup_message(lineup_data)))

    return card(), spurs_pos, True


async def _fetch_bbf1_content() -> tuple[Card | None, str | None]:
    """Fetch F1 schedule + standings. Returns (card, None) or (None, no_schedule_msg)."""
    from utils.http_session import get_session as _get_session

    f1_bytes, (drivers, constructors, round_no, season) = await asyncio.gather(
        fetch_ics_bytes_cached(F1_ICS_URL, max_stale_s=_CLICK_ICS_MAX_STALE_S),
        fetch_f1_standings(_get_session(), max_stale_s=_CLICK_F1_STANDINGS_MAX_STALE_S),
    )
    events = parse_events(f1_bytes)
    gp_name, sessions = find_next_gp_sessions(events)
    # An empty ICS is a broken feed, not an off-season (the season file keeps past events).
    if not gp_name and events:
        now = datetime.now(KST)
        # After New Year Jolpica's "current" season is empty until round 1.
        if not drivers and now.month <= 3:
            prev = str(now.year - 1)
            drivers, constructors, round_no, season = await fetch_f1_standings(
                _get_session(), prev, max_stale_s=_CLICK_F1_STANDINGS_MAX_STALE_S
            )
        if drivers and season:
            standings = f1_standings_sections(drivers, constructors, round_no)
            title = f"\U0001f3ce F1 {season}"
            return Card(ACCENT_F1, title, _t("f1_off_season"), standings), None
    if not gp_name:
        return None, _t("f1_no_sched")
    standings = f1_standings_sections(drivers, constructors, round_no) if drivers else []
    return bbf1_card(gp_name, sessions, standings), None


def _bbtt_more_rows(user_id: int, spurs_pos: int | None) -> list[discord.ui.ActionRow]:
    """League table / player stats buttons for the bbtt card."""

    async def full_standings(interaction: discord.Interaction):
        if not await owner_check(interaction, user_id):
            return
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            table = await fetch_pl_full_standings()
            msg = format_pl_full_standings(table, spurs_pos)
            await interaction.followup.send(msg or _t("no_data"), ephemeral=True)
        except Exception as e:
            logger.error("bbtt standings button error: %s %s", type(e).__name__, e)
            await interaction.followup.send(_t("lookup_fail"), ephemeral=True)

    async def player_stats(interaction: discord.Interaction):
        if not await owner_check(interaction, user_id):
            return
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            scorers, assists = await asyncio.gather(
                fetch_pl_scorers(max_stale_s=_CLICK_PL_STATS_MAX_STALE_S),
                fetch_pl_assists(max_stale_s=_CLICK_PL_STATS_MAX_STALE_S),
            )
            msg = format_pl_scorers(scorers, assists)
            await interaction.followup.send(msg or _t("no_data"), ephemeral=True)
        except Exception as e:
            logger.error("bbtt scorers button error: %s %s", type(e).__name__, e)
            await interaction.followup.send(_t("lookup_fail"), ephemeral=True)

    row = discord.ui.ActionRow()
    for key, callback in (("bbtt_btn_table", full_standings), ("bbtt_btn_scorers", player_stats)):
        btn = discord.ui.Button(label=_t(key), style=discord.ButtonStyle.secondary)
        btn.callback = callback
        row.add_item(btn)
    return [row]
