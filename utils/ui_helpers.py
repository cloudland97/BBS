import asyncio
import datetime
import logging
import re
from collections import OrderedDict

import discord

from utils.i18n import t as _t
from utils.tasks import fire_and_forget

logger = logging.getLogger(__name__)


_HANDLED_IDS: OrderedDict[int, None] = OrderedDict()
_HANDLED_MAX = 512


def mark_handled(interaction_id: int) -> None:
    _HANDLED_IDS[interaction_id] = None
    while len(_HANDLED_IDS) > _HANDLED_MAX:
        _HANDLED_IDS.popitem(last=False)


def is_handled(interaction_id: int) -> bool:
    return interaction_id in _HANDLED_IDS


_AUTO_CUSTOM_ID = re.compile(r"[0-9a-f]{32}")
_GENERIC_CALLBACKS = frozenset({"callback", "cb"})


def _item_label(view, interaction, fallback: str) -> str:
    if type(view) is not BotLayoutView:
        return fallback
    custom_id = (getattr(interaction, "data", None) or {}).get("custom_id")
    for item in view.walk_children():
        if custom_id is not None and getattr(item, "custom_id", None) == custom_id:
            if not _AUTO_CUSTOM_ID.fullmatch(custom_id):
                return "ui:" + custom_id.split(":")[0]
            name = getattr(getattr(item, "callback", None), "__name__", "").strip("_")
            return "ui:" + name if name and name not in _GENERIC_CALLBACKS else fallback
    return fallback


async def _interaction_gate(
    interaction: discord.Interaction, usage_label: str, count_rate: bool = True
) -> bool:
    from utils.guardian import check as guardian_check
    from utils.rate_guard import check_user_rate

    mark_handled(interaction.id)
    if not await guardian_check(interaction):
        return False

    # discord.py routes component interactions here, not through
    # CommandTree.interaction_check, so without this a held-down button could
    # burn the shared global budget without ever earning its own strike.
    if not await check_user_rate(interaction, count=count_rate):
        return False

    try:
        from utils.database import record_command_usage

        fire_and_forget(
            asyncio.to_thread(record_command_usage, interaction.user.id, usage_label[:30]),
            "record_command_usage",
        )
    except Exception as e:
        logger.warning("command usage not recorded: %s %s", type(e).__name__, e)

    return True


def _counts_rate(view, interaction) -> bool:
    custom_id = (getattr(interaction, "data", None) or {}).get("custom_id")
    for item in view.walk_children():
        if custom_id is not None and getattr(item, "custom_id", None) == custom_id:
            return not getattr(item, "rate_free", False)
    return True


async def reply_expired(interaction: discord.Interaction) -> None:
    if interaction.response.is_done():
        return
    try:
        await interaction.response.send_message(_t("panel_expired"), ephemeral=True)
    except Exception as e:
        logger.debug("expired-panel reply failed: %s %s", type(e).__name__, e)


async def send_guard_msg(interaction: discord.Interaction, msg: str, deferred: bool) -> None:
    try:
        if deferred or interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
    except discord.HTTPException as ex:
        if ex.code == 40060:
            try:
                await interaction.followup.send(msg, ephemeral=True)
            except Exception as fe:
                logger.debug("guard followup also failed: %s", fe)
        else:
            logger.warning("guard response failed: %s %s", type(ex).__name__, ex)
    except Exception as ex:
        logger.warning("guard response failed: %s %s", type(ex).__name__, ex)


async def reply_error(interaction: discord.Interaction, e: Exception | None = None):
    if e is not None:
        logger.error(
            "command error (user=%s): %s %s",
            interaction.user.id,
            type(e).__name__,
            e,
        )
    await send_guard_msg(interaction, _t("cmd_error"), deferred=False)


def _disable_all(view) -> None:
    for item in view.walk_children():
        if hasattr(item, "disabled"):
            item.disabled = True


# Ephemeral messages are edited through the sending interaction's webhook token,
# which lives 15 minutes; expire before it so the notice edit still works.
_EDIT_WINDOW = datetime.timedelta(minutes=14)


def _cap_timeout(view) -> None:
    message = view.message
    if message is None or not view.timeout:
        return
    left = (message.created_at + _EDIT_WINDOW - discord.utils.utcnow()).total_seconds()
    view.timeout = max(1.0, min(view.timeout, left))


async def _view_error(view, interaction: discord.Interaction, error: Exception) -> None:
    logger.error(
        "%s error: %s %s", type(view).__name__, type(error).__name__, error, exc_info=error
    )
    await reply_error(interaction)


class BotView(discord.ui.View):
    message = None

    async def on_error(self, interaction: discord.Interaction, error: Exception, item) -> None:
        await _view_error(self, interaction, error)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        label = "ui:" + type(self).__name__.lower().replace("view", "").replace("_", "")
        label = _item_label(self, interaction, label)
        allowed = await _interaction_gate(interaction, label, _counts_rate(self, interaction))
        if allowed:
            _cap_timeout(self)
        return allowed

    async def on_timeout(self) -> None:
        if self.message is None:
            return
        _disable_all(self)
        old = getattr(self.message, "content", "") or ""
        content = f"{old}\n{_t('panel_expired')}" if old else _t("panel_expired")
        try:
            await self.message.edit(content=content[:2000], view=self)
        except (discord.NotFound, discord.HTTPException) as e:
            logger.debug("expiry notice edit failed: %s %s", type(e).__name__, e)


class BotLayoutView(discord.ui.LayoutView):
    message = None

    async def on_error(self, interaction: discord.Interaction, error: Exception, item) -> None:
        await _view_error(self, interaction, error)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        label = "ui:" + type(self).__name__.lower().replace("view", "").replace("_", "")
        label = _item_label(self, interaction, label)
        allowed = await _interaction_gate(interaction, label, _counts_rate(self, interaction))
        if allowed:
            _cap_timeout(self)
        return allowed

    async def on_timeout(self) -> None:
        if self.message is None:
            return
        _disable_all(self)
        try:
            # A page already at the 40-component / 4000-char cap cannot take the notice.
            notice = discord.ui.TextDisplay(_t("panel_expired"))
            containers = [c for c in self.children if isinstance(c, discord.ui.Container)]
            (containers[-1] if containers else self).add_item(notice)
        except ValueError:
            pass
        try:
            await self.message.edit(view=self)
        except (discord.NotFound, discord.HTTPException) as e:
            logger.debug("expiry notice edit failed: %s %s", type(e).__name__, e)


class BotModal(discord.ui.Modal):
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        label = "modal:" + type(self).__name__.lower().replace("modal", "").replace("_", "")
        return await _interaction_gate(interaction, label)


async def owner_check(
    interaction: discord.Interaction,
    owner_id: int,
    *,
    silent: bool = False,
) -> bool:
    if interaction.user.id == owner_id:
        return True
    if not silent:
        await interaction.response.send_message(
            _t("panel_wrong_user"),
            ephemeral=True,
        )
    return False
