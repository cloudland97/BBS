"""Morning briefing city-selection UI views for the bbup subscription panel."""

import asyncio
import logging

import discord

from utils.ui_helpers import owner_check, BotView
from utils import (
    add_morning_city,
    get_morning_intl,
    remove_morning_city,
    set_morning_intl,
)
from utils.morning_fetch import INTL_CITIES
from utils.i18n import t as _t
from utils.tasks import fire_and_forget

logger = logging.getLogger(__name__)


async def _refresh_parent_panel(parent_view, parent_interaction) -> None:
    """Rebuild the passed bbup panel, else it keeps the morning row state it was drawn with."""
    if parent_view is None or parent_interaction is None:
        return
    try:
        await parent_view.refresh_state()
        await parent_interaction.edit_original_response(view=parent_view)
    except Exception as e:
        logger.debug("bbup panel refresh failed: %s %s", type(e).__name__, e)


async def _apply_city_selection(
    interaction: discord.Interaction,
    user_id: int,
    current: set[str],
    selected: set[str],
    parent_view=None,
    parent_interaction=None,
) -> None:
    """Apply morning city add/remove and send confirmation response."""

    def _apply() -> None:
        for city in selected - current:
            add_morning_city(user_id, city)
        for city in current - selected:
            remove_morning_city(user_id, city)

    await asyncio.to_thread(_apply)

    lines = []
    for city in sorted(selected - current):
        lines.append(f"\u2705 {city}")
    for city in sorted(current - selected):
        lines.append(f"\u274c {city}")

    cur_subs_label = _t("morning_city_cur_subs")
    if selected:
        summary = f"{cur_subs_label}{', '.join(selected)}"
    elif lines:
        summary = _t("morning_city_all_removed")
    else:
        summary = _t("morning_city_no_change")

    done_label = _t("morning_city_done")
    msg = f"**\U0001f305 {done_label}**\n"
    if lines:
        msg += "\n".join(lines) + "\n"
    msg += summary

    await interaction.response.send_message(msg, ephemeral=True)
    await _refresh_parent_panel(parent_view, parent_interaction)

    added = selected - current
    if added and not current and selected:
        from commands_subscribe import _welcome_due, send_subscribe_dm
        from utils.database import record_subscription_event as _rec_sub

        if await asyncio.to_thread(_welcome_due, interaction.user.id, "morning"):
            fire_and_forget(send_subscribe_dm(interaction.user, "morning"), "send_subscribe_dm")
        fire_and_forget(
            asyncio.to_thread(_rec_sub, interaction.user.id, "morning", "subscribe"), "_rec_sub"
        )


class _MorningCitySelectView(BotView):
    """Full city list select — user picks all cities they want at once."""

    def __init__(
        self,
        options: list,
        user_id: int,
        current: set[str],
        parent_view=None,
        parent_interaction=None,
    ):
        super().__init__(timeout=600)
        self._user_id = user_id
        self._current = current
        self._parent_view = parent_view
        self._parent_interaction = parent_interaction
        self._pending_intl: list[str] | None = None
        sel = discord.ui.Select(
            placeholder=_t("morning_city_placeholder"),
            min_values=0,
            max_values=len(options),
            options=options,
        )
        sel.callback = self._on_select
        self.add_item(sel)
        current_intl = set(get_morning_intl(user_id))
        intl_sel = discord.ui.Select(
            placeholder=_t("morning_intl_placeholder"),
            min_values=0,
            max_values=len(INTL_CITIES),
            options=[
                discord.SelectOption(
                    label=c["label_ko"].split(" ", 1)[1],
                    value=c["key"],
                    emoji=c["label_ko"].split(" ", 1)[0],
                    default=c["key"] in current_intl,
                )
                for c in INTL_CITIES
            ],
        )
        intl_sel.callback = self._on_intl_select
        self.add_item(intl_sel)

    async def _on_intl_select(self, interaction: discord.Interaction):
        if not await owner_check(interaction, self._user_id):
            return
        picked = set(interaction.data.get("values", []))
        keys = [c["key"] for c in INTL_CITIES if c["key"] in picked]
        # No briefing row before the first Korean city: keep the pick and save it with that city.
        saved = await asyncio.to_thread(set_morning_intl, self._user_id, keys)
        self._pending_intl = None if saved else keys
        names = "·".join(c["label_ko"].split(" ", 1)[1] for c in INTL_CITIES if c["key"] in picked)
        cur = _t("morning_intl_cur").format(cities=names) if names else _t("morning_intl_none")
        # Stay open: the select stays visible, so a second pick must still work.
        await interaction.response.send_message(f"{_t('morning_intl_done')}\n{cur}", ephemeral=True)

    async def _on_select(self, interaction: discord.Interaction):
        if not await owner_check(interaction, self._user_id):
            return
        selected = set(interaction.data.get("values", []))
        await _apply_city_selection(
            interaction,
            self._user_id,
            self._current,
            selected,
            parent_view=self._parent_view,
            parent_interaction=self._parent_interaction,
        )
        # Stay open until the timeout: the select stays visible, so a second pick must still work.
        self._current = selected
        if self._pending_intl is not None and await asyncio.to_thread(
            set_morning_intl, self._user_id, self._pending_intl
        ):
            self._pending_intl = None
