import logging

import discord

from utils.ark_fetch import fetch_ark_ticker_trades
from utils.ark_format import format_ark_ticker_message
from utils.delivery import send_long as _send_long
from utils.i18n import t as _t
from utils.market_views import PagerView
from utils.ui_helpers import BotModal, owner_check

logger = logging.getLogger(__name__)


async def _send_ark_ticker_result(followup, user_id: int, ticker: str) -> None:
    trades = await fetch_ark_ticker_trades(ticker)
    if trades is None:
        await followup.send(_t("ark_source_down"), ephemeral=True)
        return
    if not trades:
        await followup.send(f"**{ticker}** {_t('ark_no_history')}", ephemeral=True)
        return
    await _send_ticker_page(followup, user_id, ticker, trades, page=0)


async def _send_ticker_page(followup, user_id: int, ticker: str, trades: list, page: int) -> None:
    msg, has_more = format_ark_ticker_message(trades, ticker, page=page)
    await _send_long(followup, msg, ephemeral=True)
    if not has_more:
        return

    async def send_next(interaction: discord.Interaction, _user_id: int) -> None:
        await _send_ticker_page(interaction.followup, user_id, ticker, trades, page + 1)

    next_view = PagerView(user_id, _t("ark_next_btn"), send_next)
    next_view.message = await followup.send(_t("ark_next_btn"), view=next_view, ephemeral=True)


class _ArkTickerSearchModal(BotModal):
    ticker_input = discord.ui.TextInput(
        label=_t("ark_ticker_label"),
        placeholder=_t("ark_ticker_ph"),
        min_length=1,
        max_length=10,
    )

    def __init__(self, user_id: int):
        super().__init__(title=_t("ark_search_title"))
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
