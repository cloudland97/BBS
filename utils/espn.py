import logging

from utils.http_session import T_FAST, get_session
from utils.i18n import t as _t

logger = logging.getLogger(__name__)

ESPN_BASE = "https://site.api.espn.com/apis/site/v2/sports/soccer"
ESPN_HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}

_COMP_KEYS = (
    ("Friendly", "kor_comp_friendly"),
    ("World Cup Qualifying", "kor_comp_wc_qual"),
    ("World Cup", "kor_comp_wc"),
    ("Asian Cup Qualif", "kor_comp_ac_qual"),
    ("Asian Cup", "kor_comp_ac"),
    ("EAFF", "kor_comp_eaff"),
    ("Nations League", "comp_nations_league"),
    ("European Championship Qualifying", "comp_euro_qual"),
    ("European Championship", "comp_euro"),
    ("Africa Cup of Nations Qualifying", "comp_afcon_qual"),
    ("Africa Cup of Nations", "comp_afcon"),
    ("Copa Am", "comp_copa"),
    ("Gold Cup", "comp_gold_cup"),
)


def ko_competition(name: str) -> str:
    for needle, key in _COMP_KEYS:
        if needle in name:
            return _t(key)
    return name


async def fetch_espn_summary(event_id: str, league: str) -> dict | None:
    try:
        url = f"{ESPN_BASE}/{league}/summary?event={event_id}"
        async with get_session().get(url, headers=ESPN_HEADERS, timeout=T_FAST) as r:
            r.raise_for_status()
            data = await r.json(content_type=None)
        return data if isinstance(data, dict) else None
    except Exception as e:
        logger.warning("espn summary failed: %s %s", type(e).__name__, e)
        return None
