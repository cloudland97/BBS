"""Morning briefing: air quality (AQICN/WAQI), weather (Open-Meteo, KMA data.go.kr 1360000) and
special dates (KASI data.go.kr B090041)."""

import asyncio
import logging
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from utils import failure_alert
from utils.http_session import T_FAST, T_NORMAL, get_session as _get_session, recycle_session
from utils.result_utils import none_if_exc

import aiohttp

from config import (
    AQICN_TOKEN,
    ASTRO_KEY,
    ET,
    KMA_KEY,
    KST,
)
from utils.cache import SingleFlight, TTLKeyCache
from utils.contracts import MorningAir, MorningWeather
from utils.formatters import as_number as _numeric_or_none
from utils.morning_subscribers import (
    _CITY_MAP,
    DEFAULT_INTL_KEYS,
)

logger = logging.getLogger(__name__)


def _rec_fail(source: str, detail: str, after_s: float = 30 * 60) -> None:
    from utils.failure_alert import record_failure

    # 30 min (3 feed ticks) suits sources polled every feed tick (KMA); an isolated flaky call is reset
    # by the next success. Concurrent failures within 2 s count once (failure_alert).
    record_failure(source, after_s=after_s, detail=detail[:120])


def _exc_detail(e: Exception) -> str:
    # Type and HTTP status only: str(e) of aiohttp errors carries the request URL with the API key.
    return f"{type(e).__name__} {getattr(e, 'status', '')}".strip()


def _rec_ok(source: str, recover_after_s: float = 0.0) -> None:
    """recover_after_s=20 min only for sources polled every feed tick (KMA, AQICN); daily ones recover at once."""
    from utils.failure_alert import record_success

    record_success(source, recover_after_s=recover_after_s)


def _data_go_kr_result_code(data) -> str:
    """header.resultCode of a data.go.kr JSON body; "00" is NORMAL, "03" is NODATA."""
    header = (data.get("response") or {}).get("header") if isinstance(data, dict) else None
    return str((header or {}).get("resultCode", "")) if isinstance(header, dict) else ""


_holiday_cache: dict[tuple, list] = {}

# data.go.kr (KMA forecast, KASI special date) is deliberately given more time
# than the T_NORMAL tier.
_DATA_GO_KR_TIMEOUT = aiohttp.ClientTimeout(total=20)


# aqicn=None skips AQI for that city.
_JP = "\U0001f1ef\U0001f1f5"
_CN = "\U0001f1e8\U0001f1f3"


def _intl(key: str, name_en: str, name_ko: str, flag: str, lat: float, lon: float, tz: str, aq):
    # key is the stored id (morning_subscribers.intl_cities); labels are display only.
    return {
        "key": key,
        "label": f"{flag} {name_en}",
        "label_ko": f"{flag} {name_ko}",
        "aqicn": aq,
        "lat": lat,
        "lon": lon,
        "tz": tz,
    }


# AQICN has no live station for Yiwu (last reading 2026-07-30) or Guangzhou (2025-03-04); checked 2026-11-10.
INTL_CITIES: list[dict] = [
    _intl("tokyo", "Tokyo", "도쿄", _JP, 35.6762, 139.6503, "Asia/Tokyo", "tokyo"),
    _intl("osaka", "Osaka", "오사카", _JP, 34.6937, 135.5023, "Asia/Tokyo", "osaka"),
    _intl("kyoto", "Kyoto", "교토", _JP, 35.0116, 135.7681, "Asia/Tokyo", "kyoto"),
    _intl("fukuoka", "Fukuoka", "후쿠오카", _JP, 33.5904, 130.4017, "Asia/Tokyo", "fukuoka"),
    _intl("beijing", "Beijing", "베이징", _CN, 39.9042, 116.4074, "Asia/Shanghai", "beijing"),
    _intl("shanghai", "Shanghai", "상하이", _CN, 31.2304, 121.4737, "Asia/Shanghai", "shanghai"),
    _intl("qingdao", "Qingdao", "칭다오", _CN, 36.0671, 120.3826, "Asia/Shanghai", "qingdao"),
    _intl("yiwu", "Yiwu", "이우", _CN, 29.3068, 120.0750, "Asia/Shanghai", None),
    _intl("shenzhen", "Shenzhen", "선전", _CN, 22.5431, 114.0579, "Asia/Shanghai", "shenzhen"),
    _intl("guangzhou", "Guangzhou", "광저우", _CN, 23.1291, 113.2644, "Asia/Shanghai", None),
]

_intl_wx_cache = TTLKeyCache(3600)
_intl_aq_cache = TTLKeyCache(1800)
_intl_flight = SingleFlight()
_kr_air_cache = TTLKeyCache(1800)
_kr_air_flight = SingleFlight()
# AQICN station uids for each CITY_LIST AirKorea station (searched 2026-12-17); Hyoja-dong and
# Chodang-dong have no AQICN station, so Samcheon-dong (Jeonju) and Okcheon-dong (Gangneung) stand in.
_AQICN_KR_UIDS = {
    "종로구": 1689, "강남구": 1667, "마포구": 1679, "성동구": 1682, "광진구": 1672, "노원구": 1675,
    "강서구": 1670, "송파구": 1684, "송도": 10480, "신흥": 1730, "인계동": 1704, "정자동": 3940,
    "행신동": 3930, "기흥": 3962, "아름동": 9010, "노은동": 3984, "복대동": 4528, "만촌동": 4003,
    "학장동": 1757, "삼산동": 3994, "평동": 12970, "효자동": 1803, "초당동": 1731, "이도동": 4042,
}  # fmt: skip
# AQICN reports US EPA AQI (pre-2024 breakpoints, matched against AirKorea readings 2026-12-17):
# (aqi_lo, aqi_hi, conc_lo, conc_hi) in ug/m3.
_PM25_BP = (
    (0, 50, 0.0, 12.0), (51, 100, 12.1, 35.4), (101, 150, 35.5, 55.4),
    (151, 200, 55.5, 150.4), (201, 300, 150.5, 250.4), (301, 500, 250.5, 500.4),
)  # fmt: skip
_PM10_BP = (
    (0, 50, 0, 54), (51, 100, 55, 154), (101, 150, 155, 254),
    (151, 200, 255, 354), (201, 300, 355, 424), (301, 500, 425, 604),
)  # fmt: skip
_kma_cache = TTLKeyCache(1800)
_kma_flight = SingleFlight()
# Last good Korean readings per key, served when a click budget expires on an empty source.
_KR_LAST_GOOD_MAX_AGE = 3 * 3600
_kr_last_good: dict[tuple, tuple[dict, float, str]] = {}


def _kr_last_good_put(key: tuple, value: dict) -> None:
    _kr_last_good[key] = (value, time.monotonic(), datetime.now(KST).strftime("%Y-%m-%d"))


def _kr_last_good_get(key: tuple) -> dict | None:
    entry = _kr_last_good.get(key)
    if entry is None or time.monotonic() - entry[1] > _KR_LAST_GOOD_MAX_AGE:
        return None
    # A forecast from before midnight KST describes yesterday.
    return entry[0] if entry[2] == datetime.now(KST).strftime("%Y-%m-%d") else None


KR_MAJOR_CITIES = ("서울 종로", "부산")


async def fetch_nager_holidays(year: int, country_code: str) -> list:
    """Return holiday list for the year+country, cached per (year, country_code)."""
    key = (year, country_code)
    if key in _holiday_cache:
        return _holiday_cache[key]
    url = f"https://date.nager.at/api/v3/PublicHolidays/{year}/{country_code}"
    try:
        session = _get_session()
        async with session.get(url, timeout=T_FAST) as r:
            r.raise_for_status()
            data = await r.json(content_type=None)
            if not isinstance(data, list):
                logger.warning(
                    "fetch_nager_holidays body is not a list (%s/%s): %s",
                    year,
                    country_code,
                    type(data).__name__,
                )
                _rec_fail(
                    "Nager.Date",
                    f"{country_code} body {type(data).__name__}",
                    after_s=48 * 60 * 60,
                )
                return []
            _holiday_cache[key] = data
            _rec_ok("Nager.Date")
            return data
    except Exception as e:
        logger.warning("fetch_nager_holidays failed (%s/%s): %s", year, country_code, e)
        _rec_fail("Nager.Date", _exc_detail(e), after_s=48 * 60 * 60)
        return []


def get_foreign_holidays_today(date_str: str) -> list:
    """Today's JP/US holidays as {country_code, name, local_name} ("YYYY-MM-DD" date_str).

    Cache only: call fetch_nager_holidays first."""
    results = []
    for cc in ("JP", "US"):
        try:
            year = int(date_str[:4])
        except (ValueError, IndexError):
            continue
        cached = _holiday_cache.get((year, cc), [])
        for h in cached:
            if h.get("date") == date_str:
                results.append(
                    {
                        "country_code": cc,
                        "name": h.get("name", ""),
                        "local_name": h.get("localName", ""),
                    }
                )
    return results


_AIR_MAX_AGE_H = 3


def _air_fresh(ts: datetime | None) -> bool:
    # Unparseable timestamps count as stale: an unverifiable reading must not be shown as current.
    return ts is not None and datetime.now(KST) - ts <= timedelta(hours=_AIR_MAX_AGE_H)


def _aqicn_fresh(t) -> bool:
    # data.time.s is station-local "YYYY-MM-DD HH:MM:SS"; data.time.tz is its UTC offset.
    try:
        ts = datetime.fromisoformat(f"{t['s']}{t.get('tz') or ''}")
    except (TypeError, KeyError, ValueError, AttributeError):
        return False
    return _air_fresh(ts if ts.tzinfo else None)


def _aqi_to_conc(aqi: float | None, breakpoints: tuple) -> float | None:
    """Invert a US EPA sub-index to a concentration; None above the table."""
    if aqi is None or aqi < 0:
        return None
    for aqi_lo, aqi_hi, c_lo, c_hi in breakpoints:
        if aqi <= aqi_hi:
            return round(c_lo + (max(aqi, aqi_lo) - aqi_lo) * (c_hi - c_lo) / (aqi_hi - aqi_lo), 1)
    return None


async def fetch_kr_air(station_name: str, session: aiohttp.ClientSession) -> MorningAir | None:
    """Korean PM2.5 / PM10 for a CITY_LIST station via its AQICN feed (cached 30 min)."""
    cached = _kr_air_cache.get(station_name)
    if cached is not None:
        return cached

    async def _run() -> MorningAir | None:
        uid = _AQICN_KR_UIDS.get(station_name)
        aq = await fetch_aqicn(f"@{uid}", session) if uid else None
        if not aq:
            return None
        pm25 = _aqi_to_conc(aq.get("pm25"), _PM25_BP)
        pm10 = _aqi_to_conc(aq.get("pm10"), _PM10_BP)
        if pm25 is None and pm10 is None:
            return None
        result: MorningAir = {"pm25": pm25, "pm10": pm10, "time": aq.get("time", "")}
        _kr_air_cache.set(station_name, result)
        _kr_last_good_put(("air", station_name), result)
        return result

    return await _kr_air_flight.run(station_name, _run)


# City feeds that went >3h stale on and off all day (2026-11/12 logs: kyoto 1164, qingdao 627);
# same-city stations tried in order when the main feed is stale or fails.
_AQICN_BACKUPS = {
    "kyoto": ("@1959", "@2119"),  # Kyoto City Hall, Mibu (Nakagyo-ku)
    "qingdao": ("@512", "@513"),  # Shinan No. 1, Tuandao
}


async def fetch_aqicn(city_slug: str, session: aiohttp.ClientSession) -> MorningAir | None:
    """Fetch AQI for a city from AQICN/WAQI, falling back to `_AQICN_BACKUPS` stations.
    Returns {"aqi", "pm25", "pm10", "time"} or None; non-numeric readings ("-") become None."""
    if not AQICN_TOKEN:
        return None
    slugs = (city_slug, *_AQICN_BACKUPS.get(city_slug, ()))
    for i, slug in enumerate(slugs):
        result = await _fetch_aqicn_one(slug, session, city=city_slug, last=i == len(slugs) - 1)
        if result is not None:
            return result
    return None


async def _fetch_aqicn_one(
    city_slug: str, session: aiohttp.ClientSession, *, city: str, last: bool
) -> MorningAir | None:
    url = f"https://api.waqi.info/feed/{city_slug}/"
    try:
        async with session.get(url, params={"token": AQICN_TOKEN}, timeout=T_FAST) as r:
            r.raise_for_status()
            data = await r.json(content_type=None)
            if data.get("status") != "ok":
                # HTTP 200 with status != "ok" is how AQICN reports an expired/revoked
                # token; must count as failure or a dead key goes unnoticed and the briefing goes quiet.
                logger.warning("fetch_aqicn bad status (%s): %s", city_slug, data.get("status"))
                _rec_fail("AQICN", f"status={data.get('status')}")
                return None
            _rec_ok("AQICN", recover_after_s=20 * 60)
            d = data["data"]
            # Staleness is tracked per city: "AQICN" is shared by every city in one tick.
            stale_source = f"AQICN stale {city}"
            if not _aqicn_fresh(d.get("time")):
                logger.log(
                    logging.WARNING if last else logging.DEBUG,
                    "fetch_aqicn: reading older than %dh (%s)",
                    _AIR_MAX_AGE_H,
                    city_slug,
                )
                if last:
                    _rec_fail(stale_source, f"no station newer than {_AIR_MAX_AGE_H}h")
                return None
            _rec_ok(stale_source)
            iaqi = d.get("iaqi", {})
            return {
                "aqi": _numeric_or_none(d.get("aqi")),
                "pm25": _numeric_or_none(iaqi.get("pm25", {}).get("v")),
                "pm10": _numeric_or_none(iaqi.get("pm10", {}).get("v")),
                "time": (d.get("time") or {}).get("s", "")[:16],
            }
    except Exception as e:
        logger.warning("fetch_aqicn failed (%s): %s %s", city_slug, type(e).__name__, e)
        _rec_fail("AQICN", _exc_detail(e))
        return None


# (lat, lon) -> (last known good result, monotonic timestamp). Bounded: serving a
# day-old forecast as today's is worse than showing nothing for that city.
_openmeteo_stale: dict[tuple, tuple[dict, float]] = {}
_OPENMETEO_STALE_MAX_AGE = 24 * 3600
# 2026-11-16..18 every Open-Meteo call timed out inside the long-lived shared session
# while a fresh session answered in 0.4s, so a timeout streak swaps the session.
_OPENMETEO_RECYCLE_AFTER = 3
_openmeteo_timeouts = 0


def _openmeteo_get_stale(cache_key: tuple, tz: str) -> dict | None:
    entry = _openmeteo_stale.get(cache_key)
    if entry is None:
        return None
    result, stored_at = entry
    # Within 24 h the cached day can still be yesterday in the city's timezone.
    today = datetime.now(ZoneInfo(tz)).strftime("%Y-%m-%d")
    if time.monotonic() - stored_at > _OPENMETEO_STALE_MAX_AGE or result.get("date") != today:
        _openmeteo_stale.pop(cache_key, None)
        return None
    return result


async def fetch_openmeteo(
    lat: float, lon: float, tz: str, session: aiohttp.ClientSession
) -> dict | None:
    """Today's Open-Meteo weather {"tmax", "tmin", "pop", "wcode", "date"} or None (no API key).
    Falls back to a same-day last known good result on transient failure."""
    global _openmeteo_timeouts
    url = "https://api.open-meteo.com/v1/forecast"
    params = {
        "latitude": lat,
        "longitude": lon,
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code",
        "timezone": tz,
        "forecast_days": 1,
    }
    cache_key = (lat, lon)
    try:
        async with session.get(url, params=params, timeout=T_NORMAL) as r:
            r.raise_for_status()
            data = await r.json(content_type=None)
            daily = data.get("daily", {})

            def _first(key):
                vals = daily.get(key, [])
                return vals[0] if vals else None

            tmax = _first("temperature_2m_max")
            tmin = _first("temperature_2m_min")
            pop = _first("precipitation_probability_max")
            wcode = _first("weather_code")
            if tmax is None and tmin is None:
                return _openmeteo_get_stale(cache_key, tz)
            result = {
                "tmax": tmax,
                "tmin": tmin,
                "pop": int(pop) if pop is not None else None,
                "wcode": int(wcode) if wcode is not None else None,
                "date": _first("time"),
            }
            _openmeteo_stale[cache_key] = (result, time.monotonic())
            _openmeteo_timeouts = 0
            failure_alert.record_success("Open-Meteo")
            return result
    except Exception as e:
        logger.warning(
            "fetch_openmeteo failed (lat=%s,lon=%s): %s %s", lat, lon, type(e).__name__, e
        )
        failure_alert.record_failure(
            "Open-Meteo", after_s=50 * 60, detail=f"{type(e).__name__} {e}"
        )
        if isinstance(e, asyncio.TimeoutError):
            _openmeteo_timeouts += 1
            if _openmeteo_timeouts >= _OPENMETEO_RECYCLE_AFTER:
                _openmeteo_timeouts = 0
                recycle_session("Open-Meteo timeout streak")
        return _openmeteo_get_stale(cache_key, tz)


_KMA_BASE_HOURS = (2, 5, 8, 11, 14, 17, 20, 23)


async def _kma_fetch_base(
    nx: int, ny: int, session: aiohttp.ClientSession, base_dt: datetime, now: datetime
) -> dict | None:
    """Single KMA getVilageFcst call for a given base_dt. Returns parsed dict or None."""
    url = "https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0/getVilageFcst"
    params = {
        "serviceKey": KMA_KEY,
        "pageNo": 1,
        "numOfRows": 500,
        "dataType": "JSON",
        "base_date": base_dt.strftime("%Y%m%d"),
        "base_time": base_dt.strftime("%H%M"),
        "nx": nx,
        "ny": ny,
    }
    try:
        async with session.get(url, params=params, timeout=_DATA_GO_KR_TIMEOUT) as r:
            r.raise_for_status()
            data = await r.json(content_type=None)
            items = data.get("response", {}).get("body", {}).get("items", {}).get("item", [])
            if not items:
                # An empty item list is what a rejected key looks like here, so it
                # must not clear the failure streak; NODATA ("03") is not a failure.
                code = _data_go_kr_result_code(data)
                logger.warning(
                    "_kma_fetch_base returned no items (nx=%s,ny=%s,base=%s,resultCode=%s)",
                    nx,
                    ny,
                    base_dt.strftime("%H%M"),
                    code,
                )
                if code != "03":
                    _rec_fail("KMA forecast (data.go.kr)", f"empty items, resultCode={code}")
                return None
            _rec_ok("KMA forecast (data.go.kr)", recover_after_s=20 * 60)

            today = now.strftime("%Y%m%d")
            target_time = f"{now.hour:02d}00"
            result: dict = {}

            for item in items:
                if item.get("fcstDate") != today:
                    continue
                cat = item.get("category", "")
                val = item.get("fcstValue", "")
                ftime = item.get("fcstTime", "")

                if cat in ("TMN", "TMX") and cat.lower() not in result:
                    try:
                        result[cat.lower()] = float(val)
                    except (ValueError, TypeError):
                        pass
                elif cat in ("TMP", "POP", "SKY", "PTY"):
                    if ftime >= target_time and cat.lower() not in result:
                        try:
                            result[cat.lower()] = int(float(val))
                        except (ValueError, TypeError):
                            pass

            return result if result else None
    except Exception as e:
        logger.warning(
            "_kma_fetch_base failed (nx=%s,ny=%s,base=%s): %s %s",
            nx,
            ny,
            base_dt.strftime("%H%M"),
            type(e).__name__,
            e,
        )
        _rec_fail("KMA forecast (data.go.kr)", _exc_detail(e))
        return None


async def fetch_kma_forecast(
    nx: int, ny: int, session: aiohttp.ClientSession
) -> MorningWeather | None:
    """KMA short-term forecast {tmp, pop, sky, pty, tmn, tmx} for a grid point, or None.

    Newest base for the current hour; TMN/TMX fall back to the 02:00 base once their slot passed."""
    if not KMA_KEY:
        return None

    now = datetime.now(KST)

    # Most recent available base time; KMA publishes a base ~10 min after its hour.
    published = now - timedelta(minutes=10)
    if published.hour < _KMA_BASE_HOURS[0]:
        main_base = (published - timedelta(days=1)).replace(
            hour=23, minute=0, second=0, microsecond=0
        )
    else:
        bh = max(h for h in _KMA_BASE_HOURS if h <= published.hour)
        main_base = published.replace(hour=bh, minute=0, second=0, microsecond=0)

    # The parse picks the current hour's slot and "today" from now; one base stays current 3 h.
    key = f"{nx},{ny},{main_base:%Y%m%d%H%M},{now:%Y%m%d%H}"
    cached = _kma_cache.get(key)
    if cached is not None:
        return cached

    async def _run() -> MorningWeather | None:
        out, from_main = await _kma_forecast_uncached(nx, ny, session, now, main_base)
        if out is not None:
            _kr_last_good_put(("kma", nx, ny), out)
            # Low/high come from a fallback base that can fail alone; keep a partial result briefly.
            whole = out.get("tmn") is not None and out.get("tmx") is not None
            _kma_cache.set(key, out, ttl=None if whole and from_main else 120)
        return out

    return await _kma_flight.run(key, _run)


async def _kma_forecast_uncached(
    nx: int, ny: int, session: aiohttp.ClientSession, now: datetime, main_base: datetime
) -> tuple[MorningWeather | None, bool]:
    result = await _kma_fetch_base(nx, ny, session, main_base, now)
    from_main = result is not None
    if result is None:
        # KMA sometimes answers NODATA for the newest base well past its ~10 min lag
        # (2026-12-19: base 1400 still empty at 15:00); the previous base still covers now.
        result = await _kma_fetch_base(nx, ny, session, main_base - timedelta(hours=3), now)
    if result is None:
        result = {}

    # TMN/TMX are published at fcstTime=0600/1500; the current base may have
    # dropped them if their time is past.  Retry with the 02:00 base which
    # always includes today's daily min/max.
    if (result.get("tmn") is None or result.get("tmx") is None) and main_base.hour != 2:
        fallback_base = now.replace(hour=2, minute=0, second=0, microsecond=0)
        fallback = await _kma_fetch_base(nx, ny, session, fallback_base, now)
        if fallback:
            if result.get("tmn") is None:
                result["tmn"] = fallback.get("tmn")
            if result.get("tmx") is None:
                result["tmx"] = fallback.get("tmx")

    return (result if result else None), from_main


# date -> answer; only clean lookups are stored, so a timeout retries next call.
_special_date_cache: dict[str, str | None] = {}
# day -> (answer,); unclean lookups are remembered briefly so failing endpoints are not re-hit per press.
_special_date_unclean = TTLKeyCache(600)
_special_date_flight = SingleFlight()


async def fetch_special_date(dt: datetime) -> str | None:
    """Special date name (holiday, anniversary or seasonal division) for the date, or None."""
    if not ASTRO_KEY:
        return None
    day = dt.strftime("%Y%m%d")
    if day in _special_date_cache:
        return _special_date_cache[day]
    held = _special_date_unclean.get(day)
    if held is not None:
        return held[0]

    async def _work() -> str | None:
        name, clean = await _lookup_special_date(dt)
        if clean:
            _special_date_cache.clear()
            _special_date_cache[day] = name
        else:
            _special_date_unclean.set(day, (name,))
        return name

    return await _special_date_flight.run(day, _work)


async def _lookup_special_date(dt: datetime) -> tuple[str | None, bool]:
    """(name, clean): clean is False when any endpoint failed, so a miss is not trusted."""
    clean = True

    base = "https://apis.data.go.kr/B090041/openapi/service/SpcdeInfoService"
    params = {
        "serviceKey": ASTRO_KEY,
        "solYear": dt.strftime("%Y"),
        "solMonth": dt.strftime("%m"),
        # The API ignores solDay and pages at 10 rows; April 2026 has 13 anniversaries.
        "numOfRows": 50,
        "_type": "json",
    }
    endpoints = [
        f"{base}/getHoliDeInfo",
        f"{base}/getAnniversaryInfo",
        f"{base}/get24DivisionsInfo",
    ]
    session = _get_session()
    for url in endpoints:
        # One streak per endpoint: a healthy endpoint's success must not reset a broken one.
        label = f"SpcdeInfo {url.rsplit('/', 1)[-1]} (data.go.kr)"
        try:
            async with session.get(url, params=params, timeout=_DATA_GO_KR_TIMEOUT) as r:
                data = await r.json(content_type=None)
                code = _data_go_kr_result_code(data)
                if code == "00":
                    _rec_ok(label)
                items = data.get("response", {}).get("body", {}).get("items") or {}
                if not items:
                    # Most days have no entry ("00"/"03"); any other code is an API error.
                    if code not in ("00", "03"):
                        _rec_fail(label, f"empty items, resultCode={code}")
                        clean = False
                    continue
                item_list = items.get("item")
                if isinstance(item_list, dict):
                    item_list = [item_list]
                if not isinstance(item_list, list):
                    continue
                today_int = int(dt.strftime("%Y%m%d"))
                for item in item_list:
                    if not isinstance(item, dict):
                        continue
                    if int(item.get("locdate", 0)) != today_int:
                        continue
                    name = item.get("dateName") or item.get("name")
                    if name:
                        return str(name), clean
        except Exception as e:
            logger.warning("fetch_special_date failed (%s): %s %s", url, type(e).__name__, e)
            _rec_fail(label, _exc_detail(e))
            clean = False
    return None, clean


_bg_tasks: set[asyncio.Task] = set()


async def _within(awaitable, budget: float | None):
    """Await with a time budget; None on timeout while the shielded task keeps filling caches."""
    if budget is None:
        return await awaitable
    task = asyncio.ensure_future(awaitable)
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)
    task.add_done_callback(lambda t: t.cancelled() or t.exception())
    try:
        return await asyncio.wait_for(asyncio.shield(task), budget)
    except TimeoutError:
        return None


async def fetch_morning_briefing(
    user_cities: list[str] | None = None,
    intl_keys: list[str] | None = None,
    *,
    special_timeout: float | None = None,
    budget: float | None = None,
) -> tuple[str | None, list[dict], list[dict], list]:
    """Fetch all briefing data in parallel -> (special_date, intl_results, city_rows, foreign_holidays).

    intl_keys None = default pair, [] = none; a source past `budget` s gives stale/None."""
    if not user_cities:
        user_cities = ["서울 종로"]

    now = datetime.now(KST)

    session = _get_session()

    async def _fetch_intl(cfg: dict) -> dict:
        key = cfg["key"]
        # The local date is part of the weather key: a forecast cached before midnight is yesterday's.
        local_day = datetime.now(ZoneInfo(cfg["tz"])).date().isoformat()
        wx_key = f"{key}:{local_day}"
        aq = _intl_aq_cache.get(key)
        wx = _intl_wx_cache.get(wx_key)

        async def _aq_stored():
            # Stores inside the shielded task so a result past the budget serves the next click.
            res = await fetch_aqicn(cfg["aqicn"], session)
            if isinstance(res, dict):
                _intl_aq_cache.set(key, res)
            return res

        aq_coro = (
            _within(_intl_flight.run(("aq", key), _aq_stored), budget)
            if aq is None and cfg.get("aqicn")
            else asyncio.sleep(0)
        )
        wx_coro = (
            _within(
                _intl_flight.run(
                    ("wx", wx_key),
                    lambda: fetch_openmeteo(cfg["lat"], cfg["lon"], cfg["tz"], session),
                ),
                budget,
            )
            if wx is None
            else asyncio.sleep(0)
        )
        new_aq, new_wx = await asyncio.gather(aq_coro, wx_coro, return_exceptions=True)
        if isinstance(new_aq, dict):
            aq = new_aq
            _intl_aq_cache.set(key, aq)
        if isinstance(new_wx, dict):
            wx = new_wx
            if str(wx.get("date", local_day)) == local_day:
                _intl_wx_cache.set(wx_key, wx)
        elif wx is None and budget is not None:
            wx = _openmeteo_get_stale((cfg["lat"], cfg["lon"]), cfg["tz"])
        return {**cfg, "aq": aq, "wx": wx}

    wanted = set(DEFAULT_INTL_KEYS if intl_keys is None else intl_keys)
    intl_tasks = [_fetch_intl(cfg) for cfg in INTL_CITIES if cfg["key"] in wanted]

    async def _fetch_kr(name: str) -> dict | None:
        info = _CITY_MAP.get(name)
        if not info:
            return None
        stn, nx, ny = info
        aq, wx = await asyncio.gather(
            _within(fetch_kr_air(stn, session), budget),
            _within(fetch_kma_forecast(nx, ny, session), budget),
            return_exceptions=True,
        )
        if isinstance(aq, Exception):
            aq = None
        if isinstance(wx, Exception):
            wx = None
        if budget is not None:
            aq = aq or _kr_last_good_get(("air", stn))
            wx = wx or _kr_last_good_get(("kma", nx, ny))
        return {"name": name, "aq": aq, "wx": wx}

    has_seoul = any(c.startswith("서울") for c in user_cities)
    major_names = [
        n for n in KR_MAJOR_CITIES if n not in user_cities and not (n == "서울 종로" and has_seoul)
    ]
    kr_tasks = [_fetch_kr(name) for name in [*user_cities, *major_names]]

    async def _special() -> str | None:
        if budget is not None:
            # Shielded so a slow first lookup of the day still fills the cache for the next click.
            return await _within(fetch_special_date(now), min(budget, special_timeout or budget))
        if special_timeout is None:
            return await fetch_special_date(now)
        try:
            return await asyncio.wait_for(fetch_special_date(now), special_timeout)
        except TimeoutError:
            return None

    all_results = await asyncio.gather(
        asyncio.gather(*intl_tasks),
        asyncio.gather(*kr_tasks),
        _special(),
        _within(fetch_nager_holidays(now.year, "JP"), budget),
        _within(fetch_nager_holidays(now.year, "US"), budget),
        return_exceptions=True,
    )

    intl_results = none_if_exc(all_results[0], [])
    kr_results = none_if_exc(all_results[1], [])
    special = none_if_exc(all_results[2])
    today_str = now.strftime("%Y-%m-%d")
    foreign_holidays = get_foreign_holidays_today(today_str)

    # Supplement with NYSE market holidays not covered by Nager.Date (e.g. Good Friday)
    from utils.market_calendar import get_us_holiday_name

    # The KST calendar date, as Nager uses: at 08:30 KST the ET clock is still on yesterday.
    us_mkt_holiday = get_us_holiday_name(now.replace(tzinfo=ET))
    if us_mkt_holiday and not any(h["country_code"] == "US" for h in foreign_holidays):
        foreign_holidays.append(
            {
                "country_code": "US",
                "name": us_mkt_holiday,
                "local_name": us_mkt_holiday,
            }
        )

    city_rows = [
        {**r, "major": True} if r["name"] in major_names else r for r in kr_results if r is not None
    ]
    return special, list(intl_results), city_rows, foreign_holidays
