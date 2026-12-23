"""SEC EDGAR fetch/parse and treasury subscriber CRUD."""

import copy
import logging
import os
import re
import time
from datetime import date, timedelta

import aiohttp

from utils.db_storage import make_subscriber_crud
from utils.cache import SingleFlight, TTLCache, TTLKeyCache
from utils.http_session import T_FAST, T_NORMAL, get_session as _get_session
from utils.rate_limit import AsyncRateLimiter

logger = logging.getLogger(__name__)

_EDGAR_SUBS = "https://data.sec.gov/submissions"
_ARCHIVE = "https://www.sec.gov/Archives/edgar/data"
# SEC requires a declared User-Agent carrying contact info. Deployments should
# set SEC_CONTACT_EMAIL in bss.env; the repo URL is used as the fallback contact
# so a fresh clone never sends someone else's address to SEC.
_SEC_CONTACT = os.getenv("SEC_CONTACT_EMAIL", "").strip()
_UA = (
    f"BBS-Bot/1.0 {_SEC_CONTACT}"
    if _SEC_CONTACT
    else "BBS-Bot/1.0 (+https://github.com/cloudland97/BBS)"
)


# SEC asks automated clients to stay at or under 10 requests/second; half of
# that is plenty for a 30-minute poll.
_SEC_LIMIT = AsyncRateLimiter(rate=5, per=1.0)

# Filing document bodies can run large, so they get more time than T_NORMAL.
_DOC_TIMEOUT = aiohttp.ClientTimeout(total=20)

# Filings older than this are not candidates for a "new purchase" alert. It must
# stay well under the 180-day notification_state prune, or a pruned key lets an
# old 8-K re-qualify as new and re-alert every subscriber.
_NOTIFY_MAX_FILING_AGE_DAYS = 120
# A filing that breaks the holdings chain this long is dropped unsent so later filings can alert.
_CHAIN_GIVE_UP_SECONDS = 24 * 3600


_EDGAR_LABELS = {"submissions": "submissions", "index": "index", "doc": "document"}


def _edgar_source(what: str) -> str:
    # Per-endpoint label so one endpoint's success cannot reset another's failure streak.
    return f"SEC EDGAR ({_EDGAR_LABELS.get(what, what)})"


# fetch_recent_filings diffs it: a skipped 8-K must not cache an older one as newest.
_sec_failure_count = 0
_last_check_ok = False


def _rec_edgar_failure(what: str, detail: str) -> None:
    from utils.failure_alert import record_failure

    global _sec_failure_count
    _sec_failure_count += 1
    # 60 min = three 30-minute polls.
    record_failure(_edgar_source(what), after_s=60 * 60, detail=detail[:120])


def _rec_edgar_success(what: str) -> None:
    from utils.failure_alert import record_success

    record_success(_edgar_source(what))


COMPANIES: dict[str, dict] = {
    "strategy": {
        "name": "Strategy",
        "symbol": "MSTR",
        "flag": "\U0001f1fa\U0001f1f8",
        "cik": "0001050446",
        "cik_num": "1050446",
        "coin": "BTC",
        "items_filter": {"7.01", "8.01"},
        "exhibit": None,
    },
}

_subs_caches: dict[str, TTLCache] = {key: TTLCache(ttl=300) for key in COMPANIES}
_submissions_flight = SingleFlight()
_filings_cache = TTLKeyCache(600)
_filings_flight = SingleFlight()


(
    add_treasury_subscriber,
    remove_treasury_subscriber,
    is_treasury_subscriber,
    get_treasury_subscribers,
) = make_subscriber_crud("treasury_subscribers")


async def _sec_get(
    session: aiohttp.ClientSession,
    url: str,
    *,
    timeout,
    what: str,
    text: bool = False,
    schema_ok=None,
):
    """Paced SEC GET -> JSON (or utf-8 text); None after recording a failure; schema_ok must pass."""
    try:
        await _SEC_LIMIT.acquire()
        async with session.get(url, headers={"User-Agent": _UA}, timeout=timeout) as r:
            if r.status != 200:
                logger.warning("EDGAR %s bad status %d: %s", what, r.status, url)
                _rec_edgar_failure(what, f"status={r.status}")
                return None
            if text:
                body = await r.text(encoding="utf-8", errors="replace")
            else:
                body = await r.json(content_type=None)
            if schema_ok is not None and not schema_ok(body):
                logger.warning("EDGAR %s response schema changed: %s", what, url)
                _rec_edgar_failure(what, f"{what} schema")
                return None
            _rec_edgar_success(what)
            return body
    except Exception as e:
        logger.warning("EDGAR %s fetch failed (%s): %s", what, url, e)
        _rec_edgar_failure(what, f"{type(e).__name__}: {e}")
        return None


async def _fetch_submissions(session: aiohttp.ClientSession, cik: str, cache: TTLCache) -> dict:
    cached = cache.get()
    if cached is not None:
        return cached

    async def _run() -> dict:
        data = await _sec_get(
            session,
            f"{_EDGAR_SUBS}/CIK{cik}.json",
            timeout=T_NORMAL,
            what="submissions",
            schema_ok=lambda d: isinstance(
                ((d.get("filings") or {}).get("recent") or {}).get("form")
                if isinstance(d, dict)
                else None,
                list,
            ),
        )
        if data is None:
            return {}
        cache.set(data)
        return data

    return await _submissions_flight.run(cik, _run)


async def _fetch_filing_index(
    session: aiohttp.ClientSession, cik_num: str, acc_nodash: str
) -> list[dict] | None:
    """Fetch filing index JSON to enumerate all document filenames; None when the fetch failed."""
    # "{acc}-index.json" returns 404 for every filing checked 2026-11-02; "index.json" works.
    url = f"{_ARCHIVE}/{cik_num}/{acc_nodash}/index.json"
    data = await _sec_get(session, url, timeout=T_FAST, what="index")
    if data is None:
        return None
    directory = data.get("directory") if isinstance(data, dict) else None
    items = directory.get("item") if isinstance(directory, dict) else None
    return items if isinstance(items, list) else []


async def _fetch_text(
    session: aiohttp.ClientSession, cik_num: str, acc_nodash: str, filename: str
) -> str:
    url = f"{_ARCHIVE}/{cik_num}/{acc_nodash}/{filename}"
    raw = await _sec_get(session, url, timeout=_DOC_TIMEOUT, what="doc", text=True)
    if raw is None:
        return ""
    text = re.sub(r"<[^>]+>", " ", raw)
    text = re.sub(r"&nbsp;", " ", text)
    text = re.sub(r"&amp;", "&", text)
    text = re.sub(r"&#\d+;", "", text)
    return re.sub(r"\s+", " ", text)


def _strategy_doc_has_btc_update(text: str) -> bool:
    """Return True when the filing body appears to contain a BTC holdings update section."""
    if not text:
        return False
    return bool(
        re.search(
            r"BTC\s+Updates?|bitcoin\s+holdings",
            text,
            re.IGNORECASE,
        )
    )


def _filing_is_recent(date_str: str, cutoff: date) -> bool:
    """True when an EDGAR filingDate (YYYY-MM-DD) is on or after cutoff; an unparseable date fails open (treated as recent)."""
    try:
        return date.fromisoformat(str(date_str)[:10]) >= cutoff
    except ValueError:
        return True


def _strategy_find_ex99_file(index_items: list[dict]) -> str | None:
    """Pick the first EX-99.1-style HTML exhibit for Strategy filings."""
    for item in index_items:
        name = (item.get("name") or "").lower()
        if "ex99" in name and name.endswith((".htm", ".html")):
            return item.get("name")
    return None


_AVG_PRICE_HDR = re.compile(
    r"Average\s+(?:Purchase\s*/\s*\(Sale\)|Purchase|Sale)\s+Price", re.IGNORECASE
)
_VALUE_RUN = re.compile(r"(?:\s*\$?\s*(?:-|\(?[\d,]+(?:\.\d+)?\)?)(?![\w,]))+")


def _table_num(tok: str) -> float | None:
    if tok == "-":
        return None
    neg = tok.startswith("(")
    val = float(tok.strip("()").replace(",", ""))
    return -val if neg else val


def _avg_ok(qty: float | None, agg: float | None, avg: float | None) -> bool:
    """avg is a plausible BTC price within max(2%, agg's 0.05-unit rounding / qty) of agg / qty."""
    if avg is None:
        return True
    avg = abs(avg)
    if not 1_000 <= avg <= 1_000_000:
        return False
    if agg is None or not qty:
        return True
    qty = abs(qty)
    return any(
        abs(abs(agg) * scale / qty - avg) <= max(0.02 * avg, 0.05 * scale / qty)
        for scale in (1e6, 1e9)
    )


def _parse_strategy_table(section: str) -> dict | None:
    """Parse the weekly BTC table: per period, flow (qty, total, avg) then holdings (qty, total, avg)."""
    # Header wording varies by week (8-Ks 2026-03..10, checked 2026-11-02): "BTC Acquired", "BTC
    # Purchased", "BTC Sold", "BTC Purchased / (Sold)"; flow and holdings in one row or split by "As of".
    clean = re.sub(r"\(\d\)|\*", " ", section)
    periods = []
    for chunk in re.split(r"During\s+Period", clean, flags=re.IGNORECASE)[1:]:
        if not re.search(r"\bBTC\b", chunk):
            continue  # share-repurchase and other non-bitcoin tables reuse "During Period"
        vals: list[str] = []
        for hdr in _AVG_PRICE_HDR.finditer(chunk):
            run = _VALUE_RUN.match(chunk, hdr.end())
            if run:
                vals += re.findall(r"-|\(?[\d,]+(?:\.\d+)?\)?", run.group(0))
        if len(vals) < 6:
            continue
        flow, hold = [_table_num(v) for v in vals[:3]], [_table_num(v) for v in vals[3:6]]
        if hold[0] is None or hold[2] is None:
            continue
        sold_only = re.search(r"BTC\s+Sold", chunk, re.IGNORECASE) and not re.search(
            r"BTC\s+(?:Purchased|Acquired)", chunk, re.IGNORECASE
        )
        qty = flow[0]
        if qty is not None and sold_only:
            qty = -abs(qty)
        if (
            hold[0] < 100_000
            or abs(qty or 0) >= hold[0]
            or not _avg_ok(hold[0], hold[1], hold[2])
            or not _avg_ok(qty, flow[1], flow[2])
        ):
            # A shifted column window yields numbers like total_held=22; drop rather than DM them.
            logger.warning(
                "strategy BTC table rejected as implausible: flow=%s hold=%s", flow, hold
            )
            continue
        result: dict = {"total_held": int(hold[0]), "total_avg_price": hold[2]}
        if qty:
            result["acquired"] = int(qty)
            if flow[2] is not None:
                result["avg_price"] = abs(flow[2])
            if qty < 0:
                result["is_sale"] = True
        periods.append(result)
    if not periods:
        return None
    with_flow = [r for r in periods if r.get("acquired")]
    return (with_flow or periods)[-1]


def _parse_strategy_btc(text: str) -> dict | None:
    """Extract BTC purchase info from Strategy 8-K filing text (best-effort)."""
    result: dict = {}
    btc_section_match = re.search(
        r"BTC\s+Updates?(.*?)(?:Q\d+\s+\d{4}\s+Financial\s+Update|Item\s+7\.01|Repurchase\s+Program|SIGNATURE|\*\s+\*\s+\*)",
        text,
        re.IGNORECASE,
    )
    btc_section = btc_section_match.group(1) if btc_section_match else text
    btc_section = re.sub(r"\s+", " ", btc_section).strip()

    table = _parse_strategy_table(btc_section)
    if table:
        return table

    acq_patterns = [
        r"(?:purchased|acquired)\s+([\d,]+)\s+(?:bitcoin|btc)[^$\d]*\$\s*([\d,]+(?:\.\d+)?)",
        r"acquired\s+an?\s+aggregate\s+of\s+approximately\s+([\d,]+)\s+(?:bitcoin|btc)[^$\d]*average\s+price\s+of\s+\$?\s*([\d,]+(?:\.\d+)?)",
        r"(?:purchased|acquired)\s+approximately\s+([\d,]+)\s+(?:bitcoin|btc)[^$\d]*average\s+price\s+of\s+\$?\s*([\d,]+(?:\.\d+)?)",
    ]
    for pattern in acq_patterns:
        acq = re.search(pattern, btc_section, re.IGNORECASE)
        if not acq:
            continue
        result["acquired"] = int(acq.group(1).replace(",", ""))
        try:
            result["avg_price"] = float(acq.group(2).replace(",", ""))
        except ValueError:
            pass
        break

    total_patterns = [
        r"(?:aggregate\s+bitcoin\s+holdings|total\s+bitcoin|bitcoin\s+holdings)\s+(?:of\s+)?([\d,]+)",
        r"(?:now\s+holds?|held)\s+(?:an?\s+aggregate\s+of\s+)?(?:approximately\s+)?([\d,]+)\s+(?:bitcoin|btc)",
        r"aggregate\s+holdings\s+(?:of\s+)?([\d,]+)\s+(?:bitcoin|btc)",
    ]
    for pattern in total_patterns:
        total = re.search(pattern, btc_section, re.IGNORECASE)
        if total:
            result["total_held"] = int(total.group(1).replace(",", ""))
            break

    total_held = result.get("total_held")
    if (
        not _avg_ok(None, None, result.get("avg_price"))
        or (total_held is not None and total_held < 100_000)
        or (total_held is not None and abs(result.get("acquired") or 0) >= total_held)
    ):
        logger.warning("strategy BTC prose rejected as implausible: %s", result)
        return None
    return result if result else None


async def _iter_company_filings(
    company_key: str,
    cfg: dict,
    session: aiohttp.ClientSession,
    *,
    limit: int | None = None,
    dedup: bool = False,
    max_age_days: int | None = None,
) -> list[dict]:
    """Fetch and parse relevant 8-K filings for one company."""
    # dedup marks a filing only after a successful parse, so a transient fetch error never suppresses
    # an alert; max_age_days stops a pruned dedup key from resurrecting an old 8-K.
    total_prefix = f"{company_key}_total_"
    alerted_prefix = f"{company_key}_alerted_"
    last_total: int | None = None
    totals: dict[str, int] = {}
    alerted: list[tuple[int, int]] = []
    if dedup:
        from utils.db_storage import (
            _load_category,
            latest_notification_key,
            mark_notification_sent,
        )

        sent_keys = _load_category("treasury")
        # "{company}_total_{acc_nodash}_{total_held}" for every filing whose total parsed;
        # "{company}_alerted_{acc_nodash}_{acquired}_{total_held}" for every sent one.
        for key in sent_keys:
            if key.startswith(total_prefix):
                acc_part, total_part = key[len(total_prefix) :].split("_")
                totals[acc_part] = int(total_part)
            elif key.startswith(alerted_prefix):
                _acc, acq_part, total_part = key[len(alerted_prefix) :].split("_")
                alerted.append((int(acq_part), int(total_part)))
    else:
        sent_keys = {}

    cutoff = date.today() - timedelta(days=max_age_days) if max_age_days else None

    company_results: list[dict] = []
    data = await _fetch_submissions(session, cfg["cik"], _subs_caches[company_key])
    if not data:
        return company_results

    recent = data.get("filings", {}).get("recent", {})
    forms = recent.get("form", [])
    accs = recent.get("accessionNumber", [])
    dates = recent.get("filingDate", [])
    items_col = recent.get("items", [])
    primary_docs = recent.get("primaryDocument", [])

    items_filter = cfg["items_filter"]

    rows = list(zip(forms, accs, dates, items_col, primary_docs))
    chain_broken = False
    if dedup:
        rows.reverse()  # oldest first, so the holdings chain check sees filings in order
        # Seed from a filing older than the listed window; listed ones update it in order below.
        last_key = latest_notification_key("treasury", total_prefix)
        listed = {acc.replace("-", "") for acc in accs}
        if last_key and last_key[len(total_prefix) :].split("_")[0] not in listed:
            last_total = int(last_key.rsplit("_", 1)[1])
    for form, acc, date_str, items_str, primary_doc in rows:
        # Chain baseline = newest parsed total of a filing older than this one.
        base_total = last_total
        last_total = totals.get(acc.replace("-", ""), last_total)
        if limit is not None and len(company_results) >= limit:
            break
        if form not in ("8-K", "8-K/A"):
            continue
        filing_items = {it.strip() for it in str(items_str or "").split(",")}
        if not filing_items & items_filter:
            continue
        if cutoff and not _filing_is_recent(date_str, cutoff):
            continue

        acc_nodash = acc.replace("-", "")
        dedup_key = f"{company_key}_{acc_nodash}"
        unparsed_key = f"{dedup_key}_unparsed"
        if dedup and (dedup_key in sent_keys or unparsed_key in sent_keys):
            continue  # already alerted, or already known to carry no BTC update

        purchase: dict = {
            "company_key": company_key,
            "name": cfg["name"],
            "symbol": cfg["symbol"],
            "flag": cfg["flag"],
            "coin": cfg["coin"],
            "date": date_str,
            "accession": acc,
            "cik_num": cfg["cik_num"],
            "primary_doc": primary_doc,
            "parsed": None,
        }

        try:
            exhibit_kw = cfg.get("exhibit")
            if exhibit_kw:
                index_items = await _fetch_filing_index(session, cfg["cik_num"], acc_nodash)
                exhibit_file = next(
                    (
                        item.get("name", "")
                        for item in index_items or []
                        if exhibit_kw in (item.get("name") or "").lower()
                        and (item.get("name") or "").endswith((".htm", ".html"))
                    ),
                    None,
                )
                text = (
                    await _fetch_text(session, cfg["cik_num"], acc_nodash, exhibit_file)
                    if exhibit_file
                    else ""
                )
            else:
                text = await _fetch_text(session, cfg["cik_num"], acc_nodash, primary_doc)
                if company_key == "strategy" and not _strategy_doc_has_btc_update(text):
                    index_items = await _fetch_filing_index(session, cfg["cik_num"], acc_nodash)
                    ex99_file = _strategy_find_ex99_file(index_items or [])
                    if index_items is None:
                        text = ""  # index fetch failed: leave unmarked so the next poll retries
                    elif ex99_file:
                        ex99_text = await _fetch_text(
                            session, cfg["cik_num"], acc_nodash, ex99_file
                        )
                        if _strategy_doc_has_btc_update(ex99_text):
                            text = ex99_text
                        else:
                            text = ""

            if text:
                purchase["parsed"] = _parse_strategy_btc(text)
            parsed = purchase.get("parsed") or {}
            if (
                dedup
                and _strategy_doc_has_btc_update(text)
                and not parsed.get("total_held")
                and not re.search(r"did\s+not\s+purchase\s+or\s+sell", text, re.IGNORECASE)
            ):
                # Upstream table wording changed once (2026-08) and alerts went silent for months.
                from utils.failure_alert import record_failure

                record_failure("Strategy 8-K parse", after_s=0, detail=f"{acc} {date_str}")
            if not parsed or not parsed.get("acquired") or not parsed.get("total_held"):
                # Empty text = transient fetch failure, leave unmarked to retry.
                # Text with no BTC update won't change, so mark it separately to stop re-downloading.
                if dedup and text:
                    mark_notification_sent("treasury", unparsed_key)
                    if parsed.get("total_held"):
                        last_total = parsed["total_held"]
                        mark_notification_sent(
                            "treasury", f"{total_prefix}{acc_nodash}_{last_total}"
                        )
                continue
        except Exception as fetch_err:
            logger.warning(
                "treasury fetch/parse failed (%s/%s): %s",
                company_key,
                acc,
                fetch_err,
            )
            from utils.failure_alert import record_failure

            record_failure(
                "Strategy 8-K fetch",
                after_s=60 * 60,
                detail=f"{acc} {type(fetch_err).__name__}",
            )
            continue  # do not mark/append on fetch failure — retry on next run

        from utils.failure_alert import record_success

        record_success("Strategy 8-K fetch")
        total_held = parsed["total_held"]
        acquired = parsed["acquired"]
        if dedup and form == "8-K/A":
            if any(acquired == a and abs(total_held - t) <= 2 for a, t in alerted):
                # Restates an alerted filing: no second DM, and its old total is not a new baseline.
                logger.info("strategy 8-K/A %s restates an alerted filing; not sent", acc)
                mark_notification_sent("treasury", dedup_key)
                continue
        if dedup:
            mark_notification_sent("treasury", f"{total_prefix}{acc_nodash}_{total_held}")
            last_total = total_held
        if dedup and base_total is not None:
            from utils.failure_alert import record_failure, record_success

            # An amendment may restate the already-alerted filing, leaving the total unchanged.
            expected = [base_total + acquired] + ([base_total] if form == "8-K/A" else [])
            if all(abs(total_held - e) > 2 for e in expected):
                mismatch_prefix = f"{dedup_key}_mismatch_"
                first_key = latest_notification_key("treasury", mismatch_prefix)
                if first_key is None:
                    mark_notification_sent("treasury", f"{mismatch_prefix}{int(time.time())}")
                elif time.time() - int(first_key.rsplit("_", 1)[1]) >= _CHAIN_GIVE_UP_SECONDS:
                    # Its total is already the baseline above; stop re-checking it so the chain recovers.
                    logger.warning("strategy BTC chain mismatch %s held 24h; not sent", acc)
                    mark_notification_sent("treasury", dedup_key)
                    continue
                chain_broken = True
                logger.warning(
                    "strategy BTC chain mismatch %s: prev %d + %d != %d",
                    acc,
                    base_total,
                    acquired,
                    total_held,
                )
                record_failure(
                    "Strategy 8-K chain",
                    after_s=0,
                    detail=f"{acc} prev {base_total} + {acquired} != {total_held}",
                )
                continue  # unsent: re-checked every poll until fixed or the 24h give-up
            if not chain_broken:
                record_success("Strategy 8-K chain")

        if dedup:
            # The caller claims both keys right before sending and clears both if the send is released.
            purchase["_claim_keys"] = [
                dedup_key,
                f"{alerted_prefix}{acc_nodash}_{acquired}_{total_held}",
            ]
            alerted.append((acquired, total_held))
        company_results.append(purchase)

    return company_results


_FILINGS_STORE_N = 12
# treasury_loop refetches every 6 h (or on a new 8-K); reads tolerate one missed refresh.
_FILINGS_STORE_REFRESH_S = 6 * 3600
_FILINGS_STORE_MAX_AGE_S = _FILINGS_STORE_REFRESH_S + 3600
# (monotonic stored-at, newest-first filings); only the loop's warm replaces it.
_filings_store: tuple[float, dict[str, list[dict]]] | None = None


def filings_store_due() -> bool:
    """True when the stored filings list is missing or due for its periodic refetch."""
    return (
        _filings_store is None or time.monotonic() - _filings_store[0] >= _FILINGS_STORE_REFRESH_S
    )


def _stored_filings(n: int) -> dict[str, list[dict]] | None:
    """The stored filings sliced to n when fresh enough and long enough for every company."""
    if _filings_store is None:
        return None
    stored_at, stored = _filings_store
    if time.monotonic() - stored_at > _FILINGS_STORE_MAX_AGE_S:
        return None
    if n > _FILINGS_STORE_N or any(len(v) < n for v in stored.values()):
        return None
    return {k: copy.deepcopy(v[:n]) for k, v in stored.items()}


async def _fetch_recent_uncached(n: int) -> tuple[dict[str, list[dict]], bool]:
    """Network fetch of the n newest filings per company; the bool says every company fetched cleanly."""
    session = _get_session()
    results: dict[str, list[dict]] = {}
    failures_before = _sec_failure_count
    had_error = False
    for company_key, cfg in COMPANIES.items():
        try:
            results[company_key] = await _iter_company_filings(
                company_key, cfg, session, limit=n, dedup=False
            )
        except Exception as e:
            had_error = True
            logger.error(
                "fetch_recent_filings failed (%s): %s %s", company_key, type(e).__name__, e
            )
            results[company_key] = []
    ok = not had_error and _sec_failure_count == failures_before and all(results.values())
    return results, ok


def invalidate_filings_store() -> None:
    """Drop the stored list so reads use the network path and the next loop tick refills it."""
    global _filings_store
    _filings_store = None


async def warm_filings_store() -> bool:
    """Refill the stored filings list from EDGAR; True when replaced. Keeps the old list on failure; never raises."""
    global _filings_store
    try:
        results, ok = await _fetch_recent_uncached(_FILINGS_STORE_N)
    except Exception as e:
        logger.warning("filings store warm failed: %s %s", type(e).__name__, e)
        return False
    if ok:
        _filings_store = (time.monotonic(), results)
    return ok


async def fetch_recent_filings(n: int = 10) -> dict[str, list[dict]]:
    """Fetch the N most recent relevant 8-K filings per company without marking as sent.
    Returns {company_key: [purchase_dict, ...]} sorted newest-first; served from the stored list when fresh."""
    stored = _stored_filings(n)
    if stored is not None:
        return stored
    key = str(n)
    cached = _filings_cache.get(key)
    if cached is not None:
        return copy.deepcopy(cached)

    async def _run() -> dict[str, list[dict]]:
        results, ok = await _fetch_recent_uncached(n)
        if ok:
            _filings_cache.set(key, results)
        return results

    return copy.deepcopy(await _filings_flight.run(key, _run))


async def get_last_filing_date(company_key: str) -> str | None:
    """Return the most recent relevant 8-K filing date for the given company.
    Uses cached submissions only — no extra HTTP requests after first call within TTL."""
    if company_key not in COMPANIES:
        return None
    cfg = COMPANIES[company_key]
    session = _get_session()
    data = await _fetch_submissions(session, cfg["cik"], _subs_caches[company_key])
    if not data:
        return None
    recent = data.get("filings", {}).get("recent", {})
    forms = recent.get("form", [])
    dates = recent.get("filingDate", [])
    items_col = recent.get("items", [])
    items_filter = cfg["items_filter"]
    for form, date_str, items_str in zip(forms, dates, items_col):
        if form != "8-K":
            continue
        if {it.strip() for it in str(items_str or "").split(",")} & items_filter:
            return date_str
    return None


async def check_new_purchases() -> list[dict]:
    """Poll EDGAR for new BTC purchase 8-Ks not yet sent; returns purchase_card() dicts with
    company_key, name, symbol, flag, coin, date, accession, cik_num, primary_doc, parsed (dict|None)."""
    global _last_check_ok
    session = _get_session()
    results: list[dict] = []
    failures_before = _sec_failure_count
    had_error = False

    for company_key, cfg in COMPANIES.items():
        try:
            company_results = await _iter_company_filings(
                company_key,
                cfg,
                session,
                limit=None,
                dedup=True,
                max_age_days=_NOTIFY_MAX_FILING_AGE_DAYS,
            )
            results.extend(company_results)
        except Exception as e:
            had_error = True
            logger.error("treasury check failed (%s): %s %s", company_key, type(e).__name__, e)

    _last_check_ok = not had_error and _sec_failure_count == failures_before
    return results


def last_check_ok() -> bool:
    """False when the last check_new_purchases missed an EDGAR response, so a filing may be unseen."""
    return _last_check_ok
