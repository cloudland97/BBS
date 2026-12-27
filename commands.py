import logging

import discord
from discord import app_commands
from discord.ext import commands

from commands_admin import setup_admin
from commands_util import setup_util
from utils.rate_guard import init_temp_bans
from utils.ui_helpers import _interaction_gate, reply_error

logger = logging.getLogger(__name__)

init_temp_bans()


async def _interaction_check(interaction: discord.Interaction) -> bool:
    return await _interaction_gate(interaction, getattr(interaction.command, "name", "slash"))


def setup(bot: commands.Bot) -> None:
    bot.tree.interaction_check = _interaction_check

    setup_admin(bot)
    setup_util(bot)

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
