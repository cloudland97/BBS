import asyncio
from datetime import datetime

from config import F1_ICS_URL, KST
from utils.cards import ACCENT_F1, Card
from utils.f1_fetch import _LAST_GOOD_MAX_AGE_S as _CLICK_F1_STANDINGS_MAX_STALE_S
from utils.f1_fetch import fetch_f1_standings
from utils.f1_format import bbf1_card, f1_standings_sections, find_next_gp_sessions
from utils.http_session import get_session as _get_session
from utils.i18n import t as _t
from utils.ics import CLICK_ICS_MAX_STALE_S, fetch_ics_bytes_cached, parse_events


async def fetch_bbf1_content() -> tuple[Card | None, str | None]:
    f1_bytes, (drivers, constructors, round_no, season) = await asyncio.gather(
        fetch_ics_bytes_cached(F1_ICS_URL, max_stale_s=CLICK_ICS_MAX_STALE_S),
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
