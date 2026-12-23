"""StockCircle / CathiesArk scraping for ARK average buy prices and portfolio weights."""

import json
import logging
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
_SC_DEFAULT_MAX_ITEMS = 40
_SC_IMPERSONATE = "chrome"
_SC_PAGE_JSON_URL = f"{_SC_URL}?page={{page}}&format=json"
_SC_MAX_PAGES = 6
# stockcircle ranks by its own weighting, so walk deeper than the 40 rows we display
_SC_AVG_TARGET = 96
_CA_COMBINED_URL = "https://cathiesark.com/ark-funds-combined/complete-holdings"


# Portfolio weight is read with a declared unit per source field, never inferred
# from the value. A "0 < v <= 1 so it must be a fraction" guess turns a genuine
# 0.8% position into 80% and pushes it to the top of the ranking.
_WEIGHT_PERCENT_KEYS = (
    "percentOfPortfolio",
    "percent_of_portfolio",
    "portfolioPercent",
    "portfolio_percent",
    "weight",
)
# Fields that carry a 0-1 fraction instead. None are known today; a new source
# field belongs here rather than in a value-sniffing heuristic.
_WEIGHT_FRACTION_KEYS: tuple[str, ...] = ()


def _read_weight(node: dict) -> tuple[object | None, float]:
    """Return (raw weight value, multiplier that converts it to percent)."""
    for key in _WEIGHT_PERCENT_KEYS:
        value = node.get(key)
        if value is not None:
            return value, 1.0
    for key in _WEIGHT_FRACTION_KEYS:
        value = node.get(key)
        if value is not None:
            return value, 100.0
    return None, 1.0


def _extract_stockcircle_candidates(
    node,
) -> list[tuple[str, float | None, float | None]]:
    candidates: list[tuple[str, float | None, float | None]] = []

    def walk(cur):
        if isinstance(cur, dict):
            tkr = cur.get("ticker") or cur.get("symbol")
            if isinstance(tkr, str) and tkr.strip():
                avg = (
                    cur.get("averageBuyPrice")
                    or cur.get("average_buy_price")
                    or cur.get("avgBuyPrice")
                    or cur.get("avg_buy_price")
                )
                pct, pct_scale = _read_weight(cur)

                avg_f = None
                pct_f = None
                try:
                    if avg is not None:
                        avg_f = float(avg)
                except Exception as _e:
                    logger.debug("stockcircle avg cast failed for %s: %s", tkr, _e)
                try:
                    if pct is not None:
                        pct_f = float(pct) * pct_scale
                except Exception as _e:
                    logger.debug("stockcircle pct cast failed for %s: %s", tkr, _e)

                if avg_f is not None or pct_f is not None:
                    candidates.append((tkr.strip().upper(), avg_f, pct_f))

            for v in cur.values():
                walk(v)
        elif isinstance(cur, list):
            for v in cur:
                walk(v)

    walk(node)
    return candidates


def _build_stockcircle_maps(
    candidates: list[tuple[str, float | None, float | None]],
    max_items: int,
    rank_offset: int = 0,
) -> dict | None:
    if not candidates:
        return None

    best: dict[str, tuple[float | None, float | None]] = {}
    for tkr, avg_f, pct_f in candidates:
        if tkr in best:
            prev_avg, prev_pct = best[tkr]
            avg_f = avg_f if avg_f is not None else prev_avg
            pct_f = pct_f if pct_f is not None else prev_pct
        best[tkr] = (avg_f, pct_f)

    avg_map: dict[str, float] = {}
    pct_items: list[tuple[str, float]] = []
    for tkr, (avg_f, pct_f) in best.items():
        if avg_f is not None and 0 < avg_f < 1_000_000:
            avg_map[tkr] = avg_f
        if pct_f is not None and 0 < pct_f <= 100:
            pct_items.append((tkr, pct_f))

    if not avg_map and not pct_items:
        return None

    ordered = sorted(pct_items, key=lambda x: x[1], reverse=True)[:max_items]
    rank_map: dict[str, tuple] = {}
    for i, (tkr, pct_val) in enumerate(ordered, 1):
        rank_map[tkr] = (rank_offset + i, pct_val)

    return {"avg": avg_map, "rank": rank_map, "n": len(best)}


def _try_parse_stockcircle_next_data(html: str, max_items: int) -> dict | None:
    m = re.search(
        r'<script[^>]+id="__NEXT_DATA__"[^>]*>(.*?)</script>',
        html,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not m:
        return None

    try:
        data = json.loads(m.group(1))
    except Exception as e:
        logger.warning("stockcircle JSON parse failed: %s", e)
        return None

    return _build_stockcircle_maps(_extract_stockcircle_candidates(data), max_items=max_items)


def _empty_page() -> dict:
    return {"avg": {}, "rank": {}, "n": 0, "next_page": None}


async def _fetch_stockcircle_page_json(
    session: "_CurlSession", page: int, rank_offset: int
) -> dict:
    """Fetch one paginated stockcircle holdings chunk (16 tickers per page)."""
    url = _SC_PAGE_JSON_URL.format(page=page)
    try:
        r = await session.get(url, timeout=30)
        if r.status_code != 200:
            logger.info("stockcircle page%d json unavailable: status=%d", page, r.status_code)
            return _empty_page()
        raw = r.text
    except Exception as e:
        logger.info("stockcircle page%d json fetch failed: %s %s", page, type(e).__name__, e)
        return _empty_page()

    try:
        data = json.loads(raw)
    except Exception as e:
        logger.info(
            "stockcircle page%d json parse failed: %s %s body=%s",
            page,
            type(e).__name__,
            e,
            raw[:300],
        )
        return _empty_page()

    next_page = data.get("nextPage") if isinstance(data, dict) else None
    parsed = _build_stockcircle_maps(
        _extract_stockcircle_candidates(data),
        max_items=_SC_DEFAULT_MAX_ITEMS,
        rank_offset=rank_offset,
    )
    if not parsed and isinstance(data, dict):
        html = data.get("html")
        if isinstance(html, str) and html.strip():
            html_parsed = _parse_stockcircle_html(html, max_items=_SC_DEFAULT_MAX_ITEMS)
            p_avg = html_parsed.get("avg", {}) or {}
            p_rank = html_parsed.get("rank", {}) or {}
            parsed = {
                "avg": p_avg,
                "rank": {ticker: (rank_offset + idx, pct) for ticker, (idx, pct) in p_rank.items()},
                "n": html_parsed.get("n", 0) or 0,
            }
    parsed = parsed or _empty_page()
    parsed["next_page"] = next_page
    if not parsed.get("avg") and not parsed.get("rank"):
        top_keys = list(data.keys())[:20] if isinstance(data, dict) else []
        logger.info(
            "stockcircle page%d json empty parse: type=%s keys=%s body=%s",
            page,
            type(data).__name__,
            top_keys,
            raw[:500],
        )
    logger.info(
        "stockcircle page%d json: avg %d, rank %d (offset=%d, nextPage=%s)",
        page,
        len(parsed.get("avg", {}) or {}),
        len(parsed.get("rank", {}) or {}),
        rank_offset,
        next_page,
    )
    return parsed


async def _fetch_stockcircle_extra_pages(
    session: "_CurlSession", first_page_count: int, max_items: int
) -> dict:
    """Walk pages 2..N until `max_items` tickers are covered or the site runs out."""
    avg: dict[str, float] = {}
    rank: dict[str, tuple] = {}
    total = first_page_count
    page = 2
    while total < max_items and page <= _SC_MAX_PAGES:
        parsed = await _fetch_stockcircle_page_json(session, page, rank_offset=total)
        page_avg = parsed.get("avg", {}) or {}
        page_rank = parsed.get("rank", {}) or {}
        if not page_avg and not page_rank:
            break
        avg.update(page_avg)
        rank.update(page_rank)
        # Advance by the actual parsed count so a short page does not leave rank gaps.
        total += max(len(page_avg), len(page_rank))
        if not parsed.get("next_page"):
            break
        page += 1
    return {"avg": avg, "rank": rank, "n": len(avg)}


_AMOUNT_SUFFIX = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}


def _parse_abbrev_amount(raw: str) -> float:
    """cathiesark money string ("1.2B") as a float; 0.0 if unparseable."""
    cleaned = (raw or "").replace(",", "").replace("$", "").strip()
    if not cleaned:
        return 0.0
    multiplier = _AMOUNT_SUFFIX.get(cleaned[-1].upper())
    if multiplier:
        cleaned = cleaned[:-1]
    try:
        return float(cleaned) * (multiplier or 1.0)
    except ValueError:
        return 0.0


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
        r"(?P<weight>\d+(?:\.\d+)?)%",
        flags=re.DOTALL,
    )

    combined: dict[str, dict] = {}
    for m in pattern.finditer(text):
        ticker = m.group("ticker").upper()
        rank = int(m.group("rank"))
        if ticker in combined:
            continue
        combined[ticker] = {
            "rank": rank,
            "market_value": _parse_abbrev_amount(m.group("market_value")),
            "weight": float(m.group("weight")),
            "weight_display": f"{float(m.group('weight')):.2f}%",
        }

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
    """Parse the Next.js RSC stream into arkfunds-shaped trade rows; None when unparseable."""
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
    """Recent combined ARK trades from cathiesark.com in arkfunds.io row shape; None on failure."""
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


async def _scrape_stockcircle() -> dict:
    """stockcircle.com portfolio: {"avg": {ticker: avg_cost}, "rank": {ticker: (rank, pct)}}."""
    cached = _sc_cache.get()
    if cached is not None:
        return cached

    from utils.failure_alert import record_failure, record_success

    avg: dict[str, float] = {}
    rank: dict[str, tuple] = {}

    try:
        # stockcircle sits behind a Cloudflare TLS check; curl_cffi impersonates a real browser
        async with _CurlSession(impersonate=_SC_IMPERSONATE) as session:
            r = await session.get(_SC_URL, timeout=30)
            if r.status_code != 200:
                logger.warning("stockcircle fetch failed: status=%d", r.status_code)
                record_failure("stockcircle.com", after_s=60 * 60, detail=f"status={r.status_code}")
                return {"avg": {}, "rank": {}}
            html = r.text

            nd = _try_parse_stockcircle_next_data(html, max_items=_SC_DEFAULT_MAX_ITEMS)
            nd_avg = (nd or {}).get("avg", {}) or {}
            nd_rank = (nd or {}).get("rank", {}) or {}
            nd_n = (nd or {}).get("n", 0) or 0
            if nd and (nd_avg or nd_rank):
                logger.info(
                    "stockcircle next-data: avg %d, rank %d (n=%s)",
                    len(nd_avg),
                    len(nd_rank),
                    nd_n,
                )
                if len(nd_rank) >= _SC_DEFAULT_MAX_ITEMS:
                    _sc_cache.set(nd)
                    return nd

            _inline = _parse_stockcircle_html(html, max_items=_SC_DEFAULT_MAX_ITEMS)
            avg = _inline.get("avg", {}) or {}
            rank = _inline.get("rank", {}) or {}

            page2 = await _fetch_stockcircle_extra_pages(
                session,
                first_page_count=max(len(avg), len(rank), len(nd_avg), len(nd_rank)),
                max_items=_SC_AVG_TARGET,
            )

    except Exception as e:
        logger.warning("stockcircle scrape error: %s %s", type(e).__name__, e)
        record_failure("stockcircle.com", after_s=60 * 60, detail=type(e).__name__)
        return {"avg": {}, "rank": {}}

    page2_avg = page2.get("avg", {}) or {}
    page2_rank = page2.get("rank", {}) or {}
    page2_n = page2.get("n", 0) or 0

    merged_rank = rank
    if len(nd_rank) > len(merged_rank):
        merged_rank = nd_rank
    if len(rank) + len(page2_rank) > len(merged_rank):
        merged_rank = {**rank, **page2_rank}

    merged_avg = {**avg, **nd_avg, **page2_avg}
    merged_n = max(
        len(rank) + len(page2_rank),
        len(nd_rank),
        len(avg) + len(page2_avg),
        len(nd_avg),
        nd_n,
        page2_n,
    )
    result = {"avg": merged_avg, "rank": merged_rank, "n": merged_n}
    logger.info(
        "stockcircle merged: avg %d, rank %d (raw %d/%d, next %d/%d, page2 %d/%d)",
        len(merged_avg),
        len(merged_rank),
        len(avg),
        len(rank),
        len(nd_avg),
        len(nd_rank),
        len(page2_avg),
        len(page2_rank),
    )
    if merged_avg and merged_rank:
        _sc_cache.set(result)
        logger.info(
            "stockcircle cache: avg %d tickers, rank %d tickers",
            len(merged_avg),
            len(merged_rank),
        )
        record_success("stockcircle.com")
    else:
        record_failure(
            "stockcircle.com", after_s=60 * 60, detail="scrape produced no avg/rank data"
        )
    return result


def _parse_stockcircle_html(html: str, max_items: int) -> dict:
    """Extract up to `max_items` holdings from stockcircle HTML."""
    idx = html.find("Biggest Holdings")
    if idx != -1:
        html = html[idx:]

    avg: dict[str, float] = {}
    rank: dict[str, tuple] = {}

    ticker_matches = list(re.finditer(r'href="/stocks/([a-z]+)"', html))
    seen: set[str] = set()
    sc_rank = 1

    for i, m in enumerate(ticker_matches):
        if len(seen) >= max_items:
            break

        ticker = m.group(1).upper()
        if ticker in seen:
            continue
        seen.add(ticker)

        card_start = m.start()
        card_end = ticker_matches[i + 1].start() if i + 1 < len(ticker_matches) else len(html)
        card = html[card_start:card_end]

        avg_m = re.search(
            r"Average\s*Buy\s*Price[^$]*\$([0-9,]+\.?\d*)",
            card,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if avg_m:
            try:
                avg[ticker] = float(avg_m.group(1).replace(",", ""))
            except ValueError:
                pass

        pct_m = re.search(
            r"%\s*of\s*Portfolio[^%]{0,500}?([\d.]+)\s*%",
            card,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if pct_m:
            try:
                rank[ticker] = (sc_rank, float(pct_m.group(1)))
                sc_rank += 1
            except ValueError:
                pass

    return {"avg": avg, "rank": rank, "n": len(seen)}


async def _scrape_stockcircle_top(max_items: int = _SC_DEFAULT_MAX_ITEMS) -> dict:
    """Return stockcircle holdings up to `max_items`."""
    cached = _sc_cache.get()
    if cached is not None:
        cached_rank = cached.get("rank", {}) or {}
        if len(cached_rank) >= max_items:
            return cached

    base = await _scrape_stockcircle()
    avg = base.get("avg", {}) or {}
    rank = base.get("rank", {}) or {}
    trimmed_rank = {ticker: value for ticker, value in rank.items() if value[0] <= max_items}
    trimmed = {
        "avg": avg,
        "rank": trimmed_rank,
        "n": max(base.get("n", 0) or 0, len(trimmed_rank), len(avg)),
    }
    return trimmed
