from datetime import date as _date

from utils.cards import ACCENT_MSTR, Card, heading
from utils.i18n import t as _t
from utils.treasury_edgar_fetch import _ARCHIVE, COMPANIES


def _sec_filing_url(purchase: dict) -> str | None:
    cik_num = purchase.get("cik_num")
    accession = purchase.get("accession") or ""
    primary_doc = purchase.get("primary_doc")
    if not cik_num or not accession or not primary_doc:
        return None
    acc_nodash = accession.replace("-", "")
    return f"{_ARCHIVE}/{cik_num}/{acc_nodash}/{primary_doc}"


def _provenance_line(notes: list[tuple[str, str]]) -> str:
    parts = [f"{label} {note}" for label, note in notes if note]
    return " · ".join(parts)


def _asof_note(date_str: str) -> str:
    if not date_str:
        return ""
    return _t("tsy_card_asof_filing").format(date=date_str)


def _ledger_row(label: str, qty: str, price: str) -> str:
    return f"{label} **{qty}**" + (f" · {price}" if price else "")


def _card_title(name: str, date_str: str) -> str:
    try:
        d = _date.fromisoformat(date_str)
    except (TypeError, ValueError):
        return f"🏦 {name}"
    return f"🏦 {d.month}.{d.day} {name}"


def purchase_card(
    purchase: dict,
    supply_pct: float | None = None,
) -> Card:
    name = purchase["name"]
    symbol = purchase["symbol"]
    flag = purchase["flag"]
    coin = purchase["coin"]
    date_str = purchase.get("date", "")
    parsed = purchase.get("parsed") or {}

    acquired = parsed.get("acquired")
    new_avg = parsed.get("avg_price")
    total_held = parsed.get("total_held")
    total_avg = parsed.get("total_avg_price")

    has_new = bool(acquired)
    is_sale = has_new and acquired < 0
    if has_new:
        event_key = "tsy_card_event_sell" if is_sale else "tsy_card_event_buy"
        event_line = _t(event_key).format(coin=coin, date=date_str)
    else:
        event_line = _t("tsy_card_holdings_only").format(date=date_str)

    rows: list[str] = []
    new_label = _t("tsy_card_sell" if is_sale else "tsy_card_new")
    hold_label = _t("tsy_card_hold")
    supply_label = _t("tsy_card_supply")

    if has_new:
        new_price = f"${new_avg:,.0f}" if new_avg else ""
        rows.append(_ledger_row(new_label, f"{int(acquired):+,} {coin}", new_price))
    notes: list[tuple[str, str]] = []
    if total_held:
        hold_price = f"${total_avg:,.0f}" if total_avg else ""
        rows.append(_ledger_row(hold_label, f"{int(total_held):,} {coin}", hold_price))
        notes.append((hold_label, _asof_note(date_str)))
    if supply_pct is not None:
        rows.append(_ledger_row(supply_label, f"{supply_pct:.2f}%", ""))
        notes.append((supply_label, _t("tsy_card_live")))

    title = _card_title(name, date_str)
    lines = [heading(event_line)]
    if not rows:
        lines.append(_t("tsy_filing_detected"))
    else:
        lines += rows
        provenance = _provenance_line(notes) if len(notes) > 1 else ""
        if provenance:
            lines.append(f"-# {provenance}")
        sec_url = _sec_filing_url(purchase)
        if sec_url:
            lines.append(f"🔗 [SEC 8-K]({sec_url})")

    preview = rows[0].replace("**", "") if rows else event_line
    return Card(
        ACCENT_MSTR,
        title,
        subtitle=f"{symbol} {flag} · SEC 8-K",
        sections=["\n".join(lines)],
        summary=f"{title} · {preview}",
    )


def holdings_card(
    company_key: str,
    holdings: dict,
    last_filing_date: str | None,
) -> Card | None:
    cfg = COMPANIES.get(company_key)
    if not cfg:
        return None

    name = cfg["name"]
    symbol = cfg["symbol"]
    flag = cfg["flag"]
    coin = cfg["coin"]

    total_held = int(holdings.get("total_holdings") or 0)
    entry_total = holdings.get("total_entry_value_usd") or 0
    pct = holdings.get("percentage_of_total_supply")

    if not total_held or not entry_total:
        return None

    avg_price = entry_total / total_held
    event_line = _t("tsy_card_holdings_only").format(date=last_filing_date or "")

    rows = [_ledger_row(_t("tsy_card_hold"), f"{total_held:,} {coin}", f"${int(avg_price):,}")]
    if pct is not None:
        rows.append(_ledger_row(_t("tsy_card_supply"), f"{pct:.2f}%", ""))

    title = f"🏦 {name}"
    return Card(
        ACCENT_MSTR,
        title,
        subtitle=f"{symbol} {flag} · CoinGecko",
        sections=["\n".join([heading(event_line), *rows])],
        summary=f"{title} · " + rows[0].replace("**", ""),
    )
