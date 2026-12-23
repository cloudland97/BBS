import asyncio
import io
import logging
import time

import discord

from utils import (
    fetch_ark_extended_trades,
    fetch_yf_history,
    format_ark_extended_message,
    generate_market_chart,
)
from utils.cache import SingleFlight
from utils.delivery import send_long as _send_long
from utils.i18n import t as _t
from utils.market_assets import MARKET_CHART_ASSETS
from utils.market_fetch import (
    _KIS_PINNED_SYMBOLS,
    cached_market_quote,
    fetch_market_data,
    pin_history_to_quote,
)
from utils.cards import send_card
from utils.treasury_sec import fetch_recent_filings, purchase_card
from utils.ui_helpers import owner_check, BotView

logger = logging.getLogger(__name__)

_CHART_PERIODS = [
    ("5d", "1h"),
    ("1mo", "1d"),
    ("3mo", "1d"),
    ("6mo", "1d"),
    ("1y", "1wk"),
]
_CHART_PERIOD_KEYS = {
    "5d": "mkt_period_1w",
    "1mo": "mkt_period_1m",
    "3mo": "mkt_period_3m",
    "6mo": "mkt_period_6m",
    "1y": "mkt_period_1y",
}


_HISTORY_TTL_S = 30 * 60
_INTRADAY_HISTORY_TTL_S = 5 * 60
_HISTORY_MAX_STALE_S = 24 * 3600
# Yahoo answered the history request in 0.20-0.35 s (14 calls, 2026-12-21); a click waits this long at most.
_HISTORY_REFRESH_BUDGET_S = 1.5
# (symbol, range_str, interval) -> (monotonic fetched_at, history); only non-empty fetches are stored.
_history_cache: dict[tuple[str, str, str], tuple[float, dict]] = {}
_history_flight = SingleFlight()


async def _fetch_history_store(key: tuple[str, str, str]) -> dict | None:
    history = await fetch_yf_history(*key)
    if history:
        _history_cache[key] = (time.monotonic(), history)
    return history


async def _chart_history(symbol: str, range_str: str, interval: str) -> dict | None:
    """Stored history when fresh; past the TTL a refresh gets a short budget, then the stored copy (up to a day old)."""
    key = (symbol, range_str, interval)
    entry = _history_cache.get(key)
    if entry is not None:
        age = time.monotonic() - entry[0]
        ttl = _HISTORY_TTL_S if interval in ("1d", "1wk") else _INTRADAY_HISTORY_TTL_S
        if age < ttl:
            return entry[1]
        if age < _HISTORY_MAX_STALE_S:
            # The flight keeps running past the budget and fills the store for the next click.
            try:
                fresh = await asyncio.wait_for(
                    _history_flight.run(key, lambda: _fetch_history_store(key)),
                    _HISTORY_REFRESH_BUDGET_S,
                )
            except TimeoutError:
                fresh = None
            return fresh or entry[1]
    return await _history_flight.run(key, lambda: _fetch_history_store(key))


async def warm_click_stores() -> None:
    """Fill F1 standings and the default chart histories behind the panel buttons; never raises."""
    from utils.http_session import get_session
    from utils.ics import fetch_f1_standings

    try:
        await fetch_f1_standings(get_session())
    except Exception as e:
        logger.warning("f1 standings warm failed: %s %s", type(e).__name__, e)
    for asset in MARKET_CHART_ASSETS:
        try:
            await _chart_history(asset["symbol"], "3mo", "1d")
        except Exception as e:
            logger.warning(
                "chart history warm failed (%s): %s %s", asset["symbol"], type(e).__name__, e
            )
        await asyncio.sleep(1)


async def _pin_quote(symbol: str) -> dict | None:
    """KIS index quote for the pin; without a snapshot under 5 min, a refresh gets the history's budget."""
    quote = cached_market_quote(symbol)
    if quote is not None or symbol not in _KIS_PINNED_SYMBOLS:
        return quote
    # A snapshot fetch took 0.36-0.40 s, 2.15 s right after boot (2026-12-21).
    try:
        await asyncio.wait_for(fetch_market_data(), _HISTORY_REFRESH_BUDGET_S)
    except Exception as e:
        logger.info("chart %s: no fresh quote to pin: %s", symbol, type(e).__name__)
    return cached_market_quote(symbol)


async def _chart_file(
    label: str, symbol: str, range_str: str, interval: str
) -> "tuple[discord.File | None, str]":
    """(chart PNG, "") or (None, warning text); renders on every call so the KIS pin is current."""
    history, quote = await asyncio.gather(
        _chart_history(symbol, range_str, interval), _pin_quote(symbol)
    )
    if not history:
        return None, f"\u26a0\ufe0f {_t('mkt_chart_no_data')}"
    # Pin a copy: the stored history must keep Yahoo's own last bar.
    history = {**history, "closes": list(history["closes"])}
    pin_history_to_quote(symbol, history, quote, interval)
    try:
        buf = await asyncio.to_thread(generate_market_chart, label, history, range_str)
    except Exception:
        logger.exception("chart render failed: %s %s", symbol, range_str)
        buf = None
    if buf is None:
        return None, f"\u26a0\ufe0f {_t('mkt_chart_fail')}"
    return discord.File(io.BytesIO(buf.getvalue()), filename=f"market_{symbol}_{range_str}.png"), ""


class MarketChartPeriodView(BotView):
    def __init__(self, label: str, symbol: str, user_id: int):
        super().__init__(timeout=600)
        self._label = label
        self._symbol = symbol
        self._user_id = user_id
        self._buttons: dict[str, discord.ui.Button] = {}
        for range_str, interval in _CHART_PERIODS:
            btn_label = _t(_CHART_PERIOD_KEYS.get(range_str, "mkt_period_3m"))
            btn = discord.ui.Button(label=btn_label, style=discord.ButtonStyle.secondary)
            btn.callback = self._make_callback(range_str, interval)
            self._buttons[range_str] = btn
            self.add_item(btn)
        self._select("3mo")

    def _select(self, range_str: str) -> None:
        for key, btn in self._buttons.items():
            btn.style = (
                discord.ButtonStyle.primary if key == range_str else discord.ButtonStyle.secondary
            )

    async def on_timeout(self) -> None:
        # The chart stays useful after expiry; drop only the buttons, with no notice over the image.
        if self.message is None:
            return
        try:
            await self.message.edit(view=None)
        except (discord.NotFound, discord.HTTPException) as e:
            logger.debug("chart buttons removal failed: %s %s", type(e).__name__, e)

    def _make_callback(self, range_str: str, interval: str):
        async def callback(interaction: discord.Interaction):
            if not await owner_check(interaction, self._user_id):
                return
            # A component defer acknowledges as an update, so the chart message is edited in place.
            await interaction.response.defer()
            file, warning = await _chart_file(self._label, self._symbol, range_str, interval)
            if file is None:
                await interaction.followup.send(warning, ephemeral=True)
                return
            self._select(range_str)
            try:
                await interaction.edit_original_response(
                    content=None, attachments=[file], view=self
                )
            except (discord.NotFound, discord.HTTPException) as e:
                logger.warning("chart period edit failed: %s %s", type(e).__name__, e)

        return callback


def market_chart_rows(user_id: int) -> list[discord.ui.ActionRow]:
    """Chart symbol buttons as ActionRows (grouped by asset row) for the bbmk V2 card."""

    def make_callback(label: str, symbol: str):
        async def callback(interaction: discord.Interaction):
            if not await owner_check(interaction, user_id):
                return
            await interaction.response.defer(thinking=True, ephemeral=True)
            period_view = MarketChartPeriodView(label, symbol, user_id)
            file, warning = await _chart_file(label, symbol, "3mo", "1d")
            # The period buttons ride on the chart (or the warning) so another range is one click away.
            kwargs = {"file": file} if file is not None else {"content": warning}
            period_view.message = await interaction.followup.send(
                view=period_view, ephemeral=True, wait=True, **kwargs
            )

        return callback

    rows: dict[int, discord.ui.ActionRow] = {}
    for asset in MARKET_CHART_ASSETS:
        label = asset["label"]
        btn = discord.ui.Button(label=f"\U0001f4c8 {label}", style=discord.ButtonStyle.secondary)
        btn.callback = make_callback(label, asset["symbol"])
        rows.setdefault(asset["row"], discord.ui.ActionRow()).add_item(btn)
    return [rows[k] for k in sorted(rows)]


async def _send_treasury_page(interaction: discord.Interaction, user_id: int, page: int) -> None:
    """Send the filing cards after page `page`; the next-page button sits inside the last card."""
    try:
        pp = TreasuryMoreView._PER_PAGE
        start = pp * (page + 1)
        end = start + pp
        total_fetch = end + 1
        recent = await fetch_recent_filings(n=total_fetch)
        filings = (recent.get("strategy", []) or [])[start:end]
        has_more = len(recent.get("strategy", []) or []) > end

        if not filings:
            await interaction.followup.send(_t("tsy_no_more"), ephemeral=True)
            return

        for idx, purchase in enumerate(filings):
            last = idx == len(filings) - 1
            rows = [treasury_more_row(user_id, page + 1)] if has_more and last else None
            await send_card(interaction.followup, purchase_card(purchase), rows=rows)
    except Exception as e:
        logger.error(
            "treasury more view error (user=%s): %s %s",
            user_id,
            type(e).__name__,
            e,
        )
        try:
            await interaction.followup.send(_t("cmd_error"), ephemeral=True)
        except (discord.NotFound, discord.HTTPException):
            pass


async def _send_ark_page(interaction: discord.Interaction, user_id: int, page: int) -> None:
    """Send one page of older ARK trades, chaining an ArkMoreView for the next page."""
    try:
        data = await fetch_ark_extended_trades()
        msg, has_more = format_ark_extended_message(data, page=page)
        await _send_long(interaction.followup, msg, ephemeral=True)
        if has_more:
            next_view = ArkMoreView(user_id, page + 1)
            next_view.message = await interaction.followup.send(
                _t("ark_next_btn"), view=next_view, ephemeral=True
            )
    except Exception as e:
        logger.error(
            "ARK more view error (user=%s): %s %s",
            user_id,
            type(e).__name__,
            e,
        )
        try:
            await interaction.followup.send(_t("cmd_error"), ephemeral=True)
        except (discord.NotFound, discord.HTTPException):
            pass


def _pager_row(user_id: int, label: str, send_page, page: int) -> discord.ui.ActionRow:
    """One-button ActionRow for a V2 card; the click disables it in place, then sends the page."""
    btn = discord.ui.Button(label=label, style=discord.ButtonStyle.secondary)

    async def callback(interaction: discord.Interaction):
        if not await owner_check(interaction, user_id):
            return
        btn.disabled = True
        view = btn.view
        # stop() drops the whole view from the store, so only when no other control remains.
        if view is not None and not any(
            item is not btn and item.is_dispatchable() and not getattr(item, "disabled", False)
            for item in view.walk_children()
        ):
            view.stop()  # used pager: no expiry notice later
        # Re-send the card's own LayoutView: a plain view here would replace the whole card.
        if view is not None:
            try:
                await interaction.response.edit_message(view=view)
            except (discord.NotFound, discord.HTTPException) as e:
                logger.warning("pager edit failed: %s %s", type(e).__name__, e)
                return
        await send_page(interaction, user_id, page)

    btn.callback = callback
    return discord.ui.ActionRow(btn)


def treasury_more_row(user_id: int, page: int = 0) -> discord.ui.ActionRow:
    """Earlier-filings pager button for the MSTR card (TreasuryMoreView inside the card)."""
    label = _t("tsy_more_btn") if page == 0 else _t("tsy_next_btn")
    return _pager_row(user_id, label, _send_treasury_page, page)


def ark_more_row(user_id: int) -> discord.ui.ActionRow:
    """Older-trades (D-2~) button for the ARK card (ArkMoreView inside the card)."""
    return _pager_row(user_id, _t("ark_more_btn"), _send_ark_page, 0)


class TreasuryMoreView(BotView):
    _PER_PAGE = 1

    def __init__(self, user_id: int, page: int = 0):
        super().__init__(timeout=600)
        self.user_id = user_id
        self.page = page
        self.more_button.label = _t("tsy_more_btn") if page == 0 else _t("tsy_next_btn")

    @discord.ui.button(label="\U0001f4cb More filings", style=discord.ButtonStyle.secondary)
    async def more_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await owner_check(interaction, self.user_id):
            return
        button.disabled = True
        self.stop()  # used pager: no expiry notice later
        try:
            await interaction.response.edit_message(view=self)
        except (discord.NotFound, discord.HTTPException) as e:
            logger.warning("pager edit failed: %s %s", type(e).__name__, e)
            return
        await _send_treasury_page(interaction, self.user_id, self.page)


class ArkMoreView(BotView):
    def __init__(self, user_id: int, page: int = 0):
        super().__init__(timeout=600)
        self.user_id = user_id
        self.page = page
        self.more_button.label = _t("ark_more_btn") if page == 0 else _t("ark_next_btn")

    @discord.ui.button(label="\U0001f4cb More (D-2~)", style=discord.ButtonStyle.secondary)
    async def more_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await owner_check(interaction, self.user_id):
            return
        button.disabled = True
        self.stop()  # used pager: no expiry notice later
        try:
            await interaction.response.edit_message(view=self)
        except (discord.NotFound, discord.HTTPException) as e:
            logger.warning("pager edit failed: %s %s", type(e).__name__, e)
            return
        await _send_ark_page(interaction, self.user_id, self.page)
