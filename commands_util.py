import asyncio
import logging

import discord

from commands_ark_search import ark_ticker_rows
from commands_sports import _bbtt_more_rows
from commands_subscribe import _SubscribeToggleView
from utils.ark_fetch import stored_ark_recent_tickers, warm_ark_panel_data
from utils.cards import send_card
from utils.db_storage import get_guild_channel_id
from utils.f1_presenters import fetch_bbf1_content
from utils.i18n import t as _t
from utils.market_presenters import (
    fetch_bbark_content,
    fetch_bbmk_content,
    fetch_bbmstr_content,
)
from utils.market_views import ark_more_row, market_chart_rows, treasury_more_row
from utils.pubg_fetch import get_pubg_subscription
from utils.spurs_presenters import fetch_bbtt_content
from utils.tasks import fire_and_forget
from utils.ui_helpers import is_handled, reply_error, reply_expired, send_guard_msg
from utils.util_presenters import fetch_bbday_content
from utils.util_views import CMD_NO_DEFER, BBSView, PubgNicknameModal, set_panel_actions

logger = logging.getLogger(__name__)

_TTL = 600


async def ensure_server_channel_or_dm(interaction: discord.Interaction) -> bool:
    if interaction.guild is None:
        return True

    allowed_channel_id = get_guild_channel_id(interaction.guild.id)
    if not allowed_channel_id:
        await send_guard_msg(interaction, _t("cmd_no_channel"))
        return False

    if interaction.channel_id != allowed_channel_id:
        ch = interaction.guild.get_channel(allowed_channel_id)
        mention = ch.mention if ch else f"<#{allowed_channel_id}>"
        await send_guard_msg(interaction, _t("cmd_wrong_channel").format(mention=mention))
        return False

    return True


async def safe_defer(interaction: discord.Interaction, cmd_name: str) -> bool:
    try:
        await interaction.response.defer(ephemeral=True)
        return True
    except discord.HTTPException as e:
        logger.error("interaction failed (cmd=%s): %s %s", cmd_name, type(e).__name__, e)
        return False


async def _open_subscribe_panel(interaction: discord.Interaction) -> None:
    view = await _SubscribeToggleView.create(interaction.user.id)
    view.message = await interaction.followup.send(view=view, ephemeral=True)


async def _cmd_bbup(interaction: discord.Interaction) -> None:
    task = asyncio.ensure_future(_SubscribeToggleView.create(interaction.user.id))
    try:
        view = await asyncio.wait_for(asyncio.shield(task), 2.0)
    except TimeoutError:
        await interaction.response.defer(ephemeral=True, thinking=True)
        view = await task
        view.message = await interaction.followup.send(view=view, ephemeral=True)
        return
    await interaction.response.send_message(view=view, ephemeral=True, delete_after=_TTL)


async def _cmd_bbpg(interaction: discord.Interaction) -> None:
    sub = get_pubg_subscription(interaction.user.id)
    await interaction.response.send_modal(PubgNicknameModal(sub["nickname"] if sub else None))


async def _cmd_bbtt(interaction: discord.Interaction) -> None:
    card, spurs_pos, has_next = await fetch_bbtt_content()
    rows = _bbtt_more_rows(interaction.user.id, spurs_pos) if has_next else None
    await send_card(interaction.followup, card, rows=rows)


async def _cmd_bbf1(interaction: discord.Interaction) -> None:
    card, no_sched_msg = await fetch_bbf1_content()
    if card is None:
        await interaction.followup.send(no_sched_msg, ephemeral=True)
        return
    await send_card(interaction.followup, card)


async def _cmd_bbmk(interaction: discord.Interaction) -> None:
    card = await fetch_bbmk_content()
    await send_card(interaction.followup, card, rows=market_chart_rows(interaction.user.id))


async def _cmd_bbmstr(interaction: discord.Interaction) -> None:
    card, has_filings = await fetch_bbmstr_content()
    rows = [treasury_more_row(interaction.user.id)] if has_filings else None
    await send_card(interaction.followup, card, rows=rows)


async def _cmd_bbark(interaction: discord.Interaction) -> None:
    card = await fetch_bbark_content()
    rows = [ark_more_row(interaction.user.id)]
    try:
        tickers = stored_ark_recent_tickers()
        if tickers:
            rows += ark_ticker_rows(interaction.user.id, tickers)
        else:
            fire_and_forget(warm_ark_panel_data(), "ark_panel_warm")
    except Exception as e:
        logger.error(
            "ARK ticker search rows build failed (user=%s): %s %s",
            interaction.user.id,
            type(e).__name__,
            e,
        )
    await send_card(interaction.followup, card, rows=rows)


async def _cmd_bbday(interaction: discord.Interaction) -> None:
    card = await fetch_bbday_content(interaction.user.id, "card_weather_title")
    await send_card(interaction.followup, card)


_CMD_HANDLERS: dict[str, object] = {
    "bbup": _cmd_bbup,
    "bbpg": _cmd_bbpg,
    "bbtt": _cmd_bbtt,
    "bbf1": _cmd_bbf1,
    "bbmk": _cmd_bbmk,
    "bbark": _cmd_bbark,
    "bbmstr": _cmd_bbmstr,
    "bbday": _cmd_bbday,
}


async def _run_bbs_command(
    key: str, interaction: discord.Interaction, *, predeferred: bool = False
) -> None:
    handler = _CMD_HANDLERS.get(key)
    if handler is None:
        await reply_expired(interaction)
        return
    if key not in CMD_NO_DEFER and not predeferred:
        try:
            await interaction.response.defer(thinking=True, ephemeral=True)
        except discord.HTTPException:
            return
    try:
        await handler(interaction)
    except Exception as e:
        logger.error(
            "bbs button error (%s, user=%s): %s %s",
            key,
            interaction.user.id,
            type(e).__name__,
            e,
        )
        await reply_error(interaction)


_UNHANDLED_WAIT = 2.5


async def _unhandled_component_fallback(interaction: discord.Interaction) -> None:
    if interaction.type != discord.InteractionType.component:
        return
    await asyncio.sleep(_UNHANDLED_WAIT)
    if is_handled(interaction.id):
        return
    await reply_expired(interaction)


def setup_util(bot) -> None:
    set_panel_actions(_run_bbs_command, _open_subscribe_panel)
    bot.add_listener(_unhandled_component_fallback, "on_interaction")

    @bot.tree.command(name="bbdm", description=_t("cmd_bbup_desc"))
    async def bbdm(interaction: discord.Interaction):
        if not await safe_defer(interaction, "bbdm"):
            return
        if not await ensure_server_channel_or_dm(interaction):
            return
        await _open_subscribe_panel(interaction)

    @bot.tree.command(name="bbs", description=_t("cmd_bbs_desc"))
    async def bbs(interaction: discord.Interaction):
        if not await safe_defer(interaction, "bbs"):
            return
        if not await ensure_server_channel_or_dm(interaction):
            return
        try:
            await interaction.followup.send(
                view=BBSView(),
                ephemeral=True,
            )
        except discord.HTTPException:
            pass
