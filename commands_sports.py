import asyncio
import logging

import discord

from utils.football_data import fetch_pl_assists, fetch_pl_full_standings, fetch_pl_scorers
from utils.formatters import format_pl_full_standings, format_pl_scorers
from utils.i18n import t as _t
from utils.ui_helpers import owner_check

logger = logging.getLogger(__name__)

_CLICK_PL_STATS_MAX_STALE_S = 24 * 3600


def _bbtt_more_rows(user_id: int, spurs_pos: int | None) -> list[discord.ui.ActionRow]:
    async def full_standings(interaction: discord.Interaction):
        if not await owner_check(interaction, user_id):
            return
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            table = await fetch_pl_full_standings()
            msg = format_pl_full_standings(table, spurs_pos)
            await interaction.followup.send(msg or _t("no_data"), ephemeral=True)
        except Exception as e:
            logger.error("bbtt standings button error: %s %s", type(e).__name__, e)
            await interaction.followup.send(_t("lookup_fail"), ephemeral=True)

    async def player_stats(interaction: discord.Interaction):
        if not await owner_check(interaction, user_id):
            return
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            scorers, assists = await asyncio.gather(
                fetch_pl_scorers(max_stale_s=_CLICK_PL_STATS_MAX_STALE_S),
                fetch_pl_assists(max_stale_s=_CLICK_PL_STATS_MAX_STALE_S),
            )
            msg = format_pl_scorers(scorers, assists)
            await interaction.followup.send(msg or _t("no_data"), ephemeral=True)
        except Exception as e:
            logger.error("bbtt scorers button error: %s %s", type(e).__name__, e)
            await interaction.followup.send(_t("lookup_fail"), ephemeral=True)

    row = discord.ui.ActionRow()
    for key, callback in (("bbtt_btn_table", full_standings), ("bbtt_btn_scorers", player_stats)):
        btn = discord.ui.Button(label=_t(key), style=discord.ButtonStyle.secondary)
        btn.callback = callback
        row.add_item(btn)
    return [row]
