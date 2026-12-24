import json
import logging
import math
import re

import aiohttp
from curl_cffi import AsyncSession as _CurlSession

from config import USER_AGENT
from utils.cache import TTLCache
from utils.http_session import T_SLOW

logger = logging.getLogger(__name__)

_sc_cache = TTLCache(ttl=86400)

_SC_URL = "https://stockcircle.com/portfolio/cathie-wood"
_SC_UA = {"User-Agent": USER_AGENT}
_SC_IMPERSONATE = "chrome"
_SC_PAGE_JSON_URL = f"{_SC_URL}?page={{page}}&format=json"
_SC_MAX_PAGES = 6
_SC_AVG_TARGET = 96
_CA_COMBINED_URL = "https://cathiesark.com/ark-funds-combined/complete-holdings"

_AVG_KEYS = ("averageBuyPrice", "average_buy_price", "avgBuyPrice", "avg_buy_price")


def _avgs_from_json(node) -> dict[str, float]:
    avg: dict[str, float] = {}

    def walk(cur):
        if isinstance(cur, dict):
            tkr = cur.get("ticker") or cur.get("symbol")
            raw = next((cur[k] for k in _AVG_KEYS if cur.get(k)), None)
            if isinstance(tkr, str) and tkr.strip() and raw is not None:
                try:
                    value = float(raw)
                except (TypeError, ValueError) as e:
                    logger.debug("stockcircle avg cast failed for %s: %s", tkr, e)
                else:
                    if 0 < value < 1_000_000:
                        avg[tkr.strip().upper()] = value
            for v in cur.values():
                walk(v)
        elif isinstance(cur, list):
            for v in cur:
                walk(v)

    walk(node)
    return avg


def _next_data_avgs(html: str) -> dict[str, float]:
    m = re.search(
        r'<script[^>]+id="__NEXT_DATA__"[^>]*>(.*?)</script>',
        html,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not m:
        return {}
    try:
        return _avgs_from_json(json.loads(m.group(1)))
    except ValueError as e:
        logger.warning("stockcircle JSON parse failed: %s", e)
        return {}


async def _fetch_stockcircle_page(
    session: "_CurlSession", page: int
) -> tuple[dict[str, float], object]:
    """(averages, nextPage) of one follow-up page; ({}, None) when it cannot be read."""
    url = _SC_PAGE_JSON_URL.format(page=page)
    raw = ""
    try:
        r = await session.get(url, timeout=30)
        if r.status_code != 200:
            logger.info("stockcircle page%d json unavailable: status=%d", page, r.status_code)
            return {}, None
        raw = r.text
        data = json.loads(raw)
    except Exception as e:
        logger.info(
            "stockcircle page%d json failed: %s %s body=%s", page, type(e).__name__, e, raw[:300]
        )
        return {}, None

    avg = _avgs_from_json(data)
    next_page = None
    if isinstance(data, dict):
        next_page = data.get("nextPage")
        html = data.get("html")
        if not avg and isinstance(html, str):
            avg = _parse_stockcircle_html(html)
    if not avg:
        logger.info("stockcircle page%d json empty parse: body=%s", page, raw[:500])
    return avg, next_page


_AMOUNT_SUFFIX = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}


def _parse_abbrev_amount(raw: str) -> tuple[float, float]:
    """(value, half of the last displayed digit): "$1.0B" is 1e9 give or take 5e7."""
    cleaned = (raw or "").replace(",", "").replace("$", "").strip()
    if not cleaned:
        return 0.0, 0.0
    multiplier = _AMOUNT_SUFFIX.get(cleaned[-1].upper())
    if multiplier:
        cleaned = cleaned[:-1]
    scale = multiplier or 1.0
    try:
        value = float(cleaned) * scale
    except ValueError:
        return 0.0, 0.0
    return value, 0.5 * scale / 10 ** len(cleaned.partition(".")[2])


def _parse_cathiesark_combined(html: str) -> dict[str, dict]:
    text = re.sub(r"(?is)<script.*?</script>|<style.*?</style>", " ", html)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = re.sub(r"&nbsp;|&#160;", " ", text)
    text = re.sub(r"\s+", " ", text).strip()

    pattern = re.compile(
        r"(?<!\d)"
        r"(?P<rank>\d{1,3})\s+"
        r"(?P<ticker>[A-Z0-9.-]{1,10})\s+"
        r".+?"
        r"\$(?P<price>[\d,]+(?:\.\d+)?)\s+"
        r"\$(?P<market_value>[\d,.]+(?:[KMB]))\s+"
        r"\d+(?:\.\d+)?%",
        flags=re.DOTALL,
    )

    combined: dict[str, dict] = {}
    for m in pattern.finditer(text):
        ticker = m.group("ticker").upper()
        if ticker in combined:
            continue
        value, value_err = _parse_abbrev_amount(m.group("market_value"))
        price, price_err = _parse_abbrev_amount(m.group("price"))
        low_price = price - price_err
        combined[ticker] = {
            "rank": int(m.group("rank")),
            "market_value": value,
            "shares": round(value / price) if price else 0,
            # The page shows whole-dollar prices, so the share count is only known to this range.
            "shares_range": (
                (value - value_err) / (price + price_err),
                (value + value_err) / low_price if low_price > 0 else math.inf,
            ),
        }
    return combined


async def _fetch_cathiesark_combined_holdings(
    session: aiohttp.ClientSession,
) -> dict[str, dict]:
    try:
        async with session.get(_CA_COMBINED_URL, headers=_SC_UA, timeout=T_SLOW) as r:
            if r.status != 200:
                logger.info("cathiesark combined unavailable: status=%d", r.status)
                _record_ca_failure(f"status={r.status}")
                return {}
            html = await r.text()
    except Exception as e:
        logger.info("cathiesark combined fetch failed: %s %s", type(e).__name__, e)
        _record_ca_failure(f"{type(e).__name__}: {e}")
        return {}

    combined = _parse_cathiesark_combined(html)
    logger.info("cathiesark combined parsed: %d tickers", len(combined))
    if combined:
        from utils.failure_alert import record_success

        record_success("cathiesark.com")
    else:
        _record_ca_failure("page fetched but 0 tickers parsed")
    return combined


_CA_TRADES_URL = "https://cathiesark.com/ark-funds-combined/trades"
_NEXT_F_CHUNK = re.compile(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', re.S)
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parse_cathiesark_trades(html: str) -> list[dict] | None:
    chunks = [json.loads('"' + c + '"') for c in _NEXT_F_CHUNK.findall(html)]
    stream = "".join(chunks)
    marker = '"trades":['
    idx = stream.find(marker)
    if idx == -1:
        return None
    raw_rows, _ = json.JSONDecoder().raw_decode(stream, idx + len(marker) - 1)
    rows: list[dict] = []
    for r in raw_rows:
        if not isinstance(r, dict):
            continue
        date = str(r.get("date") or "").removeprefix("$D")[:10]
        shares = r.get("shares")
        if (
            not _ISO_DATE.match(date)
            or not r.get("fund")
            or not r.get("ticker")
            or not isinstance(shares, int)
            or isinstance(shares, bool)
        ):
            continue
        rows.append(
            {
                "date": date,
                "fund": r["fund"],
                "ticker": r["ticker"],
                "direction": r.get("direction"),
                "shares": shares,
                "etf_percent": r.get("weight"),
                "company": r.get("company_name"),
            }
        )
    return rows or None


async def _fetch_cathiesark_trades(session: aiohttp.ClientSession) -> list[dict] | None:
    from utils.failure_alert import record_failure, record_success

    def _fail(detail: str) -> None:
        logger.warning("cathiesark trades unavailable: %s", detail)
        record_failure("cathiesark trades", after_s=2 * 60 * 60, detail=detail)

    try:
        async with session.get(_CA_TRADES_URL, headers=_SC_UA, timeout=T_SLOW) as r:
            if r.status != 200:
                _fail(f"status={r.status}")
                return None
            html = await r.text()
        rows = _parse_cathiesark_trades(html)
    except Exception as e:
        _fail(type(e).__name__)
        return None
    if rows is None:
        _fail("no valid trade rows parsed")
        return None
    record_success("cathiesark trades")
    logger.info(
        "cathiesark trades parsed: %d rows, newest %s", len(rows), max(t["date"] for t in rows)
    )
    return rows


def _record_ca_failure(detail: str) -> None:
    from utils.failure_alert import record_failure

    record_failure(
        "cathiesark.com",
        after_s=60 * 60,
        detail=f"{detail} (Top-40 falls back to arkfunds aggregation)",
    )


async def _scrape_stockcircle_avgs() -> dict[str, float]:
    cached = _sc_cache.get()
    if cached is not None:
        return cached

    from utils.failure_alert import record_failure, record_success

    try:
        # stockcircle sits behind a Cloudflare TLS check; curl_cffi impersonates a real browser
        async with _CurlSession(impersonate=_SC_IMPERSONATE) as session:
            r = await session.get(_SC_URL, timeout=30)
            if r.status_code != 200:
                logger.warning("stockcircle fetch failed: status=%d", r.status_code)
                record_failure("stockcircle.com", after_s=60 * 60, detail=f"status={r.status_code}")
                return {}
            avg = _parse_stockcircle_html(r.text) | _next_data_avgs(r.text)
            page, next_page = 2, True
            while len(avg) < _SC_AVG_TARGET and page <= _SC_MAX_PAGES and next_page:
                page_avg, next_page = await _fetch_stockcircle_page(session, page)
                if not page_avg:
                    break
                avg |= page_avg
                page += 1
    except Exception as e:
        logger.warning("stockcircle scrape error: %s %s", type(e).__name__, e)
        record_failure("stockcircle.com", after_s=60 * 60, detail=type(e).__name__)
        return {}

    logger.info("stockcircle averages: %d tickers from %d pages", len(avg), page - 1)
    if avg:
        _sc_cache.set(avg)
        record_success("stockcircle.com")
    else:
        record_failure("stockcircle.com", after_s=60 * 60, detail="scrape produced no averages")
    return avg


def _parse_stockcircle_html(html: str) -> dict[str, float]:
    idx = html.find("Biggest Holdings")
    if idx != -1:
        html = html[idx:]

    avg: dict[str, float] = {}
    seen: set[str] = set()
    ticker_matches = list(re.finditer(r'href="/stocks/([a-z]+)"', html))
    for i, m in enumerate(ticker_matches):
        ticker = m.group(1).upper()
        if ticker in seen:
            continue
        seen.add(ticker)

        card_end = ticker_matches[i + 1].start() if i + 1 < len(ticker_matches) else len(html)
        avg_m = re.search(
            r"Average\s*Buy\s*Price[^$]*\$([0-9,]+\.?\d*)",
            html[m.start() : card_end],
            flags=re.IGNORECASE | re.DOTALL,
        )
        if avg_m:
            try:
                avg[ticker] = float(avg_m.group(1).replace(",", ""))
            except ValueError:
                pass
    return avg
