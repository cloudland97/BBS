from datetime import date as _date

from config import ARK_ETFS
from utils.ark_names import ark_name_ko
from utils.cards import ACCENT_ARK, Card, heading
from utils.formatters import abbrev_count
from utils.i18n import t as _t
from utils.market_format import _dw


def _trade_emoji(direction: str) -> str:
    return "🔴" if direction == "BUY" else "🔵"


def _fmt_k(n: int) -> str:
    return abbrev_count(n)


def _fmt_avg(avg: float) -> str:
    if not avg:
        return "?"
    return f"${int(avg)}" if avg >= 10 else f"${avg:.2f}"


def _fmt_px(price: float) -> str:
    return f"${int(price)}" if price >= 10 else f"${price:.2f}"


def _merged_day_trades(
    date: str, by_etf: dict, trade_prices: dict | None = None
) -> list[tuple[str, str, int, float | None]]:
    trade_prices = trade_prices or {}

    merged: dict[tuple[str, str], dict] = {}
    for etf in ARK_ETFS:
        for t in by_etf.get(etf, {}).get(date, []):
            ticker = t.get("ticker", "?")
            direction = t.get("direction")
            if direction not in ("BUY", "SELL"):
                continue
            key = (ticker, direction)
            if key not in merged:
                merged[key] = {"shares": 0, "etf_pct": 0.0, "price": None}
            merged[key]["shares"] += t.get("shares", 0) or 0
            merged[key]["etf_pct"] += t.get("etf_percent", 0.0) or 0.0
            if merged[key]["price"] is None:
                merged[key]["price"] = trade_prices.get((ticker, date))

    sorted_trades = sorted(
        merged.items(),
        key=lambda x: (
            0 if x[0][1] == "BUY" else 1,
            -((x[1]["price"] or 0) * x[1]["shares"]),
            -x[1]["shares"],
        ),
    )
    return [(tkr, d, info["shares"], info["price"]) for (tkr, d), info in sorted_trades]


def _trade_cells(direction: str, shares: int, price: float | None) -> tuple[str, str, str]:
    sign = "+" if direction == "BUY" else "-"
    return _trade_emoji(direction), _fmt_px(price) if price else "?", f"{sign}{_fmt_k(shares)}"


def _format_day_trades(
    date: str,
    by_etf: dict,
    trade_prices: dict | None = None,
) -> str | None:
    trades = _merged_day_trades(date, by_etf, trade_prices)
    if not trades:
        return None

    day_lines = [_t("ark_trade_hdr")]
    for ticker, direction, traded, price in trades:
        emoji, price_str, trade_str = _trade_cells(direction, traded, price)
        day_lines.append(f"{emoji} {ticker:<5}  {price_str:>5}  {trade_str:>7}")

    date_short = date[5:] if len(date) >= 10 else date
    return f"**{date_short} {_t('ark_trades')}**\n```\n" + "\n".join(day_lines) + "\n```"


def format_ark_extended_message(data: dict, page: int = 0) -> tuple[str, bool]:
    _PAGE_SIZE = 1

    dates = data.get("dates", [])
    by_etf = data.get("by_etf", {})
    trade_prices = data.get("trade_prices", {})

    page_dates = dates[page * _PAGE_SIZE : (page + 1) * _PAGE_SIZE]
    has_more = len(dates) > (page + 1) * _PAGE_SIZE

    if data.get("failed"):
        return _t("ark_source_down"), False
    if not page_dates:
        return _t("ark_no_older_trades"), False

    parts = [f"**{_t('ark_trade_history')}** ({page_dates[-1]} ~ {page_dates[0]})", ""]

    for date in page_dates:
        block = _format_day_trades(date, by_etf, trade_prices)
        if block:
            parts.append(block)

    return "\n".join(parts), has_more


def format_ark_ticker_message(
    trades: list[dict], ticker: str, page: int = 0, page_size: int = 10
) -> tuple[str, bool]:
    start = page * page_size
    page_trades = trades[start : start + page_size]
    has_more = len(trades) > start + page_size

    if not page_trades:
        return f"**{ticker}** {_t('ark_ticker_no_trades')}", False

    total = len(trades)
    end = min(start + page_size, total)
    header_line = f"**{ticker} {_t('ark_trade_history')}** ({start + 1}~{end} / {_t('ark_count_sfx').format(n=total)})"

    col_hdr = "   Date   ETF  Price   ±Qty"
    rows = [col_hdr]
    for t in page_trades:
        date = t.get("date", "?")[5:]
        etf = t.get("fund") or t.get("_etf") or "?"
        direction = t.get("direction")
        if direction not in ("BUY", "SELL"):
            continue
        emoji = _trade_emoji(direction)
        sign = "+" if direction == "BUY" else "-"
        shares = _fmt_k(t.get("shares", 0) or 0)
        shares_str = f"{sign}{shares}"
        price = t.get("_price")
        price_str = _fmt_px(price) if price else "?"
        rows.append(f"{emoji} {date}  {etf:<4} {price_str:>5}  {shares_str:>5}")

    body = "```\n" + "\n".join(rows) + "\n```"
    return f"{header_line}\n{body}", has_more


def _blank_ticker() -> dict:
    return {"market_value": 0.0, "total_shares": 0, "trades": []}


def _aggregate_tickers(holdings: dict, by_etf: dict, dates: list) -> dict[str, dict]:
    ticker_info: dict[str, dict] = {}
    for etf_holdings in holdings.values():
        for ticker, h in etf_holdings.items():
            row = ticker_info.setdefault(ticker, _blank_ticker())
            row["market_value"] += h.get("market_value", 0.0) or 0.0
            row["total_shares"] += h.get("shares", 0) or 0

    for etf, dates_dict in by_etf.items():
        for date in dates:
            for t in dates_dict.get(date, []):
                tkr = t.get("ticker")
                if not tkr:
                    continue
                ticker_info.setdefault(tkr, _blank_ticker())["trades"].append(
                    {**t, "_etf": etf, "_date": date}
                )
    return ticker_info


def _top_rows(combined: dict, ticker_info: dict, limit: int = 40) -> list[tuple[str, dict]]:
    ranked = sorted(combined.items(), key=lambda item: item[1]["rank"])[:limit]
    return [(ticker, ticker_info.get(ticker, _blank_ticker())) for ticker, _ in ranked]


_CARD_TOP_ROWS = 10


def ark_unavailable_card(body: str) -> Card:
    return Card(ACCENT_ARK, _t("ark_title").replace("**", ""), sections=[body])


def _day_trades_section(date: str, by_etf: dict, trade_prices: dict) -> str | None:
    trades = _merged_day_trades(date, by_etf, trade_prices)
    if not trades:
        return None
    lines = [heading(f"🔄 {date[5:]} {_t('ark_trades')}")]
    for ticker, direction, shares, price in trades:
        emoji, price_str, trade_str = _trade_cells(direction, shares, price)
        lines.append(f"{emoji} **{ark_name_ko(ticker)}** {price_str} · **{trade_str}**")
    return "\n".join(lines)


_WEEKLY_TOP_N = 5


def _weekly_net(by_etf: dict, dates: list, trade_prices: dict) -> dict[str, dict]:
    net: dict[str, dict] = {}
    for etf in ARK_ETFS:
        for date in dates:
            for t in by_etf.get(etf, {}).get(date, []):
                direction = t.get("direction")
                ticker = t.get("ticker")
                if direction not in ("BUY", "SELL") or not ticker:
                    continue
                shares = t.get("shares", 0) or 0
                signed = shares * (1 if direction == "BUY" else -1)
                row = net.setdefault(
                    ticker,
                    {
                        "shares": 0,
                        "usd": None,
                        "etfs": [],
                        "buy_shares": 0,
                        "buy_usd": 0.0,
                        "first_buy_date": None,
                    },
                )
                row["shares"] += signed
                price = trade_prices.get((ticker, date))
                if price:
                    row["usd"] = (row["usd"] or 0.0) + signed * price
                    if direction == "BUY" and shares > 0:
                        row["buy_shares"] += shares
                        row["buy_usd"] += shares * price
                        if row["first_buy_date"] is None or date < row["first_buy_date"]:
                            row["first_buy_date"] = date
                if etf not in row["etfs"]:
                    row["etfs"].append(etf)
    return net


def _since_buy(row: dict, latest: tuple[float, str] | None) -> str:
    if not latest or row["buy_usd"] <= 0 or not row["buy_shares"]:
        return ""
    close, close_date = latest
    if row["first_buy_date"] is None or not row["first_buy_date"] < close_date:
        return ""
    pct = close / (row["buy_usd"] / row["buy_shares"]) - 1
    return " · " + _t("ark_weekly_since").format(pct=f"{pct:+.1%}")


def _weekly_section(
    title: str, rows: list[tuple[str, dict]], emoji: str, latest: dict | None = None
) -> str | None:
    if not rows:
        return None
    lines = [heading(title)]
    for ticker, row in rows:
        usd = f" · ~{abbrev_count(abs(row['usd']), '$')}" if row["usd"] is not None else ""
        sign = "+" if row["shares"] > 0 else "-"
        etfs = " · " + "/".join(row["etfs"])
        since = _since_buy(row, latest.get(ticker)) if latest is not None else ""
        lines.append(
            f"{emoji} **{ark_name_ko(ticker)}** **{sign}{_fmt_k(abs(row['shares']))}**{usd}{etfs}{since}"
        )
    return "\n".join(lines)


def _weekly_rank(item: tuple[str, dict]) -> tuple[int, float]:
    row = item[1]
    if row["usd"] is None:
        return (1, -abs(row["shares"]))
    return (0, -abs(row["usd"]))


def weekly_top(net: dict[str, dict]) -> tuple[list[tuple[str, dict]], list[tuple[str, dict]]]:
    buys = sorted((i for i in net.items() if i[1]["shares"] > 0), key=_weekly_rank)
    sells = sorted((i for i in net.items() if i[1]["shares"] < 0), key=_weekly_rank)
    return buys[:_WEEKLY_TOP_N], sells[:_WEEKLY_TOP_N]


def weekly_top_buy_tickers(by_etf: dict, dates: list, trade_prices: dict) -> list[str]:
    return [t for t, _ in weekly_top(_weekly_net(by_etf, dates, trade_prices))[0]]


def weekly_card_tickers(by_etf: dict, dates: list, trade_prices: dict) -> list[str]:
    buys, sells = weekly_top(_weekly_net(by_etf, dates, trade_prices))
    return [t for t, _ in buys + sells]


def ark_weekly_card(
    by_etf: dict, dates: list, trade_prices: dict, latest: dict | None = None
) -> Card:
    buys, sells = weekly_top(_weekly_net(by_etf, dates, trade_prices))
    sections = [
        s
        for s in (
            _weekly_section(_t("ark_weekly_buy"), buys, "🔴", latest),
            _weekly_section(_t("ark_weekly_sell"), sells, "🔵"),
        )
        if s
    ]
    first, last = _date.fromisoformat(dates[0]), _date.fromisoformat(dates[-1])
    start, end = f"{first.month}/{first.day}", f"{last.month}/{last.day}"
    return Card(
        ACCENT_ARK,
        _t("ark_weekly_title"),
        subtitle=_t("ark_weekly_subtitle").format(start=start, end=end),
        sections=sections,
        summary=_t("ark_weekly_summary").format(start=start, end=end),
    )


def _table(rows: list[tuple[str, ...]]) -> str:
    left_aligned = (1, 4)
    widths = [max(map(_dw, column)) for column in zip(*rows)]
    lines = []
    for row in rows:
        cells = []
        for i, (cell, width) in enumerate(zip(row, widths)):
            pad = " " * (width - _dw(cell))
            cells.append(cell + pad if i in left_aligned else pad + cell)
        lines.append(" ".join(cells).rstrip())
    return "\n".join(lines)


def ark_card(data: dict, traded_only: bool = False) -> Card:
    dates = data.get("dates", [])
    by_etf = data.get("by_etf", {})
    holdings = data.get("holdings", {})
    avg_costs = data.get("avg_costs", {})
    combined = data.get("combined_holdings", {})
    trade_prices = data.get("trade_prices", {})

    if data.get("failed"):
        return ark_unavailable_card(_t("ark_source_down"))
    if not dates:
        return ark_unavailable_card(_t("ark_nodata"))

    ticker_info = _aggregate_tickers(holdings, by_etf, dates)

    all_sorted = _top_rows(combined, ticker_info)

    def _row_cells(ticker: str, info: dict) -> tuple[str, ...]:
        avg = avg_costs.get(ticker, 0.0)
        rank = combined.get(ticker, {}).get("rank")
        held = info.get("total_shares", 0) or 0

        avg_str = _fmt_avg(avg)
        held_str = _fmt_k(held) if held else "?"

        price_str = gain_str = "-"
        if info["trades"] and dates:
            price = trade_prices.get((ticker, dates[0]))
            if price:
                price_val = _fmt_px(price)
                recent = [t for t in info["trades"] if t.get("_date") == dates[0]]
                buy_sh = sum(t.get("shares", 0) or 0 for t in recent if t.get("direction") == "BUY")
                sell_sh = sum(
                    t.get("shares", 0) or 0 for t in recent if t.get("direction") == "SELL"
                )
                dir_emoji = "🔴" if buy_sh >= sell_sh else "🔵"
                price_str = f"{dir_emoji}{price_val}"
                if avg:
                    gain_str = f"{price / avg - 1:+.0%}"

        return "" if rank is None else str(rank), ticker, avg_str, held_str, price_str, gain_str

    header = ("#", "Tick", "Avg", "Held", "Trade", "Gain")
    rows = [_row_cells(ticker, info) for ticker, info in all_sorted]
    traded = [row for row in rows if row[4] != "-"] if traded_only else []
    if traded:
        body = traded
        top_label = f"📊 Top {len(all_sorted)} ({_t('ark_top_traded').format(k=len(traded))})"
    else:
        header = header[:-1]
        body = [row[:-1] for row in rows]
        shown = min(len(body), _CARD_TOP_ROWS)
        top_label = f"📊 Top {shown} ({_t('ark_top_holdings').format(n=len(combined))})"

    sections = [s for s in (_day_trades_section(d, by_etf, trade_prices) for d in dates) if s]
    top = f"{heading(top_label)}\n```\n{_table([header, *body[:_CARD_TOP_ROWS]])}\n```"
    if traded and len(body) > _CARD_TOP_ROWS:
        top += "\n-# " + _t("card_more_n").format(n=len(body) - _CARD_TOP_ROWS)
    sections.append(top)

    try:
        latest = _date.fromisoformat(dates[0])
        title = f"🌳 {latest.month}.{latest.day} ARK"
    except ValueError:
        title = "🌳 ARK"
    preview = []
    for tkr, direction, shares, price in _merged_day_trades(dates[0], by_etf, trade_prices)[:3]:
        emoji, _price, trade_str = _trade_cells(direction, shares, price)
        preview.append(f"{emoji} {ark_name_ko(tkr)} {trade_str}")
    return Card(
        ACCENT_ARK,
        title,
        subtitle="ARK Invest · " + " · ".join(d[5:] for d in dates),
        sections=sections,
        summary=" · ".join([title, *preview]),
    )
