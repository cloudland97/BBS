import logging

import discord
from discord import app_commands
from discord.ext import commands

from commands_admin import setup_admin
from commands_util import setup_util
from utils.db_storage import get_guild_channel_id
from utils.i18n import t as _t
from utils.rate_guard import init_temp_bans
from utils.ui_helpers import _interaction_gate, reply_error, send_guard_msg

logger = logging.getLogger(__name__)

init_temp_bans()


async def ensure_server_channel(interaction: discord.Interaction, deferred: bool = False) -> bool:
    if interaction.guild is None:
        await send_guard_msg(interaction, _t("cmd_guild_only"), deferred)
        return False

    allowed_channel_id = get_guild_channel_id(interaction.guild.id)

    if not allowed_channel_id:
        await send_guard_msg(interaction, _t("cmd_no_channel"), deferred)
        return False

    if interaction.channel_id != allowed_channel_id:
        ch = interaction.guild.get_channel(allowed_channel_id)
        mention = ch.mention if ch else f"<#{allowed_channel_id}>"
        await send_guard_msg(
            interaction,
            _t("cmd_wrong_channel").format(mention=mention),
            deferred,
        )
        return False

    return True


async def ensure_server_channel_or_dm(
    interaction: discord.Interaction, deferred: bool = False
) -> bool:
    if interaction.guild is None:
        return True
    return await ensure_server_channel(interaction, deferred=deferred)


async def _interaction_check(interaction: discord.Interaction) -> bool:
    return await _interaction_gate(interaction, getattr(interaction.command, "name", "slash"))


def setup(bot: commands.Bot) -> None:
    bot.tree.interaction_check = _interaction_check

    setup_admin(bot)
    setup_util(bot, ensure_server_channel_or_dm)

    @bot.tree.error
    async def on_app_command_error(
        interaction: discord.Interaction, error: app_commands.AppCommandError
    ):
        cause = getattr(error, "original", error)
        if isinstance(cause, discord.NotFound) and cause.code == 10062:
            logger.warning("app command expired before the reply: %s", error)
        else:
            logger.error("app command error: %s", error, exc_info=error)
        await reply_error(interaction)
