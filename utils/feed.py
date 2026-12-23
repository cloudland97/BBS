import logging
from datetime import datetime

import discord

from config import KST
from utils.i18n import t as _t
from utils.ui_helpers import BotLayoutView

from utils.feed_fetch import collect_feed_data
from utils.feed_format import (
    _fmt_morning,
    build_feed_container,
)

logger = logging.getLogger(__name__)


class _FeedButtons(discord.ui.ActionRow):
    @discord.ui.button(
        label=_t("feed_btn_open"),
        emoji="▶️",
        style=discord.ButtonStyle.secondary,
        custom_id="feed_btn_commands",
    )
    async def btn_commands(self, interaction: discord.Interaction, button: discord.ui.Button):
        try:
            await interaction.response.defer(ephemeral=True)
        except (discord.NotFound, discord.HTTPException):
            return
        try:
            from utils.util_views import BBSView

            await interaction.followup.send(view=BBSView(), ephemeral=True)
        except Exception:
            logger.exception("FeedView btn_commands error")

    @discord.ui.button(
        label=_t("feed_btn_sub"),
        emoji="\U0001f514",
        style=discord.ButtonStyle.secondary,
        custom_id="feed_btn_subscribe",
    )
    async def btn_subscribe(self, interaction: discord.Interaction, button: discord.ui.Button):
        try:
            await interaction.response.defer(ephemeral=True)
        except (discord.NotFound, discord.HTTPException):
            return
        try:
            from commands_subscribe import _SubscribeToggleView

            view = await _SubscribeToggleView.create(interaction.user.id)
            view.message = await interaction.followup.send(view=view, ephemeral=True)
        except Exception:
            logger.exception("FeedView btn_subscribe error")


class FeedView(BotLayoutView):
    def __init__(self, data: dict | None = None, now: datetime | None = None):
        super().__init__(timeout=None)
        row = _FeedButtons()
        if data is None:
            self.add_item(row)
        else:
            self.add_item(build_feed_container(data, now or datetime.now(KST), row))


__all__ = [
    "collect_feed_data",
    "build_feed_container",
    "FeedView",
]
