import asyncio
import logging

import discord

from utils.cards import ACCENT_PANEL
from utils.i18n import t as _t
from utils.ui_helpers import owner_check, BotLayoutView, BotView, reply_error, send_guard_msg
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


def _welcome_key(uid: int, source: str) -> str:
    from datetime import datetime

    from config import KST

    return f"{datetime.now(KST):%Y-%m-%d}:{uid}:{source}"


def _welcome_due(uid: int, source: str) -> bool:
    from utils.db_storage import mark_notification_sent

    return mark_notification_sent("sub_welcome", _welcome_key(uid, source))


async def send_welcome(interaction: discord.Interaction, source: str) -> None:
    """Call once the interaction is answered or has failed, so the notice cannot take its answer."""
    if not await asyncio.to_thread(_welcome_due, interaction.user.id, source):
        return
    if await send_subscribe_dm(interaction.user, source):
        return
    from utils.db_storage import clear_notification_sent

    # Cleared so that turning it on again the same day checks the DM again.
    key = _welcome_key(interaction.user.id, source)
    await asyncio.to_thread(clear_notification_sent, "sub_welcome", key)
    await send_guard_msg(interaction, _t("sub_dm_closed"), deferred=False)


logger = logging.getLogger(__name__)

_PANEL_ROWS = 4
_ROW_CAPACITY = 5
_ROW_EXTRAS = {0: 1, 3: 1}


def _check_registry() -> frozenset[int]:
    """Return the sections too full for one row; their parented buttons go to a second row."""
    main: dict[int, int] = dict(_ROW_EXTRAS)
    parented: dict[int, int] = {}
    for sub in REGISTRY:
        if sub.button is None:
            continue
        row = sub.button[2]
        used = parented if sub.parent else main
        used[row] = used.get(row, 0) + 1
        if sub.turn_on is None and sub.key != "morning":
            raise RuntimeError(f"subscription {sub.key!r} has a button but no turn_on")
    split = set()
    for row in main.keys() | parented.keys():
        if not 0 <= row < _PANEL_ROWS:
            raise RuntimeError(f"subscription panel has no row {row} (rows 0-{_PANEL_ROWS - 1})")
        counts = [main.get(row, 0), parented.get(row, 0)]
        if sum(counts) > _ROW_CAPACITY:
            split.add(row)
        if max(counts) > _ROW_CAPACITY:
            raise RuntimeError(f"subscription panel row {row} holds {max(counts)} buttons (max 5)")
    return frozenset(split)


_SPLIT_ROWS = _check_registry()


def _reopen_dms(uid: int) -> None:
    from utils.delivery import reset_dm_block

    fire_and_forget(asyncio.to_thread(reset_dm_block, uid), "reset_dm_block")


def _snapshot(uid: int) -> dict:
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
    if subscriptions.is_on(uid, key):
        turn_off_subscription(uid, key)
        return True, _snapshot(uid)
    return False, None


class _OptionSelectView(BotView):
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
        for opt in self._sel.options:
            opt.default = opt.value == value
        label = _t(self._label_prefix + value)
        out = f"**{_t(self._title_key).format(value=label)}**"
        return out + "\n" + _t("sub_opt_saved") if saved else out

    async def _on_pick(self, interaction: discord.Interaction):
        if not await owner_check(interaction, self._uid):
            return
        value = interaction.data["values"][0]
        await asyncio.to_thread(self._setter, self._uid, value)
        await interaction.response.edit_message(content=self.text(value, saved=True), view=self)
        try:
            await self._parent_view.refresh_state()
            await self._parent_interaction.edit_original_response(view=self._parent_view)
        except Exception as e:
            logger.debug("bbdm panel refresh failed: %s %s", type(e).__name__, e)


async def _await_or_defer(interaction: discord.Interaction, task: asyncio.Future) -> tuple:
    try:
        return await asyncio.wait_for(asyncio.shield(task), 2.0), False
    except TimeoutError:
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
        await interaction.response.defer()
        return await task, True


class _SubscribeToggleView(BotLayoutView):
    def __init__(self, user_id: int, snapshot: dict):
        super().__init__(timeout=600)
        self._uid = user_id
        self._snap = snapshot
        self._buttons: dict[str, discord.ui.Button] = {}
        self._rebuild()

    async def on_error(self, interaction: discord.Interaction, error: Exception, item) -> None:
        logger.error("subscribe panel error: %s %s", type(error).__name__, error, exc_info=error)
        await reply_error(interaction)

    @classmethod
    async def create(cls, user_id: int) -> "_SubscribeToggleView":
        return cls(user_id, await asyncio.to_thread(_snapshot, user_id))

    def _is_on(self, key: str) -> bool:
        return bool(self._snap.get(key))

    async def refresh_state(self) -> None:
        self._snap = await asyncio.to_thread(_snapshot, self._uid)
        self._rebuild()

    def _button(self, key: str, callback, label: str, style, emoji: str | None = None):
        # Reused across rebuilds: Discord routes clicks to the old button objects until the
        # panel edit returns, and discord.py drops a click on a button that left the view.
        btn = self._buttons.get(key)
        if btn is None:
            btn = self._buttons[key] = discord.ui.Button(custom_id=f"sub_{key}")
            btn.callback = callback
            btn.rate_free = True
        btn.label, btn.style, btn.emoji = label, style, emoji
        return btn

    def _rebuild(self):
        self.clear_items()
        head, *sections = self._snap["sections"]
        rows = [discord.ui.ActionRow() for _ in sections]
        second_rows = {row: discord.ui.ActionRow() for row in _SPLIT_ROWS}
        grey = discord.ButtonStyle.secondary
        for sub in REGISTRY:
            if sub.button is None or (sub.parent and not self._is_on(sub.parent)):
                continue
            emoji, label_key, row = sub.button
            key = sub.key
            on = self._is_on(key)
            btn = self._button(
                key,
                self._make_cb(key),
                f"{emoji} {_t(label_key)}",
                discord.ButtonStyle.success if on else grey,
                "✅" if on else "❌",
            )
            target = second_rows.get(row, rows[row]) if sub.parent else rows[row]
            target.add_item(btn)
        if self._is_on("morning"):
            rows[0].add_item(
                self._button("cities", self._on_morning_cities, _t("sub_btn_morning_cities"), grey)
            )
        rows[3].add_item(self._button("pubg", self._on_pubg, f"🎮 {_t('sub_btn_pubg')}", grey))
        unsub_row = discord.ui.ActionRow()
        if self._is_on("spurs"):
            level = _t(f"spurs_level_{self._snap.get('spurs_level', 'all')}")
            label = _t("sub_btn_spurs_level").format(value=level)
            unsub_row.add_item(self._button("spurs_level", self._on_spurs_level, label, grey))
        if self._is_on("booth"):
            kind = _t(f"booth_kind_{self._snap.get('booth_kind', 'all')}")
            label = _t("sub_btn_booth_kind").format(value=kind)
            unsub_row.add_item(self._button("booth_kind", self._on_booth_kind, label, grey))
        unsub_row.add_item(self._button("quiet", self._on_quiet, _t("quiet_btn"), grey))
        unsub_row.add_item(
            self._button(
                "unsub_all",
                self._on_unsubscribe_all,
                f"🚫 {_t('sub_btn_unsub_all')}",
                discord.ButtonStyle.danger,
            )
        )

        container = discord.ui.Container(accent_color=ACCENT_PANEL)
        container.add_item(discord.ui.TextDisplay(head))
        for idx, (text, row) in enumerate(zip(sections, rows)):
            container.add_item(
                discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small)
            )
            container.add_item(discord.ui.TextDisplay(text))
            container.add_item(row)
            if idx in second_rows and second_rows[idx].children:
                container.add_item(second_rows[idx])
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
        await interaction.response.defer()
        view.message = await interaction.followup.send(
            view.text(current), view=view, ephemeral=True
        )

    async def _on_quiet(self, interaction: discord.Interaction):
        if not await owner_check(interaction, self._uid):
            return
        from utils.quiet_view import QuietHoursView, quiet_text

        view = QuietHoursView(self._uid, parent_view=self, parent_interaction=interaction)
        await interaction.response.defer()
        view.message = await interaction.followup.send(
            quiet_text(self._uid), view=view, ephemeral=True
        )

    async def _on_unsubscribe_all(self, interaction: discord.Interaction):
        if not await owner_check(interaction, self._uid):
            return
        await interaction.response.defer(ephemeral=True)
        uid = self._uid
        off, left = await asyncio.to_thread(unsubscribe_all, uid)
        for source in off:
            fire_and_forget(asyncio.to_thread(_rec_sub, uid, source, "unsubscribe"), "_rec_sub")
        if left:
            logger.error("unsubscribe all left subscriptions on: %s", ", ".join(left))
            names = ", ".join(_t(f"sub_btn_{key}").removesuffix("→").strip() for key in left)
            text = _t("sub_all_partial").format(names=names)
        else:
            text = _t("sub_all_removed")
        await interaction.followup.send(text, ephemeral=True)
        await self.refresh_state()
        await interaction.edit_original_response(view=self)

    async def _on_pubg(self, interaction: discord.Interaction):
        if not await owner_check(interaction, self._uid):
            return
        try:
            await interaction.response.defer(thinking=True, ephemeral=True)
        except (discord.NotFound, discord.HTTPException):
            return
        from utils.pubg import get_pubg_subscriptions

        try:
            get_pubg_subscriptions(self._uid)
        except Exception as e:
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
        view.message = await interaction.followup.send(view=view, ephemeral=True, wait=True)

    async def _turn_on(self, sub: Subscription) -> None:
        uid = self._uid
        await asyncio.to_thread(sub.turn_on, uid)
        fire_and_forget(asyncio.to_thread(_rec_sub, uid, sub.source, "subscribe"), "_rec_sub")
        _reopen_dms(uid)

    async def _toggle_morning(self, interaction: discord.Interaction) -> None:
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
            options, uid, parent_view=self, parent_interaction=interaction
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

    async def _apply_toggle(
        self, interaction: discord.Interaction, key: str, answered: asyncio.Event
    ) -> bool:
        """Return whether the panel needs a redraw."""
        was_on, snap = await asyncio.to_thread(_toggle_off_sync, self._uid, key)
        if was_on:
            self._snap = snap
            return True
        sub = subscriptions.get(key)
        if sub.turn_on is None:
            await self._toggle_morning(interaction)
            return False
        await self._turn_on(sub)

        async def _welcome() -> None:
            await answered.wait()
            await send_welcome(interaction, sub.source)

        # Scheduled as soon as the write lands, so a failing snapshot or reply cannot lose it.
        fire_and_forget(_welcome(), "send_welcome")
        self._snap = await asyncio.to_thread(_snapshot, self._uid)
        return True

    async def _redraw(self, interaction: discord.Interaction, deferred: bool) -> None:
        self._rebuild()
        if deferred:
            await interaction.edit_original_response(view=self)
        else:
            await interaction.response.edit_message(view=self)

    def _make_cb(self, key: str):
        async def cb(interaction: discord.Interaction):
            if not await owner_check(interaction, self._uid):
                return
            answered = asyncio.Event()
            task = asyncio.ensure_future(self._apply_toggle(interaction, key, answered))
            deferred = False
            try:
                if key == "morning":
                    redraw = await task
                else:
                    redraw, deferred = await _await_or_defer(interaction, task)
                if redraw:
                    await self._redraw(interaction, deferred)
            finally:
                answered.set()

        return cb
