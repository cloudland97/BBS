import logging

import discord
from discord import app_commands

from config import GUILD
from utils import (
    get_guild_channel_id,
    get_guild_feed_message,
    set_guild_channel,
    set_guild_feed_message,
)
from utils.i18n import t as _t

logger = logging.getLogger(__name__)


def setup_admin(bot) -> None:
    """Register admin slash commands (bbset, bbsync)."""

    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @bot.tree.command(name="bbset", description=_t("cmd_bbset_desc"))
    async def bbset(interaction: discord.Interaction):
        if interaction.guild is None:
            try:
                await interaction.response.send_message(_t("admin_guild_only"), ephemeral=True)
            except (discord.NotFound, discord.HTTPException):
                pass
            return
        if not interaction.user.guild_permissions.administrator:
            try:
                await interaction.response.send_message(_t("admin_no_perm"), ephemeral=True)
            except (discord.NotFound, discord.HTTPException):
                pass
            return

        guild_id = interaction.guild.id
        old_channel_id = get_guild_channel_id(guild_id)
        old_msg_id = get_guild_feed_message(guild_id)
        set_guild_channel(guild_id, interaction.channel_id)
        moved = old_channel_id is not None and old_channel_id != interaction.channel_id
        if moved:
            # feed_loop edits feed_message_id inside the configured channel, so a
            # stale id would never resolve there; 0 makes it post a fresh feed.
            set_guild_feed_message(guild_id, 0)
            # Today's post was already claimed in the old channel; free it so the new one posts now.
            from datetime import datetime

            from config import KST
            from utils.db_storage import clear_notification_sent

            clear_notification_sent("feed_daily", f"{datetime.now(KST):%Y-%m-%d}:{guild_id}")
        try:
            ch = interaction.channel or interaction.guild.get_channel(interaction.channel_id)
            mention = ch.mention if ch else f"<#{interaction.channel_id}>"
            await interaction.response.send_message(
                _t("admin_channel_set").format(mention=mention),
                ephemeral=True,
            )
        except (discord.NotFound, discord.HTTPException):
            pass
        if moved and old_msg_id:
            old_ch = bot.get_channel(old_channel_id)
            if old_ch is not None:
                try:
                    await old_ch.get_partial_message(old_msg_id).delete()
                except (discord.NotFound, discord.Forbidden):
                    pass
                except discord.HTTPException as e:
                    logger.warning("bbset: old feed delete failed: %s %s", type(e).__name__, e)

    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @bot.tree.command(name="bbsync", description=_t("cmd_bbsync_desc"))
    async def bbsync(interaction: discord.Interaction):
        if interaction.guild is None:
            try:
                await interaction.response.send_message(
                    _t("admin_bbsync_guild_only"), ephemeral=True
                )
            except (discord.NotFound, discord.HTTPException):
                pass
            return
        if not interaction.user.guild_permissions.administrator:
            try:
                await interaction.response.send_message(_t("admin_no_perm"), ephemeral=True)
            except (discord.NotFound, discord.HTTPException):
                pass
            return
        try:
            await interaction.response.defer(thinking=True, ephemeral=True)
        except (discord.NotFound, discord.HTTPException) as e:
            logger.error("bbsync defer failed: %s %s", type(e).__name__, e)
            return
        try:
            if GUILD:
                bot.tree.copy_global_to(guild=GUILD)
                synced = await bot.tree.sync(guild=GUILD)
            else:
                synced = await bot.tree.sync()
            names = [c.name for c in synced]
            logger.info("bbsync: synced %d commands: %s", len(names), names)
            await interaction.followup.send(
                f"Synced {len(names)} commands: {', '.join(names)}", ephemeral=True
            )
        except Exception as e:
            logger.error("bbsync failed: %s %s", type(e).__name__, e)
            await interaction.followup.send(_t("cmd_error"), ephemeral=True)
