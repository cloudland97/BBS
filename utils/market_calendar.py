"""NASDAQ and KRX trading calendars: session times, holidays and the Nager.Date KRX fetch."""

import logging
import os
from datetime import date, datetime, timedelta
from functools import lru_cache

from config import ET, KST
from utils import failure_alert
from utils.http_session import T_FAST, get_session

logger = logging.getLogger(__name__)


def get_nasdaq_open_kst() -> str:
    today = datetime.now(ET).date()  # ET session date (not server-local naive date)
    open_et = datetime(today.year, today.month, today.day, 9, 30, tzinfo=ET)
    return open_et.astimezone(KST).strftime("%H:%M")


def get_nasdaq_close_kst() -> str:
    now_et = datetime.now(ET)  # ET session date (not server-local naive date)
    today = now_et.date()
    # Half-days (day after Thanksgiving, Jul 3, Dec 24) close early at 13:00 ET.
    early = today in _us_half_days(today.year) and is_nasdaq_trading_day(now_et)
    close_hour = 13 if early else 16
    close_et = datetime(today.year, today.month, today.day, close_hour, 0, tzinfo=ET)
    return close_et.astimezone(KST).strftime("%H:%M")


def _observed(d: date) -> date:
    """Adjust holiday date for weekends (Sat->Fri, Sun->Mon)."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def _nth_weekday(y: int, mo: int, wd: int, n: int) -> date:
    """n-th weekday (1-based). n=-1 means last."""
    if n > 0:
        d = date(y, mo, 1)
        d += timedelta(days=(wd - d.weekday()) % 7 + (n - 1) * 7)
    else:
        nxt = date(y, mo + 1, 1) if mo < 12 else date(y + 1, 1, 1)
        d = nxt - timedelta(days=1)
        d -= timedelta(days=(d.weekday() - wd) % 7)
    return d


def _easter(y: int) -> date:
    """Easter date (Anonymous Gregorian algorithm)."""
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
    """NYSE/NASDAQ holiday set (date objects). No external libraries needed."""

    holidays = {_observed(date(year, mo, day)) for mo, day in [(1, 1), (6, 19), (7, 4), (12, 25)]}
    holidays |= {
        _nth_weekday(year, 1, 0, 3),  # MLK Day (3rd Mon Jan)
        _nth_weekday(year, 2, 0, 3),  # Presidents' Day (3rd Mon Feb)
        _nth_weekday(year, 5, 0, -1),  # Memorial Day (last Mon May)
        _nth_weekday(year, 9, 0, 1),  # Labor Day (1st Mon Sep)
        _nth_weekday(year, 11, 3, 4),  # Thanksgiving (4th Thu Nov)
        _easter(year) - timedelta(days=2),  # Good Friday
    }
    return frozenset(holidays)


@lru_cache(maxsize=4)
def _us_half_days(year: int) -> frozenset:
    """13:00 ET early closes: day after Thanksgiving, Jul 3, Dec 24 (weekends not filtered here)."""
    return frozenset(
        {
            _nth_weekday(year, 11, 3, 4) + timedelta(days=1),
            date(year, 7, 3),
            date(year, 12, 24),
        }
    )


@lru_cache(maxsize=1)
def _extra_closures() -> frozenset:
    """KRX+US one-off closures from env MARKET_EXTRA_CLOSURES (ISO dates, comma-separated; read once)."""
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
        # One record: Telegram drops repeats within 5 min. An ignored date sends alerts on a closed day.
        logger.error("MARKET_EXTRA_CLOSURES: not YYYY-MM-DD, closures ignored: %s", ", ".join(bad))
    return frozenset(out)


def is_nasdaq_trading_day(dt_et: datetime) -> bool:
    """Check if ET datetime is a NASDAQ trading day (excludes weekends + US holidays)."""
    if dt_et.weekday() >= 5:
        return False
    d = dt_et.date()
    return d not in _us_market_holidays(dt_et.year) and d not in _extra_closures()


def get_us_holiday_name(dt_et: datetime) -> str | None:
    """Return the US market holiday name for the given ET date, or None if trading day."""
    if dt_et.weekday() >= 5:
        return None  # weekend, not a named holiday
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
    """KRX-only closures not reliably present in Nager.Date public-holiday data."""
    return {
        date(year, 5, 1),  # Labour Day (Workers' Day) - KRX closed
        date(year, 12, 31),  # Year-end market closure
    }


async def refresh_krx_holidays(year: int) -> None:
    """Refetch the Nager.Date holiday list for *year* once per KST day; keep the old list on failure.
    Safe to await from the market loop every tick: a no-op after today's attempt."""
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
        # One attempt per KST day per process (restarts add attempts), so 48 h spans three tries.
        failure_alert.record_failure(
            "Nager KR", after_s=48 * 60 * 60, detail=f"{type(e).__name__}: {e}"
        )
        return
    failure_alert.record_success("Nager KR")


def is_krx_trading_day(d: date) -> bool:
    """Fail-open KRX trading-day check: False on weekends and known holidays; a weekday
    whose year's holiday data has not loaded (pending or failed) counts as trading."""
    if d.weekday() >= 5:
        return False
    if d in _extra_closures():
        return False
    # Locally-known KRX closures apply even when the Nager fetch failed — these
    # are constants, not network-dependent, so they should never fail open.
    if d in _krx_static_closures(d.year):
        return False
    holidays = _krx_holiday_cache.get(d.year)
    if holidays is None:
        return True  # fail-open: holiday data unavailable -> assume tradable
    return d not in holidays
