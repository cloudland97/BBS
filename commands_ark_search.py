"""ARK ticker search UI: select menu, manual input modal, paginated results."""

import logging

import discord

from utils.ui_helpers import owner_check, BotModal, BotView
from utils.delivery import send_long as _send_long
from utils.i18n import t as _t

logger = logging.getLogger(__name__)


async def _send_ark_ticker_result(followup, user_id: int, ticker: str) -> None:
    """Fetch and send paginated ARK trade history for a ticker. Shared by select and modal."""
    from utils import fetch_ark_ticker_trades
    from utils.ark_format import format_ark_ticker_message

    trades = await fetch_ark_ticker_trades(ticker)
    if trades is None:
        await followup.send(_t("ark_source_down"), ephemeral=True)
        return
    if not trades:
        await followup.send(f"**{ticker}** {_t('ark_no_history')}", ephemeral=True)
        return
    msg, has_more = format_ark_ticker_message(trades, ticker, page=0)
    await _send_long(followup, msg, ephemeral=True)
    if has_more:
        next_view = _ArkTickerPageView(user_id, ticker, trades, page=1)
        next_view.message = await followup.send(_t("ark_next_btn"), view=next_view, ephemeral=True)


class _ArkTickerPageView(BotView):
    """Paginate through ticker trade history."""

    def __init__(self, user_id: int, ticker: str, trades: list, page: int):
        super().__init__(timeout=600)
        self._user_id = user_id
        self._ticker = ticker
        self._trades = trades
        self._page = page
        self.next_button.label = _t("ark_next_btn")

    @discord.ui.button(label="▶ Next", style=discord.ButtonStyle.secondary)
    async def next_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await owner_check(interaction, self._user_id):
            return
        button.disabled = True
        self.stop()  # used pager: no expiry notice later
        try:
            await interaction.response.edit_message(view=self)
        except (discord.NotFound, discord.HTTPException) as e:
            logger.warning("pager edit failed: %s %s", type(e).__name__, e)
            return
        from utils.ark_format import format_ark_ticker_message

        msg, has_more = format_ark_ticker_message(self._trades, self._ticker, page=self._page)
        await _send_long(interaction.followup, msg, ephemeral=True)
        if has_more:
            next_view = _ArkTickerPageView(
                self._user_id, self._ticker, self._trades, self._page + 1
            )
            next_view.message = await interaction.followup.send(
                _t("ark_next_btn"), view=next_view, ephemeral=True
            )


class _ArkTickerSearchModal(BotModal, title="ARK Ticker Search"):
    ticker_input = discord.ui.TextInput(
        label="Ticker",
        placeholder="e.g. TSLA, NVDA, COIN",
        min_length=1,
        max_length=10,
    )

    def __init__(self, user_id: int):
        super().__init__(title=_t("ark_search_title"))
        self.ticker_input.label = _t("ark_ticker_label")
        self.ticker_input.placeholder = _t("ark_ticker_ph")
        self._user_id = user_id

    async def on_submit(self, interaction: discord.Interaction):
        if interaction.user.id != self._user_id:
            await interaction.response.send_message(_t("no_perm"), ephemeral=True)
            return
        await interaction.response.defer(thinking=True, ephemeral=True)
        ticker = self.ticker_input.value.strip().upper()
        try:
            await _send_ark_ticker_result(interaction.followup, self._user_id, ticker)
        except Exception as e:
            logger.error("ARK ticker search modal error: %s %s", type(e).__name__, e)
            await interaction.followup.send(_t("ark_search_error"), ephemeral=True)


def ark_ticker_rows(user_id: int, tickers: list[tuple[str, str]]) -> list[discord.ui.ActionRow]:
    """Recent-ticker select + manual input button as ActionRows for the ARK card."""

    async def select_callback(interaction: discord.Interaction):
        if not await owner_check(interaction, user_id):
            return
        ticker = interaction.data["values"][0]
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            await _send_ark_ticker_result(interaction.followup, user_id, ticker)
        except Exception as e:
            logger.error("ARK ticker select error: %s %s", type(e).__name__, e)
            await interaction.followup.send(_t("ark_search_error"), ephemeral=True)

    async def manual_callback(interaction: discord.Interaction):
        if not await owner_check(interaction, user_id):
            return
        modal = _ArkTickerSearchModal(user_id)
        await interaction.response.send_modal(modal)

    options = [
        discord.SelectOption(label=tkr, description=_t("ark_recent_trade").format(date=date[5:]))
        for tkr, date in tickers
    ]
    select = discord.ui.Select(
        placeholder=_t("ark_select_ticker_ph"),
        options=options,
        min_values=1,
        max_values=1,
    )
    select.callback = select_callback

    manual_btn = discord.ui.Button(label=_t("ark_manual_btn"), style=discord.ButtonStyle.secondary)
    manual_btn.callback = manual_callback
    return [discord.ui.ActionRow(select), discord.ui.ActionRow(manual_btn)]
