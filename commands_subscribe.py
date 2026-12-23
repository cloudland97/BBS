"""Subscription toggle view and toggle handlers for the bbup panel."""

import asyncio
import logging

import discord

from utils.cards import ACCENT_PANEL
from utils.i18n import t as _t
from utils.ui_helpers import owner_check, BotLayoutView, BotView
from utils.database import record_subscription_event as _rec_sub
from utils.subscribe_presenters import (
    build_subscribe_panel_sections,
    send_subscribe_dm,
)
from utils import CITY_LIST, get_morning_cities
from utils import subscriptions
from utils.subscriptions import REGISTRY, Subscription, unsubscribe_all
from utils.subscriptions import turn_off_subscription as turn_off_subscription
from utils.tasks import fire_and_forget


def _welcome_due(uid: int, source: str) -> bool:
    # Toggles are rate-free and each welcome hits upstream APIs: one welcome per user, category and day.
    from datetime import datetime

    from config import KST
    from utils.db_storage import mark_notification_sent

    return mark_notification_sent("sub_welcome", f"{datetime.now(KST):%Y-%m-%d}:{uid}:{source}")


logger = logging.getLogger(__name__)

_PANEL_ROWS = 4  # one button row per section of build_subscribe_panel_sections
_ROW_CAPACITY = 5  # Discord's limit of buttons in one action row
# Buttons the view adds on its own: morning cities on row 0, PUBG manage on row 3.
_ROW_EXTRAS = {0: 1, 3: 1}


def _check_registry() -> None:
    """Fail at import when a registry entry would break the panel for every user."""
    used: dict[int, int] = dict(_ROW_EXTRAS)
    for sub in REGISTRY:
        if sub.button is None:
            continue
        row = sub.button[2]
        used[row] = used.get(row, 0) + 1
        if sub.turn_on is None and sub.key != "morning":
            raise RuntimeError(f"subscription {sub.key!r} has a button but no turn_on")
    for row, count in used.items():
        if not 0 <= row < _PANEL_ROWS:
            raise RuntimeError(f"subscription panel has no row {row} (rows 0-{_PANEL_ROWS - 1})")
        if count > _ROW_CAPACITY:
            raise RuntimeError(f"subscription panel row {row} holds {count} buttons (max 5)")


_check_registry()


def _reopen_dms(uid: int) -> None:
    """Clear the DM-Forbidden streak so a fresh subscribe skips the weekly retry wait."""
    from utils.delivery import reset_dm_block

    fire_and_forget(asyncio.to_thread(reset_dm_block, uid), "reset_dm_block")


def _snapshot(uid: int) -> dict:
    """Blocking read of every panel state; run via asyncio.to_thread."""
    snap = {sub.key: bool(sub.is_on(uid)) for sub in REGISTRY if sub.button is not None}
    if snap["booth"]:
        from utils.booth_fetch import get_booth_kind

        snap["booth_kind"] = get_booth_kind(uid)
    if snap["spurs"]:
        from utils.db_storage import get_spurs_live_level

        snap["spurs_level"] = get_spurs_live_level(uid)
    snap["sections"] = build_subscribe_panel_sections(uid)
    return snap


def _toggle_off_sync(uid: int, key: str) -> tuple[bool, dict | None]:
    """Probe and, if on, switch off and snapshot in one blocking call."""
    if subscriptions.is_on(uid, key):
        turn_off_subscription(uid, key)
        return True, _snapshot(uid)
    return False, None


class _OptionSelectView(BotView):
    """Ephemeral one-pick option menu opened from the /bbdm panel; saving redraws the panel."""

    def __init__(
        self, uid, values, label_prefix, title_key, setter, parent_view, parent_interaction
    ):
        super().__init__(timeout=600)
        self._uid = uid
        self._label_prefix = label_prefix
        self._title_key = title_key
        self._setter = setter
        self._parent_view = parent_view
        self._parent_interaction = parent_interaction
        self._sel = discord.ui.Select(
            placeholder=_t("sub_opt_placeholder"),
            options=[discord.SelectOption(label=_t(label_prefix + v), value=v) for v in values],
        )
        self._sel.callback = self._on_pick
        self.add_item(self._sel)

    def text(self, value: str, saved: bool = False) -> str:
        """Menu message: bold title carrying the current value, plus the saved note after a pick."""
        for opt in self._sel.options:
            opt.default = opt.value == value
        label = _t(self._label_prefix + value)
        out = f"**{_t(self._title_key).format(value=label)}**"
        return out + "\n" + _t("sub_opt_saved").format(value=label) if saved else out

    async def _on_pick(self, interaction: discord.Interaction):
        if not await owner_check(interaction, self._uid):
            return
        value = interaction.data["values"][0]
        await asyncio.to_thread(self._setter, self._uid, value)
        # Edit this menu in place: one message per option, no stacked confirmations.
        await interaction.response.edit_message(content=self.text(value, saved=True), view=self)
        try:
            await self._parent_view.refresh_state()
            await self._parent_interaction.edit_original_response(view=self._parent_view)
        except Exception as e:
            logger.debug("bbdm panel refresh failed: %s %s", type(e).__name__, e)


# Returned by _await_or_defer when the deferred work failed and the user was told.
_ABORTED = object()


async def _await_or_defer(interaction: discord.Interaction, task: asyncio.Future) -> tuple:
    """Wait up to 2 s for task; on a slow DB defer first. Returns (result, deferred)."""
    try:
        return await asyncio.wait_for(asyncio.shield(task), 2.0), False
    except TimeoutError:
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
        await interaction.response.defer()
        try:
            return await task, True
        except Exception as e:
            logger.error("subscribe panel toggle failed: %s %s", type(e).__name__, e)
            try:
                await interaction.followup.send(_t("cmd_error"), ephemeral=True)
            except (discord.NotFound, discord.HTTPException):
                pass
            return _ABORTED, True


class _SubscribeToggleView(BotLayoutView):
    def __init__(self, user_id: int, snapshot: dict):
        super().__init__(timeout=600)
        self._uid = user_id
        self._snap = snapshot
        self._rebuild()

    @classmethod
    async def create(cls, user_id: int) -> "_SubscribeToggleView":
        return cls(user_id, await asyncio.to_thread(_snapshot, user_id))

    def _is_on(self, key: str) -> bool:
        return bool(self._snap.get(key))

    async def refresh_state(self) -> None:
        """Reload every state in one thread call, then redraw."""
        self._snap = await asyncio.to_thread(_snapshot, self._uid)
        self._rebuild()

    def _rebuild(self):
        """Redraw the whole card: each panel section is followed by its button row."""
        self.clear_items()
        head, *sections = self._snap["sections"]
        rows = [discord.ui.ActionRow() for _ in sections]
        for sub in REGISTRY:
            if sub.button is None:
                continue
            emoji, label_key, row = sub.button
            key = sub.key
            on = self._is_on(key)
            btn = discord.ui.Button(
                label=f"{emoji} {_t(label_key)}",
                style=discord.ButtonStyle.success if on else discord.ButtonStyle.secondary,
                emoji="✅" if on else "❌",
                custom_id=f"sub_{key}",
            )
            btn.callback = self._make_cb(key)
            btn.rate_free = (
                True  # DB toggle + local redraw; the guardian global limit still applies
            )
            rows[row].add_item(btn)
        if self._is_on("morning"):
            # Change cities without switching the briefing off (the toggle clears them).
            city_btn = discord.ui.Button(
                label=_t("sub_btn_morning_cities"), style=discord.ButtonStyle.secondary
            )
            city_btn.callback = self._on_morning_cities
            city_btn.rate_free = True
            rows[0].add_item(city_btn)
        pubg_btn = discord.ui.Button(
            label=f"🎮 {_t('sub_btn_pubg')}",
            style=discord.ButtonStyle.secondary,
        )
        pubg_btn.callback = self._on_pubg
        pubg_btn.rate_free = True
        rows[3].add_item(pubg_btn)
        unsub_btn = discord.ui.Button(
            label=f"🚫 {_t('sub_btn_unsub_all')}",
            style=discord.ButtonStyle.danger,
        )
        unsub_btn.callback = self._on_unsubscribe_all
        unsub_btn.rate_free = True
        quiet_btn = discord.ui.Button(
            label=_t("quiet_btn"),
            style=discord.ButtonStyle.secondary,
        )
        quiet_btn.callback = self._on_quiet
        quiet_btn.rate_free = True
        unsub_row = discord.ui.ActionRow()
        if self._is_on("spurs"):
            level_btn = discord.ui.Button(
                label=_t("sub_btn_spurs_level").format(
                    value=_t(f"spurs_level_{self._snap.get('spurs_level', 'all')}")
                ),
                style=discord.ButtonStyle.secondary,
            )
            level_btn.callback = self._on_spurs_level
            level_btn.rate_free = True
            unsub_row.add_item(level_btn)
        if self._is_on("booth"):
            kind_btn = discord.ui.Button(
                label=_t("sub_btn_booth_kind").format(
                    value=_t(f"booth_kind_{self._snap.get('booth_kind', 'all')}")
                ),
                style=discord.ButtonStyle.secondary,
            )
            kind_btn.callback = self._on_booth_kind
            kind_btn.rate_free = True
            unsub_row.add_item(kind_btn)
        unsub_row.add_item(quiet_btn)
        unsub_row.add_item(unsub_btn)

        container = discord.ui.Container(accent_color=ACCENT_PANEL)
        container.add_item(discord.ui.TextDisplay(head))
        for text, row in zip(sections, rows):
            container.add_item(
                discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small)
            )
            container.add_item(discord.ui.TextDisplay(text))
            container.add_item(row)
        container.add_item(
            discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small)
        )
        container.add_item(unsub_row)
        self.add_item(container)

    async def _on_morning_cities(self, interaction: discord.Interaction):
        if not await owner_check(interaction, self._uid):
            return
        await self._toggle_morning(interaction)

    async def _on_booth_kind(self, interaction: discord.Interaction):
        from utils.booth_fetch import BOOTH_KINDS, set_booth_kind

        await self._open_options(
            interaction,
            "sub_btn_booth_kind",
            BOOTH_KINDS,
            "booth_kind_",
            "booth_kind",
            set_booth_kind,
        )

    async def _on_spurs_level(self, interaction: discord.Interaction):
        from utils.db_storage import SPURS_LIVE_LEVELS, set_spurs_live_level

        await self._open_options(
            interaction,
            "sub_btn_spurs_level",
            SPURS_LIVE_LEVELS,
            "spurs_level_",
            "spurs_level",
            set_spurs_live_level,
        )

    async def _open_options(self, interaction, title_key, values, label_prefix, snap_key, setter):
        if not await owner_check(interaction, self._uid):
            return
        current = self._snap.get(snap_key, "all")
        view = _OptionSelectView(
            self._uid, values, label_prefix, title_key, setter, self, interaction
        )
        # Plain defer keeps edit_original_response pointed at this panel (see the morning selector).
        await interaction.response.defer()
        view.message = await interaction.followup.send(
            view.text(current), view=view, ephemeral=True
        )

    async def _on_quiet(self, interaction: discord.Interaction):
        if not await owner_check(interaction, self._uid):
            return
        from utils.quiet_view import QuietHoursView, quiet_text

        view = QuietHoursView(self._uid, parent_view=self, parent_interaction=interaction)
        # Plain defer keeps edit_original_response pointed at this panel (see the morning selector).
        await interaction.response.defer()
        view.message = await interaction.followup.send(
            quiet_text(self._uid), view=view, ephemeral=True
        )

    async def _on_unsubscribe_all(self, interaction: discord.Interaction):
        if not await owner_check(interaction, self._uid):
            return
        await interaction.response.defer(ephemeral=True)
        uid = self._uid
        active = await asyncio.to_thread(unsubscribe_all, uid)
        for source in active:
            fire_and_forget(asyncio.to_thread(_rec_sub, uid, source, "unsubscribe"), "_rec_sub")
        await self.refresh_state()
        await interaction.edit_original_response(view=self)
        await interaction.followup.send(_t("sub_all_removed"), ephemeral=True)

    async def _on_pubg(self, interaction: discord.Interaction):
        if not await owner_check(interaction, self._uid):
            return
        try:
            await interaction.response.defer(thinking=True, ephemeral=True)
        except (discord.NotFound, discord.HTTPException):
            return
        from utils.pubg import get_pubg_subscriptions

        try:
            # Probe only; the manage card loads the list again when it builds.
            get_pubg_subscriptions(self._uid)
        except Exception as e:
            # An empty panel would read as "no subscriptions" and invite a
            # duplicate registration.
            logger.warning(
                "pubg manage: subscription load failed for %s: %s %s",
                self._uid,
                type(e).__name__,
                e,
            )
            await interaction.followup.send(_t("cmd_error"), ephemeral=True)
            return
        from commands_pubg import _PubgManageView

        view = _PubgManageView(self._uid, self)
        # wait=True returns the sent message, which is what lets the view push a
        # rebuilt card after an add or a remove instead of going stale.
        view.message = await interaction.followup.send(view=view, ephemeral=True, wait=True)

    async def _turn_on(self, interaction: discord.Interaction, sub: Subscription) -> None:
        uid = self._uid

        def _write() -> bool:
            sub.turn_on(uid)
            return _welcome_due(uid, sub.source)

        welcome = await asyncio.to_thread(_write)
        fire_and_forget(asyncio.to_thread(_rec_sub, uid, sub.source, "subscribe"), "_rec_sub")
        _reopen_dms(uid)
        # Reached only when the category was off; _welcome_due caps repeats per day.
        if welcome:
            fire_and_forget(send_subscribe_dm(interaction.user, sub.source), "send_subscribe_dm")

    async def _toggle_morning(self, interaction: discord.Interaction) -> bool:
        """Open the city selector; True because it answers the interaction itself."""
        uid = self._uid
        already = set(await asyncio.to_thread(get_morning_cities, uid) or [])
        options = [
            discord.SelectOption(label=name, value=name, default=(name in already))
            for name, *_ in CITY_LIST
        ]
        from commands_morning import _MorningCitySelectView

        # Without thinking=True the defer is a message update, so edit_original_response
        # still targets this panel and the city selector can refresh it.
        view = _MorningCitySelectView(
            options, uid, already, parent_view=self, parent_interaction=interaction
        )
        title = _t("morning_city_select_title")
        hint = _t("morning_city_select_hint")
        intl = _t("morning_city_intl_auto")
        await interaction.response.defer()
        view.message = await interaction.followup.send(
            f"**{title}**\n{hint}\n{intl}",
            view=view,
            ephemeral=True,
        )
        return True

    async def _apply_toggle(self, interaction: discord.Interaction, key: str) -> bool:
        """DB side of one toggle; True means the handler already answered, so skip the panel edit."""
        was_on, snap = await asyncio.to_thread(_toggle_off_sync, self._uid, key)
        if was_on:
            self._snap = snap
            return False
        sub = subscriptions.get(key)
        if sub.turn_on is None:
            return await self._toggle_morning(interaction)
        await self._turn_on(interaction, sub)
        self._snap = await asyncio.to_thread(_snapshot, self._uid)
        return False

    async def _redraw(self, interaction: discord.Interaction, deferred: bool) -> None:
        self._rebuild()
        # One edit carries the whole redrawn card (rapid clicks drop while it is in flight).
        if deferred:
            await interaction.edit_original_response(view=self)
        else:
            await interaction.response.edit_message(view=self)

    def _make_cb(self, key: str):
        async def cb(interaction: discord.Interaction):
            if not await owner_check(interaction, self._uid):
                return
            task = asyncio.ensure_future(self._apply_toggle(interaction, key))
            deferred = False
            if key == "morning":
                # The city selector answers the interaction itself, so it cannot be deferred here.
                skip_edit = await task
            else:
                skip_edit, deferred = await _await_or_defer(interaction, task)
            if skip_edit:
                return
            await self._redraw(interaction, deferred)

        return cb
