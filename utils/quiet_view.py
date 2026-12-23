"""Ephemeral quiet-hours editor opened from the /bbdm panel."""

import asyncio
import logging
import re

import discord

from utils.delivery import clear_quiet_hours, get_quiet_hours, set_quiet_hours
from utils.i18n import t as _t
from utils.subscribe_presenters import describe_quiet
from utils.ui_helpers import BotModal, BotView, owner_check

logger = logging.getLogger(__name__)

_ALL_DAYS = "0123456"
_TIME_RE = re.compile(r"^(\d{1,2}):?(\d{2})$")


def _parse_time(text: str) -> int | None:
    """H:MM, HH:MM or HHMM -> minutes since 00:00, else None."""
    m = _TIME_RE.match(text.strip())
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def quiet_text(uid: int) -> str:
    setting = get_quiet_hours(uid)
    state = (
        _t("quiet_current").format(**describe_quiet(setting)) if setting else _t("quiet_off_state")
    )
    return f"**{_t('quiet_title')}**\n{_t('quiet_desc')}\n{state}"


async def _refresh_panel(view: "QuietHoursView") -> None:
    if view._parent_view is None or view._parent_interaction is None:
        return
    try:
        await view._parent_view.refresh_state()
        await view._parent_interaction.edit_original_response(view=view._parent_view)
    except Exception as e:
        logger.debug("bbdm panel refresh failed: %s %s", type(e).__name__, e)


async def _save(interaction: discord.Interaction, view: "QuietHoursView", start: int, end: int):
    days = "".join(sorted(view._days))
    await asyncio.to_thread(set_quiet_hours, view._uid, start, end, days)
    await interaction.response.send_message(
        _t("quiet_saved").format(**describe_quiet((start, end, days))), ephemeral=True
    )
    await _refresh_panel(view)


class _QuietTimeModal(BotModal):
    def __init__(self, view: "QuietHoursView"):
        super().__init__(title=_t("quiet_modal_title"))
        self._view = view
        setting = get_quiet_hours(view._uid)
        shown = describe_quiet(setting) if setting else {}
        self._start = discord.ui.TextInput(
            label=_t("quiet_start_label"), default=shown.get("start"), min_length=3, max_length=5
        )
        self._end = discord.ui.TextInput(
            label=_t("quiet_end_label"), default=shown.get("end"), min_length=3, max_length=5
        )
        self.add_item(self._start)
        self.add_item(self._end)

    async def on_submit(self, interaction: discord.Interaction):
        start = _parse_time(self._start.value)
        end = _parse_time(self._end.value)
        if start is None or end is None:
            await interaction.response.send_message(_t("quiet_bad_time"), ephemeral=True)
        elif start == end:
            await interaction.response.send_message(_t("quiet_same_time"), ephemeral=True)
        else:
            await _save(interaction, self._view, start, end)


class QuietHoursView(BotView):
    def __init__(self, uid: int, parent_view=None, parent_interaction=None):
        super().__init__(timeout=600)
        self._uid = uid
        self._parent_view = parent_view
        self._parent_interaction = parent_interaction
        setting = get_quiet_hours(uid)
        self._days = set(setting[2] if setting else _ALL_DAYS)
        names = _t("quiet_days").split(",")
        sel = discord.ui.Select(
            placeholder=_t("quiet_days_placeholder"),
            min_values=1,
            max_values=7,
            options=[
                discord.SelectOption(label=names[i], value=str(i), default=str(i) in self._days)
                for i in range(7)
            ],
        )
        sel.callback = self._on_days
        self.add_item(sel)
        time_btn = discord.ui.Button(label=_t("quiet_time_btn"), style=discord.ButtonStyle.primary)
        time_btn.callback = self._on_time
        self.add_item(time_btn)
        off_btn = discord.ui.Button(
            label=_t("quiet_disable_btn"), style=discord.ButtonStyle.secondary
        )
        off_btn.callback = self._on_disable
        self.add_item(off_btn)

    async def _on_days(self, interaction: discord.Interaction):
        if not await owner_check(interaction, self._uid):
            return
        self._days = set(interaction.data.get("values", [])) or set(_ALL_DAYS)
        setting = get_quiet_hours(self._uid)
        if setting:
            await _save(interaction, self, setting[0], setting[1])
        else:
            await interaction.response.defer()

    async def _on_time(self, interaction: discord.Interaction):
        if not await owner_check(interaction, self._uid):
            return
        await interaction.response.send_modal(_QuietTimeModal(self))

    async def _on_disable(self, interaction: discord.Interaction):
        if not await owner_check(interaction, self._uid):
            return
        await asyncio.to_thread(clear_quiet_hours, self._uid)
        await interaction.response.send_message(_t("quiet_disabled"), ephemeral=True)
        await _refresh_panel(self)
