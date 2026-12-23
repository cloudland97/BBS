"""Lineup source chain for the loops and /bbs: Pulselive (the club's feed) leads, YinzCam behind.
Rationale and the retirement question: docs/DECISIONS.md."""

import logging
from datetime import datetime

from utils.cache import SingleFlight
from utils.matchcentre_fetch import fetch_matchcentre_lineup
from utils.pulselive_lineup import fetch_pulselive_lineup

logger = logging.getLogger(__name__)

_lineup_flight = SingleFlight()


def is_full_xi(data: dict) -> bool:
    # YinzCam accepts any non-empty XI, so the 11-per-side gate lives here and
    # covers every source: a partial team sheet must fall through to the next one.
    return len(data.get("home_xi") or []) == 11 and len(data.get("away_xi") or []) == 11


async def fetch_lineup_any(kickoff: datetime) -> dict | None:
    """Confirmed XI from Pulselive, else YinzCam. None when neither has it yet."""
    return await _lineup_flight.run(kickoff.isoformat(), lambda: _fetch_lineup_any(kickoff))


async def _fetch_lineup_any(kickoff: datetime) -> dict | None:
    sources = (
        ("pulselive", fetch_pulselive_lineup),
        ("matchcentre", fetch_matchcentre_lineup),
    )
    for name, fetch in sources:
        try:
            data = await fetch(kickoff)
        except Exception as e:
            logger.warning("%s lineup fetch failed: %s %s", name, type(e).__name__, e)
            data = None
        if data and not is_full_xi(data):
            logger.warning(
                "%s lineup incomplete (%d/%d starters) - trying next source",
                name,
                len(data.get("home_xi") or []),
                len(data.get("away_xi") or []),
            )
            data = None
        if data:
            return data
    return None
