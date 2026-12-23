"""Utility slash commands (bbup, bbs) and the /bbs panel command handlers."""

import asyncio
import logging

import discord

from commands_ark_search import ark_ticker_rows
from commands_subscribe import _SubscribeToggleView
from utils.ark_fetch import stored_ark_recent_tickers, warm_ark_panel_data
from utils.tasks import fire_and_forget
from utils.i18n import t as _t
from utils.pubg_fetch import get_pubg_subscription
from utils.market_presenters import (
    fetch_bbark_content,
    fetch_bbbit_content,
    fetch_bbmk_content,
)
from utils.cards import send_card
from utils.market_views import ark_more_row, market_chart_rows, treasury_more_row
from utils.ui_helpers import is_handled, reply_expired
from utils.util_presenters import fetch_bbday_content
from utils.util_views import BBSView, PubgNicknameModal

logger = logging.getLogger(__name__)

_TTL = 600


async def safe_defer(
    interaction: discord.Interaction, cmd_name: str, ephemeral: bool = True, thinking: bool = False
) -> bool:
    """Defer an interaction response, returning False and logging on failure."""
    try:
        await interaction.response.defer(ephemeral=ephemeral, thinking=thinking)
        return True
    except (discord.NotFound, discord.HTTPException) as e:
        logger.error("interaction failed (cmd=%s): %s %s", cmd_name, type(e).__name__, e)
        return False


_CMD_NO_DEFER: frozenset[str] = frozenset({"bbup", "bbpg"})


async def _cmd_bbup(interaction: discord.Interaction, uid: int) -> None:
    task = asyncio.ensure_future(_SubscribeToggleView.create(uid))
    try:
        view = await asyncio.wait_for(asyncio.shield(task), 2.0)
    except TimeoutError:
        # Slow DB: ack inside Discord's 3 s window, then post the panel when it is ready.
        await interaction.response.defer(ephemeral=True, thinking=True)
        await interaction.followup.send(view=await task, ephemeral=True)
        return
    await interaction.response.send_message(view=view, ephemeral=True, delete_after=_TTL)


async def _cmd_bbpg(interaction: discord.Interaction, uid: int) -> None:
    # Prefill the subscribed nickname: most lookups are of one's own account.
    sub = get_pubg_subscription(uid)
    await interaction.response.send_modal(PubgNicknameModal(sub["nickname"] if sub else None))


async def _cmd_bbtt(interaction: discord.Interaction, uid: int) -> None:
    from commands_sports import _bbtt_more_rows, _fetch_bbtt_content

    card, spurs_pos, has_next = await _fetch_bbtt_content()
    rows = _bbtt_more_rows(interaction.user.id, spurs_pos) if has_next else None
    await send_card(interaction.followup, card, rows=rows)


async def _cmd_bbf1(interaction: discord.Interaction, uid: int) -> None:
    from commands_sports import _fetch_bbf1_content

    card, no_sched_msg = await _fetch_bbf1_content()
    if card is None:
        await interaction.followup.send(no_sched_msg, ephemeral=True)
        return
    await send_card(interaction.followup, card)


async def _cmd_bbmk(interaction: discord.Interaction, uid: int) -> None:
    card = await fetch_bbmk_content()
    await send_card(interaction.followup, card, rows=market_chart_rows(interaction.user.id))


async def _cmd_bbmstr(interaction: discord.Interaction, uid: int) -> None:
    card, has_filings = await fetch_bbbit_content()
    rows = [treasury_more_row(uid)] if has_filings else None
    await send_card(interaction.followup, card, rows=rows)


async def _cmd_bbark(interaction: discord.Interaction, uid: int) -> None:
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
            "ARK ticker search rows build failed (user=%s): %s %s", uid, type(e).__name__, e
        )
    await send_card(interaction.followup, card, rows=rows)


async def _cmd_bbday(interaction: discord.Interaction, uid: int) -> None:
    # On demand at any hour, so the title names the weather, not the morning briefing.
    card = await fetch_bbday_content(uid, "card_weather_title", special_timeout=5)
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
    key: str,
    interaction: discord.Interaction,
    uid: int,
    *,
    predeferred: bool = False,
) -> None:
    """Run one /bbs panel command under the shared defer/error policy."""
    handler = _CMD_HANDLERS.get(key)
    if handler is None:
        await reply_expired(interaction)
        return
    if key not in _CMD_NO_DEFER and not predeferred:
        try:
            await interaction.response.defer(thinking=True, ephemeral=True)
        except (discord.NotFound, discord.HTTPException):
            return
    try:
        await handler(interaction, uid)
    except Exception as e:
        logger.error(
            "bbs button error (%s, user=%s): %s %s",
            key,
            interaction.user.id,
            type(e).__name__,
            e,
        )
        try:
            await interaction.followup.send(
                _t("cmd_error"),
                ephemeral=True,
            )
        except Exception as e:
            logger.debug("bbs button error-followup send failed: %s", e)


# Discord's 3 s ack window minus headroom for a handler's own reply in flight.
_UNHANDLED_WAIT = 2.5


async def _unhandled_component_fallback(interaction: discord.Interaction) -> None:
    # A view lost on restart or timeout leaves the click with no handler at all.
    if interaction.type != discord.InteractionType.component:
        return
    await asyncio.sleep(_UNHANDLED_WAIT)
    if is_handled(interaction.id):
        return
    await reply_expired(interaction)


def setup_util(bot, ensure_server_channel_or_dm, reply_error) -> None:
    """Register utility slash commands (bbup, bbs) and the expired-panel fallback."""
    bot.add_listener(_unhandled_component_fallback, "on_interaction")

    # Slash name is "bbdm"; the panel and its button keys stay "bbup" internally.
    @bot.tree.command(name="bbdm", description=_t("cmd_bbup_desc"))
    async def bbdm(interaction: discord.Interaction):
        if not await safe_defer(interaction, "bbdm"):
            return
        if not await ensure_server_channel_or_dm(interaction, deferred=True):
            return
        view = await _SubscribeToggleView.create(interaction.user.id)
        view.message = await interaction.followup.send(view=view, ephemeral=True)

    @bot.tree.command(name="bbs", description=_t("cmd_bbs_desc"))
    async def bbs(interaction: discord.Interaction):
        if not await safe_defer(interaction, "bbs"):
            return
        if not await ensure_server_channel_or_dm(interaction, deferred=True):
            return
        try:
            await interaction.followup.send(
                view=BBSView(),
                ephemeral=True,
            )
        except (discord.NotFound, discord.HTTPException):
            pass
