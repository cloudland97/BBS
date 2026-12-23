import logging
import threading
import unicodedata
from datetime import datetime
from typing import TYPE_CHECKING

from config import BOK_MEETINGS, FED_MEETINGS, KOSPI_OPEN_HM, KRX_SESSION_END_HM, KST
from utils.contracts import CoinQuote, MarketQuote
from utils.i18n import t as _t
from utils.market_assets import (
    EXRATE_ARROW,
    EXRATE_CARD_ORDER,
    EXRATE_DOT,
    EXRATE_SPEC,
    MARKET_COMMODITY_ASSETS,
    MARKET_INDEX_ASSETS,
)

if TYPE_CHECKING:
    from utils.cards import Card

logger = logging.getLogger(__name__)


def _dw(s: str) -> int:
    """East Asian display width — CJK chars count as 2 columns."""
    return sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in s)


def _span_ticks(dts: list[datetime], key) -> list[tuple[float, datetime]]:
    """One tick at the centre of each run of equal key(dt); runs under half the longest are skipped."""
    runs: list[list[int]] = []
    for i, dt in enumerate(dts):
        if runs and key(dts[runs[-1][0]]) == key(dt):
            runs[-1].append(i)
        else:
            runs.append([i])
    longest = max(len(r) for r in runs)
    return [((r[0] + r[-1]) / 2, dts[r[0]]) for r in runs if len(r) * 2 >= longest]


def _chart_x_ticks(dts: list[datetime], range_str: str) -> list[tuple[float, str]]:
    """X ticks: days for 1 week, Mondays for 1 month, months otherwise (January shows the year)."""
    if not dts:
        return []
    if range_str == "5d":
        return [(x, f"{d.month}/{d.day}") for x, d in _span_ticks(dts, lambda d: d.date())]
    if range_str == "1mo":
        return [
            (i, f"{d.month}/{d.day}")
            for i, d in enumerate(dts)
            if i and d.isocalendar()[:2] != dts[i - 1].isocalendar()[:2]
        ]
    spans = _span_ticks(dts, lambda d: (d.year, d.month))
    if len(spans) > 7:
        # More than 7 month labels crowd a phone-width image; keep every other one, January included.
        jan = next((i for i, (_, d) in enumerate(spans) if d.month == 1), len(spans) - 1)
        spans = spans[jan % 2 :: 2]
    return [
        (
            x,
            _t("chart_year").format(y=d.year % 100)
            if d.month == 1
            else _t("chart_month").format(m=d.month),
        )
        for x, d in spans
    ]


_RENDER_LOCK = threading.Lock()  # pyplot global state is not thread-safe


def generate_market_chart(label: str, history: dict, range_str: str = "3mo"):
    """Return market price chart as BytesIO PNG. Returns None if no data."""
    from datetime import datetime as _datetime
    from utils.charts import _render_line_chart

    timestamps = history.get("timestamps", [])
    closes = history.get("closes", [])
    currency = history.get("currency", "")
    if not timestamps or not closes:
        return None

    # Yahoo timestamps are epoch UTC; label them in KST explicitly rather than
    # relying on the server's local zone happening to be KST.
    dts = [_datetime.fromtimestamp(t, tz=KST) for t in timestamps]

    def _fmt(v: float) -> str:
        return f"{v:,.2f}" if v < 10000 else f"{int(v):,}"

    _PERIOD_KEYS = {
        "5d": "mkt_period_1w",
        "1mo": "mkt_period_1m",
        "3mo": "mkt_period_3m",
        "6mo": "mkt_period_6m",
        "1y": "mkt_period_1y",
    }
    period_label = _t(_PERIOD_KEYS.get(range_str, "mkt_period_3m"))
    # Index levels are points, not money, so they take no currency suffix.
    is_index = any(a["label"] == label for a in MARKET_INDEX_ASSETS)
    suffix = f" ({currency})" if currency and not is_index else ""
    title = f"{label}{suffix}  [{period_label} {_t('mkt_price_trend')}]"
    xs = list(range(len(dts)))

    with _RENDER_LOCK:
        return _render_line_chart(
            title=title,
            xs=xs,
            ys=closes,
            ticks=_chart_x_ticks(dts, range_str),
            y_fmt_fn=_fmt,
            label_low=_t("chart_low"),
            label_high=_t("chart_high"),
            label_cur=_t("chart_cur"),
        )


def _arrow(pct: float) -> str:
    if pct > 0.05:
        return "▲"
    if pct < -0.05:
        return "▼"
    return "→"


def _dot(pct: float | None, lo: float = 0.2) -> str:
    """Korean broker colors: red up, blue down, white flat or unknown."""
    if pct is None:
        return "⚪"
    if pct >= lo:
        return "\U0001f534"
    if pct <= -lo:
        return "\U0001f535"
    return "⚪"


def _pct_cell(pct: float | None, price_str: str) -> str:
    """Change-% cell: N/A when pct is None (no previous close), "" when the row has no data."""
    if pct is None:
        return "" if price_str == "N/A" else "N/A"
    return f"{_arrow(pct)}{abs(pct):.2f}%"


def _is_pct(pct) -> bool:
    return isinstance(pct, (int, float)) and not isinstance(pct, bool)


def _fmt_inv_value(v: int) -> str:
    """Format investor net buy/sell value with sign prefix."""
    sign = "+" if v >= 0 else ""
    return f"{sign}{v:,}"


def _inv_cells(investors: dict | None, show_investors: bool) -> list[str]:
    """KOSPI retail/foreign/institution net cells (NAVER values are KRW 100m units)."""
    if not show_investors:
        return []
    inv = investors or {}
    kospi_inv = inv.get("kospi")
    if not kospi_inv:
        return []

    order = [
        ("retail", "inv_retail"),
        ("foreign", "inv_foreign"),
        ("inst", "inv_inst"),
    ]
    return [f"{_t(i18n_key)} {_fmt_inv_value(kospi_inv.get(key, 0))}" for key, i18n_key in order]


def _index_rows(yf: dict[str, MarketQuote | None]) -> list[tuple]:
    rows = []
    for asset in MARKET_INDEX_ASSETS:
        sym, name = asset["symbol"], asset["label"]
        d = yf.get(sym)
        if d is None:
            rows.append(_market_row(sym, name, "N/A", None))
        else:
            rows.append(
                _market_row(sym, name, format(d["price"], asset["price_fmt"]), d["change_pct"])
            )
    return rows


def _market_row(
    spark_key: str,
    label: str,
    price_str: str,
    pct: float | None | str,
    extra: str = "",
) -> tuple[str, str, str, float | None | str, str]:
    return (spark_key, label, price_str, pct, extra)


_MSTR_AVG_MIN_USD = 10_000
_MSTR_AVG_MAX_USD = 500_000


def mstr_trade_cell(filing: dict) -> str:
    """'MM/DD 🔴 +N' (buy) or 🔵 -N (sale) from an 8-K filing; '' when date or qty is unusable."""
    try:
        d = datetime.strptime(filing.get("date") or "", "%Y-%m-%d")
        qty = int(filing["acquired"])
    except (TypeError, ValueError, KeyError):
        return ""
    dot = "\U0001f535" if qty < 0 else "\U0001f534"
    return f"{d:%m/%d} {dot} {qty:+,}"


def mstr_avg_ok(avg) -> bool:
    """Outside this band the upstream fields are wrong (units or company), not a cost basis."""
    return isinstance(avg, (int, float)) and _MSTR_AVG_MIN_USD <= avg <= _MSTR_AVG_MAX_USD


def _build_mstr_line(treasury: dict | None) -> str | None:
    """Strategy BTC holdings, average cost and latest 8-K trade; the 8-K wins over lagging CoinGecko."""
    if not treasury:
        return None

    filing = treasury.get("mstr_filing") or {}
    if filing.get("total_held") and filing.get("total_avg_price"):
        holdings_m = filing["total_held"]
        avg = filing["total_avg_price"]
    else:
        filing = {}
        mstr_btc = (treasury.get("strategy") or {}).get("btc") or {}
        holdings_m = mstr_btc.get("total_holdings") or 0
        entry_m = mstr_btc.get("total_entry_value_usd") or 0
        if not holdings_m or not entry_m:
            return None
        avg = entry_m / holdings_m
    if not mstr_avg_ok(avg):
        logger.warning("MSTR avg cost %s USD out of range; line dropped", avg)
        return None

    line = _t("mkt_mstr_line").format(btc=f"{int(holdings_m):,}", avg=format(avg, ",.0f"))
    trade = mstr_trade_cell(filing) if filing.get("acquired") else ""
    return f"{line} · {trade}" if trade else line


_EX_BY_SYMBOL = {e["symbol"]: e for e in EXRATE_SPEC}
# (smbs symbol, card display label, number format), in EXRATE_CARD_ORDER.
_EX_LABELS = [
    (e["symbol"], e["card_label"], e["card_fmt"])
    for e in (_EX_BY_SYMBOL[sym] for sym in EXRATE_CARD_ORDER)
]

_EX_TO_REER = {e["symbol"]: e["reer_cc"] for e in EXRATE_SPEC}


def krw_per_don_from_usd_oz(usd_per_oz: float, usd_krw: float) -> float:
    """USD per troy ounce (31.1035 g) -> KRW per don (3.75 g); market card and feed share it."""
    return usd_per_oz * usd_krw / 31.1035 * 3.75


def _commodity_rows(
    yf: dict[str, MarketQuote | None],
    coin: dict[str, CoinQuote],
    smbs_usd: float | None,
) -> list[tuple[dict, tuple]]:
    """(asset, row) pairs for WTI, gold, silver, BTC in MARKET_COMMODITY_ASSETS order."""

    def yf_row(sym: str, name: str, fmt: str = ",.0f") -> tuple:
        d = yf.get(sym)
        if d is None:
            return _market_row(sym, name, "N/A", None)
        return _market_row(sym, name, "$" + format(d["price"], fmt), d["change_pct"])

    def krw_metal_row(usd_sym: str, name: str) -> tuple:
        """Gold/silver USD/oz -> KRW per don; change % stays the USD move (the caption says so)."""
        d_metal = yf.get(usd_sym)
        usd_rate = smbs_usd
        if d_metal is None or not usd_rate:
            return _market_row(usd_sym, name, "N/A", None)
        krw_per_don = krw_per_don_from_usd_oz(d_metal["price"], usd_rate)
        pct = d_metal["change_pct"]
        return _market_row(usd_sym, name, "₩" + format(krw_per_don, ",.0f"), pct)

    def _coin_row(sym: str, name: str) -> tuple:
        """Read coin price and change% from CoinGecko coin data dict."""
        d = coin.get(sym)
        if d is None or d.get("price") is None:
            return _market_row(sym, name, "N/A", None)
        return _market_row(sym, name, "$" + format(d["price"], ",.0f"), d["change_pct"])

    pairs = []
    for asset in MARKET_COMMODITY_ASSETS:
        source = asset["source"]
        if source == "yf":
            pairs.append((asset, yf_row(asset["symbol"], asset["label"], asset["price_fmt"])))
        elif source == "metal_krw":
            pairs.append((asset, krw_metal_row(asset["symbol"], asset["label"])))
        elif source == "coin":
            pairs.append((asset, _coin_row(asset["symbol"], asset["label"])))
    return pairs


def _ex_date_tag(ex_date: str) -> str:
    """ex_date is "YYYY.MM.DD" or similar; return " MM/DD" ("" when empty)."""
    if not ex_date:
        return ""
    date_parts = ex_date.replace("-", ".").split(".")
    return f" {date_parts[-2]}/{date_parts[-1]}" if len(date_parts) >= 2 else f" {ex_date}"


def _reer_name(reer: dict) -> str:
    """REER label with its month; every entry shares one "YYYY-MM" BIS period."""
    period_label = next((v[2] for v in reer.values()), "") or ""
    try:
        period_label = _t("mkt_reer_month").format(m=int(period_label.split("-")[1]))
    except (IndexError, ValueError):
        pass
    return _t("market_reer_header") + (f"({period_label})" if period_label else "")


def _card_quote(label: str, price_str: str, pct, unit: str = "") -> str:
    """Card value row: color dot, name, bold price, arrow change."""
    pct = pct if _is_pct(pct) else None
    if price_str == "N/A":
        return f"{_dot(None)} {label} N/A"
    line = f"{_dot(pct)} {label} **{price_str}**{unit}"
    cell = _pct_cell(pct, price_str)
    return f"{line} {cell}" if cell else line


def _next_meeting(meetings, today) -> str:
    """Next scheduled decision from config as a ' · next MM/DD' tag; '' when none is listed yet."""
    nxt = min((m for m in meetings if m >= today), default=None)
    return f" · {_t('card_rate_next').format(d=f'{nxt:%m/%d}')}" if nxt else ""


def _card_rate_row(name: str, pair: tuple | None, next_tag: str = "") -> str:
    if pair is None:
        return f"{name} N/A{next_tag}"
    if len(pair) == 2:
        # fetch_market_data's dateless fallback: a remembered rate, so no move arrow.
        return f"{name} **{pair[0]:.2f}%** {_t('card_rate_stale_tag')}{next_tag}"
    diff = pair[0] - pair[1]
    move = "─" if abs(diff) < 0.001 else ("▲" if diff > 0 else "▼") + f"{abs(diff):.2f}%p"
    line = f"{name} **{pair[0]:.2f}%** {move}"
    if len(pair) > 2 and pair[2]:
        # Decision date is "YY.MM.DD" (market_fetch); show MM/DD.
        d = pair[2].split(".")
        line += " · " + (f"{d[1]}/{d[2]}" if len(d) == 3 else pair[2])
    return line + next_tag


def _card_flow_line(investors: dict | None, now: datetime) -> str | None:
    """KOSPI investor flows tagged live (KRX session, today's NAVER bizdate) or with the close date."""
    cells = _inv_cells(investors, True)
    if not cells:
        return None
    # fetch_investor_trends stores the NAVER bizdate as "YY.MM.DD".
    d = (((investors or {}).get("kospi") or {}).get("date") or "").split(".")
    dated = len(d) == 3 and all(p.isdigit() for p in d)
    is_today = not dated or d == now.strftime("%y.%m.%d").split(".")
    hm = now.strftime("%H:%M")
    if now.weekday() < 5 and KOSPI_OPEN_HM <= hm < KRX_SESSION_END_HM and is_today:
        kospi = (investors or {}).get("kospi") or {}
        # Right at the open NAVER reports all-zero flows; that is no trade yet, not a flat day.
        if not any(kospi.get(k) for k in ("retail", "foreign", "inst")):
            return None
        tag = _t("card_mkt_flows_live")
    elif dated and is_today and hm < "18:00":
        # Same-day flows keep moving until after-hours trading ends (18:00); seen 2026-12-15/16.
        tag = _t("card_mkt_flows_prelim").format(m=int(d[1]), d=int(d[2]))
    elif dated:
        tag = _t("card_mkt_flows_closed").format(m=int(d[1]), d=int(d[2]))
    else:
        return f"-# {_t('card_mkt_flows')} " + " · ".join(cells)
    return f"-# {_t('card_mkt_flows')} {tag} · " + " · ".join(cells)


def _card_streak_line(investors: dict | None) -> str | None:
    """KOSPI foreign/institution runs of 3+ same-direction days; None when neither qualifies."""
    streak = (((investors or {}).get("kospi") or {}).get("streak")) or {}
    cells = []
    for key, who in (("foreign", "inv_foreign"), ("inst", "inv_inst")):
        s = streak.get(key) or {}
        if s.get("days", 0) >= 3:
            fmt = _t("card_mkt_streak_buy" if s["sum"] > 0 else "card_mkt_streak_sell")
            cells.append(fmt.format(who=_t(who), n=s["days"], sum=_fmt_inv_value(s["sum"])))
    if not cells:
        return None
    return "-# " + _t("card_mkt_streak") + " " + " · ".join(cells)


def build_market_card(
    data: dict,
    label: str,
    show_exrate: bool = True,
    show_rates: bool = True,
    show_reer: bool = True,
    treasury: dict | None = None,
) -> "Card":
    """Market card: rates, exchange rates, indices, commodities (+ MSTR line from treasury)."""
    from utils.cards import ACCENT_MARKET, Card

    now = datetime.now(KST)
    fetched_at = data.get("fetched_at")
    shown_at = datetime.fromtimestamp(fetched_at, KST) if fetched_at else now
    yf: dict[str, MarketQuote | None] = data.get("yf", {})
    _exrate = data.get("exrate") or {}
    ex_rates = _exrate.get("rates", {})
    ex_diffs = _exrate.get("diffs", {})
    ex_ups = _exrate.get("updowns", {})
    rates = data.get("rates", {})
    reer = data.get("reer") or {}

    sections = []
    if show_rates:
        lines = [
            "### " + _t("card_mkt_rates"),
            _card_rate_row(
                _t("card_rate_fed"), rates.get("fed"), _next_meeting(FED_MEETINGS, now.date())
            ),
            _card_rate_row(
                _t("card_rate_bok"), rates.get("bok"), _next_meeting(BOK_MEETINGS, now.date())
            ),
        ]
        sections.append("\n".join(lines))

    if show_exrate:
        lines = ["### " + _t("card_mkt_exrate") + _ex_date_tag(_exrate.get("date", ""))]
        for sym, name, fmt in _EX_LABELS:
            val = ex_rates.get(sym)
            if val is None:
                lines.append(f"⚪ {name} N/A")
                continue
            if sym not in ex_diffs:
                lines.append(f"⚪ {name} **{format(val, fmt)}**")
                continue
            # smbs already signs diff to match updown, so the arrow would double it.
            diff = abs(ex_diffs[sym])
            up = ex_ups.get(sym, "3")
            dot, arrow = EXRATE_DOT.get(up, "⚪"), EXRATE_ARROW.get(up, "─")
            lines.append(f"{dot} {name} **{format(val, fmt)}** {arrow}{diff:.1f}")
        if show_reer and reer:
            cells = [
                f"{sym} {int(round(reer[_EX_TO_REER[sym]][0]))}"
                for sym, _, _ in _EX_LABELS
                if reer.get(_EX_TO_REER[sym])
            ]
            if reer.get("KR"):
                cells.append(f"KRW {int(round(reer['KR'][0]))}")
            if cells:
                lines.append(f"-# {_reer_name(reer)} " + " · ".join(cells))
        sections.append("\n".join(lines))

    index_rows = _index_rows(yf)

    def index_name(r: tuple) -> str:
        name = _t("card_mkt_" + r[1].lower())
        return name + _t("card_mkt_prior_tag") if (yf.get(r[0]) or {}).get("prior_close") else name

    lines = ["### " + _t("card_mkt_indices")]
    lines += [_card_quote(index_name(r), r[2], r[3]) for r in index_rows]
    flow_line = _card_flow_line(data.get("investors"), now)
    if flow_line:
        lines.append(flow_line)
    streak_line = _card_streak_line(data.get("investors"))
    if streak_line:
        lines.append(streak_line)
    sections.append("\n".join(lines))

    lines = ["### " + _t("card_mkt_commo")]
    for asset, r in _commodity_rows(yf, data.get("coin", {}), ex_rates.get("USD")):
        unit = _t("card_mkt_per_don") if asset["source"] == "metal_krw" else ""
        lines.append(_card_quote(_t("card_mkt_" + r[1].lower()), r[2], r[3], unit))
    mstr_line = _build_mstr_line(treasury)
    notes = [mstr_line] if mstr_line else []
    lines.append("-# " + " · ".join([*notes, _t("card_mkt_commo_note")]))
    sections.append("\n".join(lines))

    # Push preview: KOSPI first, only indices that have a price.
    summary_cells = []
    for r in sorted(index_rows, key=lambda r: r[0] != "^KS11"):
        if r[2] == "N/A":
            continue
        cell = _pct_cell(r[3] if _is_pct(r[3]) else None, r[2])
        summary_cells.append(f"{index_name(r)} {r[2]}" + (f" {cell}" if cell else ""))
    title = _t("card_mkt_title").format(m=now.month, d=now.day)
    return Card(
        accent=ACCENT_MARKET,
        title=title,
        subtitle=shown_at.strftime("%H:%M") + f" · {label}",
        sections=sections,
        summary=" · ".join([title, *summary_cells]),
    )
