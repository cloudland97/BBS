"""Policy rates: FOMC statement and BOK page/ECOS scrapers, and rate_alert_loop's recorded-rate keys."""

import asyncio
import html as html_lib
import logging
import re
from datetime import datetime, timedelta

import aiohttp

from config import BOK_API_KEY, KST, USER_AGENT
from utils.cache import TTLKeyCache
from utils.db_storage import latest_notification_key
from utils.http_session import T_FAST, get_session

logger = logging.getLogger(__name__)

_SCRAPE_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
}

_FED_BASE = "https://www.federalreserve.gov"

# Rates only change 8 times a year — 1-hour cache to avoid unnecessary scraping
_rate_cache = TTLKeyCache(default_ttl=3600)

# Sanity bounds shared by the Fed/BOK rate parsers below: a scraped rate outside
# this range, or jumping more than this much from the cached prior rate, is a
# parse error, not a real policy move.
_RATE_SANITY_MIN = 0.0
_RATE_SANITY_MAX = 15.0
_RATE_JUMP_MAX = 1.0
_RATE_RECORDED_MAX_AGE_DAYS = 30

# rate_alert_loop dedupe keys, matched on their shape rather than by counting
# underscores: the source name is whatever sits between the fixed prefix and the
# numeric tail, so a source id containing an underscore cannot shift the fields.
_RATE_KEY_RE = re.compile(
    r"^rate_(?P<source>.+?)_(?P<prev>\d+\.\d{2})_(?P<cur>\d+\.\d{2})_(?P<date>[\d.]*)$"
)
# Keys written before the prev/cur/date format carried only the current value.
_LEGACY_RATE_KEY_RE = re.compile(r"^rate_(?P<source>.+?)_(?P<cur>\d+(?:\.\d+)?)$")


def _last_recorded_rate(key: str) -> float | None:
    """Return the newest rate value rate_alert_loop already recorded for *key*, if any."""
    stored = latest_notification_key("market", f"rate_{key}_")
    if not stored:
        return None
    match = _RATE_KEY_RE.match(stored) or _LEGACY_RATE_KEY_RE.match(stored)
    if match is None or match.group("source") != key:
        logger.debug("unparseable stored rate key: %s", stored)
        return None
    return float(match.group("cur"))


# The operative sentence of an FOMC statement takes three shapes:
#
#   hold  ...federal funds rate at 5-1/4 to 5-1/2 percent
#   cut   ...federal funds rate by 1/2 percentage point to 4-3/4 to 5 percent
#   hike  ...federal funds rate to 5-1/4 to 5-1/2 percent
#
# Anchored on "federal funds rate", not a bare "target range", so a
# forward-guidance sentence cannot match instead.
_FED_RATE_PAT = re.compile(
    r"federal\s+funds\s+rate"
    # "by 1/2 percentage point" / "by 25 basis points" - cuts and hikes only.
    r"(?:\s+by\s+[\d\u2011\-]+(?:/\d+)?\s+(?:percentage\s+points?|basis\s+points?))?"
    # "at" holds the range, "to" moves it, "to remain at" is older hold wording.
    r"\s+(?:to\s+remain\s+)?(?:at|to)\s+"
    r"([\d\u2011\-]+(?:/\d+)?)\s+to\s+([\d\u2011\-]+(?:/\d+)?)\s+percent",
    re.IGNORECASE,
)


def _parse_fed_fraction(s: str) -> float | None:
    """Convert '3-1/2', '3-3/4' etc. (including Unicode hyphens) to float."""
    s = s.strip().replace("\u2011", "-").replace("\u2010", "-")
    m = re.match(r"^(\d+)-(\d+)/(\d+)$", s)
    if m:
        return int(m.group(1)) + int(m.group(2)) / int(m.group(3))
    # Bare fraction with no whole part: the zero-lower-bound era reads
    # "0 to 1/4 percent", and dropping it would silently discard the statement.
    m = re.match(r"^(\d+)/(\d+)$", s)
    if m and int(m.group(2)):
        return int(m.group(1)) / int(m.group(2))
    try:
        return float(s)
    except ValueError:
        return None


# Eight meetings a year: a hold run longer than this many statements keeps the
# oldest fetched date rather than fetching the whole calendar.
_FOMC_MAX_RELEASES = 12


def _fomc_statement_upper(page: str) -> float | None:
    """Upper bound from a statement page; markup (e.g. `<strong> </strong>`) and entities may split the sentence."""
    text = html_lib.unescape(re.sub(r"<[^>]+>", " ", page))
    m = _FED_RATE_PAT.search(re.sub(r"\s+", " ", text))
    return None if m is None else _parse_fed_fraction(m.group(2))


async def _fetch_fed_rate_from_fomc() -> tuple[float, float, str] | None:
    """Parse Fed FOMC press release -> (upper_rate, prev_upper_rate, date_str). None on failure."""
    cached = _rate_cache.get("fed")
    if cached is not None:
        return cached

    calendar_url = f"{_FED_BASE}/monetarypolicy/fomccalendars.htm"
    from utils.failure_alert import record_failure, record_success

    # Fetch errors are aggregated into one "Fed rate" failure per pass (see finally).
    fetch_errors: list[str] = []

    async def _fetch_text(session: aiohttp.ClientSession, url: str) -> str | None:
        try:
            async with session.get(url, headers=_SCRAPE_HEADERS, timeout=T_FAST) as r:
                r.raise_for_status()
                return await r.text()
        except Exception as e:
            logger.warning("FOMC fetch failed (%s): %s", url[-30:], e)
            fetch_errors.append(f"{url[-30:]}: {type(e).__name__}: {e}"[:120])
            return None

    try:
        session = get_session()
        html = await _fetch_text(session, calendar_url)
        if not html:
            if html is not None:
                fetch_errors.append("empty calendar page")
            return None

        date_codes = sorted(
            set(re.findall(r"/newsevents/pressreleases/monetary(\d{8})a\.htm", html)),
            reverse=True,
        )
        if len(date_codes) < 2:
            # The live calendar links every meeting of several years; under two links
            # on the real page means its markup changed.
            if "meeting calendar" in html.lower():
                record_failure(
                    "Fed rate parse", after_s=10 * 60, detail=f"{len(date_codes)} release links"
                )
            else:
                fetch_errors.append("calendar page without meeting links")
            return None

        # Newest first, three at a time, until the run of the current rate ends.
        # Every release must arrive and parse: a gap could hide the decision itself.
        rates: list[tuple[float, str]] = []
        for start in range(0, min(len(date_codes), _FOMC_MAX_RELEASES), 3):
            batch = date_codes[start : start + 3]
            urls = [f"{_FED_BASE}/newsevents/pressreleases/monetary{c}a.htm" for c in batch]
            texts = await asyncio.gather(*[_fetch_text(session, u) for u in urls])
            for code, text in zip(batch, texts):
                if not text:
                    if text is not None:
                        fetch_errors.append(f"empty release {code}")
                    return None
                upper = _fomc_statement_upper(text)
                if upper is None:
                    record_failure(
                        "Fed rate parse", after_s=10 * 60, detail=f"no rate in release {code}"
                    )
                    return None
                rates.append((upper, f"{code[2:4]}.{code[4:6]}.{code[6:8]}"))
            if any(r != rates[0][0] for r, _ in rates):
                break

        cur_rate = rates[0][0]
        run = next((i for i, (r, _) in enumerate(rates) if r != cur_rate), len(rates))
        # Decision date = the oldest statement still carrying the current rate.
        cur_date = rates[run - 1][1]
        prev_rate = rates[run][0] if run < len(rates) else cur_rate

        result = _accept_rate("fed", "Fed", cur_rate, prev_rate, cur_date)
        if result is None:
            record_failure("Fed rate parse", after_s=10 * 60, detail=f"sanity reject {cur_rate}")
        else:
            record_success("Fed rate parse")
        return result
    except Exception as e:
        logger.warning("FOMC page fetch failed: %s %s", type(e).__name__, e)
        fetch_errors.append(f"{type(e).__name__}: {e}"[:120])
        return None
    finally:
        if fetch_errors:
            record_failure("Fed rate", after_s=20 * 60, detail=fetch_errors[0])
        else:
            record_success("Fed rate")


def _accept_rate(
    key: str, label: str, cur_rate: float, prev_rate: float, date_str: str
) -> tuple[float, float, str] | None:
    """Range and jump check shared by every policy-rate source; caches and returns on pass."""
    if not (_RATE_SANITY_MIN <= cur_rate <= _RATE_SANITY_MAX):
        logger.warning("%s rate validation failed: %.2f%%", label, cur_rate)
        return None
    if abs(cur_rate - prev_rate) > _RATE_JUMP_MAX:
        logger.warning("%s rate delta too large: %.2f -> %.2f", label, prev_rate, cur_rate)
        return None
    # A "new" rate whose decision is already old was never observed changing:
    # the source is reading the wrong row (ECOS oldest-row read, 2026-10-22).
    recorded = _last_recorded_rate(key)
    if recorded is not None and abs(cur_rate - recorded) >= 0.001:
        try:
            age = (datetime.now(KST).date() - datetime.strptime(date_str, "%y.%m.%d").date()).days
        except ValueError:
            age = None
        if age is not None and age > _RATE_RECORDED_MAX_AGE_DAYS:
            logger.warning(
                "%s rate %.2f (%s) differs from recorded %.2f but is %d days old",
                label,
                cur_rate,
                date_str,
                recorded,
                age,
            )
            return None
    result = (cur_rate, prev_rate, date_str)
    _rate_cache.set(key, result)
    return result


def _decision_date(pairs: list[tuple[str, str]], cur_rate: float) -> str:
    """Decision date: first point of the current-rate run (the last point is today's redraw)."""
    idx = len(pairs) - 1
    while idx > 0 and float(pairs[idx - 1][1]) == cur_rate:
        idx -= 1
    return pairs[idx][0]


_ECOS_WINDOW_DAYS = 3 * 366


async def _fetch_bok_rate_from_web() -> tuple[float, float, str] | None:
    """Parse BOK English official page -> (current_rate, prev_rate, date_str). None on failure."""
    cached = _rate_cache.get("bok")
    if cached is not None:
        return cached

    url = "https://www.bok.or.kr/eng/singl/baseRate/progress.do?dataSeCd=01&menuNo=400016"
    from utils.failure_alert import record_failure, record_success

    try:
        session = get_session()
        async with session.get(url, headers=_SCRAPE_HEADERS) as r:
            r.raise_for_status()
            html = await r.text()

        # Remove JS block comments first: they hold commented-out old arrays.
        html_nc = re.sub(r"/\*.*?\*/", "", html, flags=re.DOTALL)
        # Last entry may have extra chars after date: ["2026/03/21 13", ...]
        pairs = re.findall(r'\["(\d{4}/\d{2}/\d{2})[^"]*",\s*([\d.]+)\]', html_nc)
        if len(pairs) < 2:
            # "Base Rate" marks the real rate page (not a maintenance body).
            if "base rate" in html.lower():
                record_failure(
                    "BOK rate parse", after_s=10 * 60, detail=f"web: {len(pairs)} chart points"
                )
        else:
            pairs.sort(key=lambda x: x[0])  # chronological by date; do not trust document order

            cur_rate = float(pairs[-1][1])
            prev_rate = next(
                (float(r) for _, r in reversed(pairs[:-1]) if float(r) != cur_rate),
                cur_rate,
            )
            # Decision date (YY.MM.DD), not the chart's trailing present-day point.
            dt = _decision_date(pairs, cur_rate)[2:].replace("/", ".")

            result = _accept_rate("bok", "BOK", cur_rate, prev_rate, dt)
            if result is None:
                # Falls through to ECOS like a page without chart data.
                record_failure(
                    "BOK rate parse", after_s=10 * 60, detail=f"web: sanity reject {cur_rate}"
                )
            else:
                record_success("BOK rate parse")
                record_success("BOK rate")
                return result
    except Exception as e:
        logger.warning("BOK web page fetch failed: %s %s", type(e).__name__, e)

    # ECOS API fallback (when BOK_API_KEY is set)
    if BOK_API_KEY:
        try:
            # Rows come oldest first and rows 1..N are the first N, so the window
            # start sets which rows arrive; three years of daily rows fit in one page.
            since = (datetime.now(KST) - timedelta(days=_ECOS_WINDOW_DAYS)).strftime("%Y%m%d")
            ecos_url = (
                f"https://ecos.bok.or.kr/api/StatisticSearch/{BOK_API_KEY}"
                f"/json/kr/1/{_ECOS_WINDOW_DAYS + 10}/722Y001/D/{since}/20991231/0101000"
            )
            session = get_session()
            async with session.get(ecos_url) as r:
                r.raise_for_status()
                j = await r.json(content_type=None)
            rows = j.get("StatisticSearch", {}).get("row", [])
            if rows:
                # Daily series: the last row is today's redraw of the standing rate,
                # same trailing-run reading as the web chart.
                ecos_pairs = sorted((str(row["TIME"]), str(row["DATA_VALUE"])) for row in rows)
                cur_rate = float(ecos_pairs[-1][1])
                prev_rate = next(
                    (float(r) for _, r in reversed(ecos_pairs[:-1]) if float(r) != cur_rate),
                    cur_rate,
                )
                time_str = _decision_date(ecos_pairs, cur_rate)  # YYYYMMDD
                date_label = f"{time_str[2:4]}.{time_str[4:6]}.{time_str[6:8]}"
                result = _accept_rate("bok", "ECOS BOK", cur_rate, prev_rate, date_label)
                if result:
                    logger.info("ECOS API BOK rate collected: %.2f%% (%s)", cur_rate, date_label)
                    # Own label: an ECOS success must not reset the web-parse streak.
                    record_success("ECOS BOK parse")
                    record_success("BOK rate")
                    return result
                record_failure(
                    "ECOS BOK parse", after_s=10 * 60, detail=f"ECOS: sanity reject {cur_rate}"
                )
            else:
                record_failure("ECOS BOK parse", after_s=10 * 60, detail="ECOS: 200 with no rows")
        except Exception as e:
            logger.warning("ECOS API BOK rate fetch failed: %s %s", type(e).__name__, e)

    record_failure(
        "BOK rate",
        after_s=20 * 60,
        detail="web and ECOS both failed" if BOK_API_KEY else "web failed, BOK_API_KEY unset",
    )
    return None
