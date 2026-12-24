import asyncio
import logging
from datetime import datetime

from utils.http_session import get_session as _get_session
from utils.result_utils import none_if_exc

from config import (
    BONGNEWS_LATEST_PATH,
    F1_ICS_URL,
    KOR_NT_ICS_URL,
    KST,
    SPURS_ICS_URL,
)

from utils.morning_fetch import INTL_CITIES
from utils.morning_subscribers import CITY_LIST

logger = logging.getLogger(__name__)

_, _SEOUL_STATION, _SEOUL_NX, _SEOUL_NY = CITY_LIST[0]

_kyoto = next(c for c in INTL_CITIES if c["aqicn"] == "kyoto")
_KYOTO_LAT, _KYOTO_LON, _KYOTO_TZ = _kyoto["lat"], _kyoto["lon"], _kyoto["tz"]
_qingdao = next(c for c in INTL_CITIES if c["aqicn"] == "qingdao")
_QINGDAO_LAT, _QINGDAO_LON, _QINGDAO_TZ = _qingdao["lat"], _qingdao["lon"], _qingdao["tz"]


async def collect_feed_data() -> dict:
    from utils.morning_fetch import fetch_kma_forecast, fetch_special_date
    from utils.market_fetch import fetch_market_data
    from utils.ark_fetch import fetch_ark_trades
    from utils.ics import (
        fetch_ics_bytes_cached,
        parse_events,
        find_next_event,
        find_next_gp_sessions,
    )

    async def _morning():
        try:
            from utils.morning_fetch import fetch_aqicn, fetch_openmeteo

            s = _get_session()
            seoul_aq, wx, kyoto_aq, kyoto_wx, qingdao_aq, qingdao_wx = await asyncio.gather(
                fetch_aqicn("seoul", s),
                fetch_kma_forecast(_SEOUL_NX, _SEOUL_NY, s),
                fetch_aqicn("kyoto", s),
                fetch_openmeteo(_KYOTO_LAT, _KYOTO_LON, _KYOTO_TZ, s),
                fetch_aqicn("qingdao", s),
                fetch_openmeteo(_QINGDAO_LAT, _QINGDAO_LON, _QINGDAO_TZ, s),
                return_exceptions=True,
            )
            special = await fetch_special_date(datetime.now(KST))
            return {
                "aq": none_if_exc(seoul_aq),
                "wx": none_if_exc(wx),
                "kyoto_aq": none_if_exc(kyoto_aq),
                "kyoto_wx": none_if_exc(kyoto_wx),
                "qingdao_aq": none_if_exc(qingdao_aq),
                "qingdao_wx": none_if_exc(qingdao_wx),
                "special": none_if_exc(special),
            }
        except Exception as e:
            logger.warning("Feed morning data fetch failed: %s %s", type(e).__name__, e)
            return None

    async def _market():
        try:
            return await fetch_market_data(fresh=True)
        except Exception as e:
            logger.warning("Feed market data fetch failed: %s %s", type(e).__name__, e)
            return None

    async def _schedule():
        feeds = (
            ("spurs", SPURS_ICS_URL, find_next_event),
            ("f1", F1_ICS_URL, find_next_gp_sessions),
            ("kor", KOR_NT_ICS_URL, find_next_event),
        )
        raws = await asyncio.gather(
            *(fetch_ics_bytes_cached(url) for _key, url, _pick in feeds), return_exceptions=True
        )
        out: dict = {}
        failed: list[str] = []
        for (key, _url, pick), raw in zip(feeds, raws, strict=True):
            try:
                if isinstance(raw, BaseException):
                    raise raw
                out[key] = pick(parse_events(raw))
            except Exception as e:
                # Type name only: str(e) can carry the calendar URL.
                logger.warning("Feed %s schedule fetch failed: %s", key, type(e).__name__)
                failed.append(key)
        return {**out, "failed": failed} if out else None

    async def _ark():
        try:
            from utils.ark_fetch import check_arkfunds_health

            if not await check_arkfunds_health():
                return {"_source_down": True}
            return await fetch_ark_trades()
        except Exception as e:
            logger.warning("Feed ARK trades fetch failed: %s %s", type(e).__name__, e)
            return None

    def _bongnews():
        try:
            p = BONGNEWS_LATEST_PATH
            if p.exists():
                text = p.read_text(encoding="utf-8")
                for line in text.splitlines():
                    line = line.strip()
                    if line:
                        return line
        except Exception as e:
            logger.warning("Failed to read bongnews_latest.txt: %s", e)
        return None

    async def _mstr():
        try:
            from utils.market_presenters import fetch_latest_mstr_filing

            return await fetch_latest_mstr_filing()
        except Exception as e:
            logger.warning("Feed MSTR filing fetch failed: %r", e)
            return None

    morning, market, schedule, ark, mstr = await asyncio.gather(
        _morning(),
        _market(),
        _schedule(),
        _ark(),
        _mstr(),
        return_exceptions=True,
    )
    bongnews = _bongnews()
    bongnews_date = None
    if bongnews:
        try:
            mtime = BONGNEWS_LATEST_PATH.stat().st_mtime
            bongnews_date = datetime.fromtimestamp(mtime, KST).date()
        except OSError as e:
            logger.warning("Failed to stat bongnews_latest.txt: %s", e)

    return {
        "bongnews_date": bongnews_date,
        "morning": none_if_exc(morning),
        "market": none_if_exc(market),
        "schedule": none_if_exc(schedule),
        "ark": none_if_exc(ark),
        "mstr": none_if_exc(mstr),
        "bongnews": bongnews,
    }
