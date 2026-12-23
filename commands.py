import asyncio
import logging

import discord
from discord import app_commands
from discord.ext import commands

from utils import get_guild_channel_id
from utils.i18n import t as _t
from utils.rate_guard import check_user_rate, init_temp_bans
from utils.tasks import fire_and_forget

logger = logging.getLogger(__name__)

# Per-user rate-limit state lives in utils/rate_guard, shared with button and modal interactions.
init_temp_bans()


async def _send_guard_msg(interaction: discord.Interaction, msg: str, deferred: bool) -> None:
    """Send a channel-guard rejection via response, or followup when deferred or already acknowledged."""
    try:
        if deferred or interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
    except discord.HTTPException as ex:
        if ex.code == 40060:  # already acknowledged
            try:
                await interaction.followup.send(msg, ephemeral=True)
            except Exception as fe:
                logger.debug("guard followup also failed: %s", fe)
        else:
            logger.warning("guard response failed: %s %s", type(ex).__name__, ex)
    except Exception as ex:
        logger.warning("guard response failed: %s %s", type(ex).__name__, ex)


async def ensure_server_channel(interaction: discord.Interaction, deferred: bool = False) -> bool:
    if interaction.guild is None:
        await _send_guard_msg(interaction, _t("cmd_guild_only"), deferred)
        return False

    allowed_channel_id = get_guild_channel_id(interaction.guild.id)

    if not allowed_channel_id:
        await _send_guard_msg(interaction, _t("cmd_no_channel"), deferred)
        return False

    if interaction.channel_id != allowed_channel_id:
        ch = interaction.guild.get_channel(allowed_channel_id)
        mention = ch.mention if ch else f"<#{allowed_channel_id}>"
        await _send_guard_msg(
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


async def reply_error(interaction: discord.Interaction, e: Exception | None = None):
    if e is not None:
        logger.error(
            "command error (user=%s): %s %s",
            interaction.user.id,
            type(e).__name__,
            e,
        )
    await _send_guard_msg(interaction, _t("cmd_error"), deferred=False)


async def _interaction_check(interaction: discord.Interaction) -> bool:
    """Guardian + rate limiter check for every slash command interaction."""
    from utils.guardian import check as guardian_check

    if not await guardian_check(interaction):
        return False

    if not await check_user_rate(interaction):
        return False

    # Fire-and-forget in a thread: usage tracking must never block the command.
    if interaction.command is not None:
        try:
            from utils.database import record_command_usage

            fire_and_forget(
                asyncio.to_thread(
                    record_command_usage, interaction.user.id, interaction.command.name
                ),
                "record_command_usage",
            )
        except Exception as e:
            logger.debug("command_usage tracking failed: %s", e)

    return True


def setup(bot: commands.Bot) -> None:
    """Register slash commands on the bot instance."""
    bot.tree.interaction_check = _interaction_check

    from commands_admin import setup_admin
    from commands_util import setup_util

    setup_admin(bot)
    setup_util(bot, ensure_server_channel_or_dm, reply_error)

    @bot.tree.error
    async def on_app_command_error(
        interaction: discord.Interaction, error: app_commands.AppCommandError
    ):
        logger.warning("app command error: %s", error)
        await reply_error(interaction)
