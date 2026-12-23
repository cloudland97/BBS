import asyncio
import logging
from datetime import date, datetime, time, timedelta
from pathlib import Path

import aiohttp

from config import KIS_APP_KEY, KIS_APP_SECRET, KST, USER_AGENT
from utils.contracts import MarketQuote
from utils.http_session import get_session
from utils.log_redact import register_secret
from utils.storage import load_json, save_json

logger = logging.getLogger(__name__)

_kis_token: str | None = None
_kis_token_expires: datetime | None = None
_kis_token_lock: asyncio.Lock | None = None
_KIS_TOKEN_PATH = str(Path(__file__).parent.parent / "data" / "kis_token.json")
# Treat the token as expired this many seconds early, so a request issued just
# under the wire does not arrive at KIS after the token has died.
_KIS_EXPIRY_MARGIN = 60


def _get_kis_lock() -> asyncio.Lock:
    global _kis_token_lock
    if _kis_token_lock is None:
        _kis_token_lock = asyncio.Lock()
    return _kis_token_lock


async def _fetch_kis_token() -> str | None:
    """Issue KIS OAuth2 access token (24-hour cache)."""
    global _kis_token, _kis_token_expires
    if not KIS_APP_KEY or not KIS_APP_SECRET:
        return None
    now = datetime.now(KST)
    if _kis_token and _kis_token_expires and now < _kis_token_expires:
        return _kis_token
    async with _get_kis_lock():
        if _kis_token and _kis_token_expires and now < _kis_token_expires:
            return _kis_token
        try:
            cached = load_json(_KIS_TOKEN_PATH, {})
            exp = datetime.fromisoformat(cached["expires"])
            if now < exp and cached.get("token"):
                _kis_token = cached["token"]
                _kis_token_expires = exp
                register_secret(_kis_token)
                return _kis_token
        except Exception as e:
            logger.debug("KIS token cache read failed (cache miss): %s", e)
        url = "https://openapi.koreainvestment.com:9443/oauth2/tokenP"
        body = {
            "grant_type": "client_credentials",
            "appkey": KIS_APP_KEY,
            "appsecret": KIS_APP_SECRET,
        }
        try:
            session = get_session()
            async with session.post(url, json=body) as r:
                r.raise_for_status()
                j = await r.json(content_type=None)
            _kis_token = j.get("access_token")
            # A bearer token in a log line is a live credential — mask it the
            # moment it exists, not at every call site that might stringify a request.
            register_secret(_kis_token)
            _expires_in = j.get("expires_in")
            _kis_token_expires = (
                now + timedelta(seconds=max(int(_expires_in) - _KIS_EXPIRY_MARGIN, 0))
                if _expires_in
                else now + timedelta(hours=23)
            )
            try:
                # Atomic write: a half-written token file read by the next start
                # would look like a cache miss at best and raise at worst.
                save_json(
                    _KIS_TOKEN_PATH,
                    {"token": _kis_token, "expires": _kis_token_expires.isoformat()},
                )
            except Exception as e:
                logger.debug("KIS token cache write failed: %s", e)
            return _kis_token
        except Exception as e:
            logger.warning("KIS token issuance failed: %s %s", type(e).__name__, e)
            return None


_KIS_BAD_TOKEN_CODES = {"EGW00121", "EGW00123"}


async def _invalidate_kis_token(rejected: str) -> None:
    """Drop *rejected* (memory and file) so the next call issues a new one; a newer token is kept."""
    global _kis_token, _kis_token_expires
    async with _get_kis_lock():
        if _kis_token != rejected:
            return
        _kis_token = None
        _kis_token_expires = None
        try:
            save_json(_KIS_TOKEN_PATH, {})
        except Exception as e:
            logger.warning("KIS token cache clear failed: %s", type(e).__name__)
    logger.warning("KIS token rejected; cleared for re-issue")


_NAVER_TREND_HEADERS = {
    "User-Agent": USER_AGENT,
    "Referer": "https://finance.naver.com/",
}


def _week_start(trade_date: str) -> str:
    """Return Monday YYYYMMDD for the given trade_date YYYYMMDD."""
    d = date(int(trade_date[:4]), int(trade_date[4:6]), int(trade_date[6:8]))
    monday = d - timedelta(days=d.weekday())
    return monday.strftime("%Y%m%d")


def _save_investor_daily(
    market: str, trade_date: str, retail: int, foreign_inv: int, institutional: int
) -> None:
    from utils.database import get_db

    try:
        with get_db() as conn:
            conn.execute(
                """INSERT INTO investor_daily (trade_date, market, retail, foreign_inv, institutional)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(trade_date, market) DO UPDATE SET
                   retail = excluded.retail,
                   foreign_inv = excluded.foreign_inv,
                   institutional = excluded.institutional""",
                (trade_date, market, retail, foreign_inv, institutional),
            )
    except Exception as e:
        logger.warning("_save_investor_daily failed: %s", e)


def _get_weekly_sum(market: str, trade_date: str) -> dict:
    """Sum Mon–trade_date investor data from DB. Returns {} on failure or missing data."""
    from utils.database import get_db

    week_start = _week_start(trade_date)
    try:
        with get_db() as conn:
            row = conn.execute(
                """SELECT SUM(retail) AS retail, SUM(foreign_inv) AS foreign_inv,
                          SUM(institutional) AS institutional
                   FROM investor_daily
                   WHERE market = ? AND trade_date >= ? AND trade_date <= ?""",
                (market, week_start, trade_date),
            ).fetchone()
        if row and row["retail"] is not None:
            return {
                "retail": row["retail"],
                "foreign": row["foreign_inv"],
                "inst": row["institutional"],
            }
    except Exception as e:
        logger.warning("_get_weekly_sum failed: %s", e)
    return {}


def _streaks_from_rows(rows: list, today: date, final_today: bool) -> dict:
    """Same-sign foreign/inst runs over (trade_date, foreign, inst) rows, newest first."""
    from utils.market_calendar import is_krx_trading_day

    today_s = today.strftime("%Y%m%d")
    rows = [r for r in rows if final_today or r[0] != today_s]
    out: dict = {}
    for idx, key in ((1, "foreign"), (2, "inst")):
        # prev starts at today, so a newest row with a trading day missing after it shows nothing.
        days, total, sign, prev = 0, 0, 0, today
        for r in rows:
            v = r[idx] or 0
            s = (v > 0) - (v < 0)
            if s == 0 or (sign and s != sign):
                break
            cur = datetime.strptime(r[0], "%Y%m%d").date()
            d = cur + timedelta(days=1)
            if any(is_krx_trading_day(d + timedelta(days=k)) for k in range((prev - d).days)):
                break
            sign, prev = s, cur
            days += 1
            total += v
        if days:
            out[key] = {"days": days, "sum": total}
    return out


def _get_flow_streaks(market: str, today: date, final_today: bool) -> dict:
    """Foreign/institution consecutive net-buy/sell runs from investor_daily; {} on failure."""
    from utils.database import get_db

    try:
        with get_db() as conn:
            rows = conn.execute(
                """SELECT trade_date, foreign_inv, institutional FROM investor_daily
                   WHERE market = ? ORDER BY trade_date DESC LIMIT 60""",
                (market,),
            ).fetchall()
        return _streaks_from_rows([tuple(r) for r in rows], today, final_today)
    except Exception as e:
        logger.warning("_get_flow_streaks failed: %s", e)
    return {}


async def fetch_investor_trends() -> dict:
    """NAVER Finance JSON API — KOSPI/KOSDAQ net buying by investor type (100M KRW).
    Returns: {"kospi": {"retail":int,"foreign":int,"inst":int}, "kosdaq": {...}}
    Returns empty dict on failure."""

    def _parse(val) -> int | None:
        # NAVER sends "-" for a value it has not published; that is missing, not 0.
        try:
            return int(str(val).replace(",", "").replace("+", ""))
        except ValueError:
            return None

    from utils.failure_alert import record_failure, record_success

    result: dict = {}
    try:
        session = get_session()
        for market_key, naver_code in [
            ("kospi", "KOSPI")
        ]:  # KOSDAQ: add ("kosdaq", "KOSDAQ") when needed
            base_url = f"https://m.stock.naver.com/api/index/{naver_code}/trend"
            try:
                async with session.get(base_url, headers=_NAVER_TREND_HEADERS) as r:
                    r.raise_for_status()
                    j = await r.json(content_type=None)
                # A renamed key would otherwise parse as 0 and render as a real flat day.
                values = {
                    k: _parse(j.get(k))
                    for k in ("personalValue", "foreignValue", "institutionalValue")
                }
                missing = [k for k, v in values.items() if v is None]
                if j.get("bizdate") in (None, ""):
                    missing.append("bizdate")
                if missing:
                    record_failure(
                        "NAVER investor flows",
                        after_s=20 * 60,
                        detail=f"missing {','.join(missing)}",
                    )
                    continue
                record_success("NAVER investor flows")
                bizdate = j.get("bizdate", "")
                date_fmt = (
                    f"{bizdate[2:4]}.{bizdate[4:6]}.{bizdate[6:8]}" if len(bizdate) == 8 else ""
                )
                retail = values["personalValue"]
                foreign_inv = values["foreignValue"]
                institutional = values["institutionalValue"]
                if bizdate:
                    _save_investor_daily(market_key, bizdate, retail, foreign_inv, institutional)
                now_kst = datetime.now(KST)
                result[market_key] = {
                    "retail": retail,
                    "foreign": foreign_inv,
                    "inst": institutional,
                    "date": date_fmt,
                    "weekly": _get_weekly_sum(market_key, bizdate) if bizdate else {},
                    "streak": _get_flow_streaks(market_key, now_kst.date(), now_kst.hour >= 18),
                }
            except Exception as e:
                logger.warning(
                    "NAVER %s investor fetch failed: %s %s",
                    naver_code,
                    type(e).__name__,
                    e,
                )
                record_failure("NAVER investor flows", after_s=20 * 60, detail=type(e).__name__)
    except Exception as e:
        logger.warning("Investor trend fetch failed: %s %s", type(e).__name__, e)
        record_failure("NAVER investor flows", after_s=20 * 60, detail=type(e).__name__)
    return result


# Polled only from just before the 09:00 open to 17:00: the close is 15:30, or 16:30 on the
# one-hour-late CSAT day. Outside it, one successful fetch is kept until the next open.
_KRX_POLL_START = time(8, 50)
_KRX_POLL_END = time(17, 0)
# {"quotes", "until": next poll start, "session": date of the closed session, None = an earlier day}
_kis_held: dict | None = None


def _next_poll_start(now: datetime) -> datetime:
    """The next weekday's poll start after *now*; holidays poll too, in case the calendar is wrong."""
    day = now.date()
    if now.time() >= _KRX_POLL_START:
        day += timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return datetime.combine(day, _KRX_POLL_START, tzinfo=KST)


async def fetch_kis_indices() -> dict[str, MarketQuote]:
    """KOSPI/KOSDAQ quotes: live during the KRX session, the kept last close outside it.
    {'^KS11': {price, change_pct}, ...}; empty dict on failure -> YF fallback used."""
    from utils.market_calendar import is_krx_trading_day

    global _kis_held
    now = datetime.now(KST)
    weekday = now.weekday() < 5
    if weekday and _KRX_POLL_START <= now.time() < _KRX_POLL_END:
        _kis_held = None
        return await _fetch_live_indices()

    held = _kis_held
    if held is None or now >= held["until"]:
        quotes = await _fetch_live_indices()
        if len(quotes) < len(_KIS_TARGETS):
            return quotes  # not kept: the next call retries
        closed_today = weekday and now.time() >= _KRX_POLL_END
        held = _kis_held = {
            "quotes": quotes,
            "until": _next_poll_start(now),
            "session": now.date() if closed_today else None,
        }
    # Before today's open the kept move is the last session's; on a closed day the date shows it.
    pre_open = is_krx_trading_day(now.date()) and held["session"] != now.date()
    return {
        sym: {**q, "prior_close": True} if pre_open else {**q} for sym, q in held["quotes"].items()
    }


_KIS_TARGETS = (("0001", "^KS11"), ("1001", "^KQ11"))


async def _fetch_live_indices() -> dict[str, MarketQuote]:
    """KIS OpenAPI quotes for _KIS_TARGETS; a failed symbol is left out."""
    from utils.failure_alert import record_failure, record_success

    token = await _fetch_kis_token()
    if not token:
        if KIS_APP_KEY and KIS_APP_SECRET:
            record_failure("KIS index", after_s=20 * 60, detail="token issuance failed")
        return {}

    url = "https://openapi.koreainvestment.com:9443/uapi/domestic-stock/v1/quotations/inquire-index-price"
    headers = {
        "authorization": f"Bearer {token}",
        "appkey": KIS_APP_KEY,
        "appsecret": KIS_APP_SECRET,
        "tr_id": "FHPUP02100000",
        "content-type": "application/json; charset=utf-8",
    }
    result: dict[str, MarketQuote] = {}

    async def _fetch_one(session: aiohttp.ClientSession, iscd: str, yf_sym: str):
        params = {"FID_COND_MRKT_DIV_CODE": "U", "FID_INPUT_ISCD": iscd}
        try:
            async with session.get(url, headers=headers, params=params) as r:
                status = r.status
                try:
                    j = await r.json(content_type=None)
                except Exception:
                    j = {}
            if not isinstance(j, dict):
                j = {}
            rt_cd, msg_cd, msg1 = j.get("rt_cd"), j.get("msg_cd"), j.get("msg1")
            if status in (401, 403) or msg_cd in _KIS_BAD_TOKEN_CODES:
                await _invalidate_kis_token(token)
            if not 200 <= status < 300 or (rt_cd is not None and str(rt_cd) != "0"):
                logger.warning(
                    "KIS index rejected (%s): http=%s msg_cd=%s msg1=%s", iscd, status, msg_cd, msg1
                )
                return
            out = j.get("output", {})
            price = float(str(out.get("bstp_nmix_prpr", "0")).replace(",", "") or "0")
            # None, not 0.0: a missing or unreadable field would otherwise render
            # as a confirmed "0.00%" and overwrite the yfinance figure. Parsed on
            # its own so an unreadable move never costs the price too.
            try:
                pct = float(str(out.get("bstp_nmix_prdy_ctrt", "")).replace(",", ""))
            except (TypeError, ValueError):
                pct = None
            if price == 0:
                logger.warning(
                    "KIS index price 0 (%s): http=%s msg_cd=%s msg1=%s", iscd, status, msg_cd, msg1
                )
                return
            result[yf_sym] = {"price": price, "change_pct": pct}
        except Exception as e:
            logger.warning("KIS index fetch failed (%s): %s %s", iscd, type(e).__name__, e)

    try:
        session = get_session()
        await asyncio.gather(*[_fetch_one(session, iscd, sym) for iscd, sym in _KIS_TARGETS])
    except Exception as e:
        logger.warning("KIS index session failed: %s %s", type(e).__name__, e)
    if len(result) == len(_KIS_TARGETS):
        record_success("KIS index")
    else:
        missing = ",".join(sym for _, sym in _KIS_TARGETS if sym not in result)
        record_failure("KIS index", after_s=20 * 60, detail=f"no quote for {missing}")
    return result
