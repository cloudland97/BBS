import logging
import os
from datetime import date, datetime, timedelta
from functools import lru_cache

from config import ET, KST
from utils import failure_alert
from utils.http_session import T_FAST, get_session

logger = logging.getLogger(__name__)


def get_nasdaq_open_kst() -> str:
    today = datetime.now(ET).date()
    open_et = datetime(today.year, today.month, today.day, 9, 30, tzinfo=ET)
    return open_et.astimezone(KST).strftime("%H:%M")


def get_nasdaq_close_kst() -> str:
    now_et = datetime.now(ET)
    today = now_et.date()
    early = today in _us_half_days(today.year) and is_nasdaq_trading_day(now_et)
    close_hour = 13 if early else 16
    close_et = datetime(today.year, today.month, today.day, close_hour, 0, tzinfo=ET)
    return close_et.astimezone(KST).strftime("%H:%M")


def _observed(d: date) -> date:
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def _nth_weekday(y: int, mo: int, wd: int, n: int) -> date:
    if n > 0:
        d = date(y, mo, 1)
        d += timedelta(days=(wd - d.weekday()) % 7 + (n - 1) * 7)
    else:
        nxt = date(y, mo + 1, 1) if mo < 12 else date(y + 1, 1, 1)
        d = nxt - timedelta(days=1)
        d -= timedelta(days=(d.weekday() - wd) % 7)
    return d


def _easter(y: int) -> date:
    a = y % 19
    b, c = divmod(y, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    mo = (h + l - 7 * m + 114) // 31
    day = (h + l - 7 * m + 114) % 31 + 1
    return date(y, mo, day)


@lru_cache(maxsize=4)
def _us_market_holidays(year: int) -> frozenset:

    holidays = {_observed(date(year, mo, day)) for mo, day in [(1, 1), (6, 19), (7, 4), (12, 25)]}
    holidays |= {
        _nth_weekday(year, 1, 0, 3),
        _nth_weekday(year, 2, 0, 3),
        _nth_weekday(year, 5, 0, -1),
        _nth_weekday(year, 9, 0, 1),
        _nth_weekday(year, 11, 3, 4),
        _easter(year) - timedelta(days=2),
    }
    return frozenset(holidays)


@lru_cache(maxsize=4)
def _us_half_days(year: int) -> frozenset:
    return frozenset(
        {
            _nth_weekday(year, 11, 3, 4) + timedelta(days=1),
            date(year, 7, 3),
            date(year, 12, 24),
        }
    )


@lru_cache(maxsize=1)
def _extra_closures() -> frozenset:
    out: set[date] = set()
    bad: list[str] = []
    for tok in os.environ.get("MARKET_EXTRA_CLOSURES", "").split(","):
        tok = tok.strip()
        if not tok:
            continue
        try:
            out.add(date.fromisoformat(tok))
        except ValueError:
            bad.append(tok)
    if bad:
        logger.error("MARKET_EXTRA_CLOSURES: not YYYY-MM-DD, closures ignored: %s", ", ".join(bad))
    return frozenset(out)


def is_nasdaq_trading_day(dt_et: datetime) -> bool:
    if dt_et.weekday() >= 5:
        return False
    d = dt_et.date()
    return d not in _us_market_holidays(dt_et.year) and d not in _extra_closures()


def get_us_holiday_name(dt_et: datetime) -> str | None:
    if dt_et.weekday() >= 5:
        return None
    holidays = _us_market_holidays(dt_et.year)
    d = dt_et.date()
    if d not in holidays:
        return None
    year = dt_et.year
    names: dict[date, str] = {
        _observed(date(year, 1, 1)): "New Year's Day",
        _nth_weekday(year, 1, 0, 3): "Martin Luther King Jr. Day",
        _nth_weekday(year, 2, 0, 3): "Presidents' Day",
        _easter(year) - timedelta(days=2): "Good Friday",
        _nth_weekday(year, 5, 0, -1): "Memorial Day",
        _observed(date(year, 6, 19)): "Juneteenth",
        _observed(date(year, 7, 4)): "Independence Day",
        _nth_weekday(year, 9, 0, 1): "Labor Day",
        _nth_weekday(year, 11, 3, 4): "Thanksgiving Day",
        _observed(date(year, 12, 25)): "Christmas Day",
    }
    return names.get(d, "US Holiday")


# KRX holidays include lunar dates (Seollal, Chuseok), so they come from Nager.Date per year.
# Fail-open: without holiday data a weekday trades, so a lookup failure never drops an alert.
_krx_holiday_cache: dict[int, frozenset] = {}
_krx_fetch_day: dict[int, str] = {}


def _krx_static_closures(year: int) -> set:
    return {
        date(year, 5, 1),
        date(year, 12, 31),
    }


async def refresh_krx_holidays(year: int) -> None:
    today = datetime.now(KST).date().isoformat()
    if _krx_fetch_day.get(year) == today:
        return
    _krx_fetch_day[year] = today

    url = f"https://date.nager.at/api/v3/PublicHolidays/{year}/KR"
    try:
        session = get_session()
        async with session.get(url, timeout=T_FAST) as r:
            r.raise_for_status()
            data = await r.json(content_type=None)
        if not isinstance(data, list):
            raise ValueError(f"body is {type(data).__name__}, not a list")
        days: set[date] = set()
        for h in data:
            if not isinstance(h, dict) or not h.get("date"):
                continue
            try:
                days.add(date.fromisoformat(h["date"]))
            except (ValueError, TypeError):
                continue
        if not days:
            raise ValueError("empty holiday list")
        _krx_holiday_cache[year] = frozenset(days | _krx_static_closures(year))
    except Exception as e:
        logger.warning("KRX holiday fetch failed (%d): %s %s", year, type(e).__name__, e)
        failure_alert.record_failure(
            "Nager KR", after_s=48 * 60 * 60, detail=f"{type(e).__name__}: {e}"
        )
        return
    failure_alert.record_success("Nager KR")


def is_krx_trading_day(d: date) -> bool:
    if d.weekday() >= 5:
        return False
    if d in _extra_closures():
        return False
    if d in _krx_static_closures(d.year):
        return False
    holidays = _krx_holiday_cache.get(d.year)
    if holidays is None:
        return True
    return d not in holidays
