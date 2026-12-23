"""Mute reaction on alert DMs: the recipient taps the bell-with-slash to turn that subscription off."""

import asyncio
import logging

import discord

from utils.database import get_db
from utils.delivery import MUTE_EMOJI
from utils.i18n import t as _t

logger = logging.getLogger(__name__)

# Message ids already told they are past the mute window; reset on restart.
_expired_answered: set[int] = set()


def _mute_sync(message_id: int, uid: int) -> tuple[str, bool] | str | None:
    """(source, was_on) for an alert DM sent to uid; "missing" when no row exists; else None."""
    from utils.subscriptions import turn_off_subscription

    with get_db() as conn:
        row = conn.execute(
            "SELECT user_id, source FROM dm_alert_messages WHERE message_id = ?", (message_id,)
        ).fetchone()
    if row is None:
        return "missing"
    if row["user_id"] != uid:
        return None
    return row["source"], turn_off_subscription(uid, row["source"])


async def handle_mute_reaction(bot, payload) -> None:
    """Raw-reaction listener body; swallows every error."""
    try:
        if (
            payload.guild_id is not None
            or payload.user_id == bot.user.id
            or str(payload.emoji) != MUTE_EMOJI
        ):
            return
        result = await asyncio.to_thread(_mute_sync, payload.message_id, payload.user_id)
        if result is None:
            return
        if result == "missing":
            # The bot reacts only after the row is stored, so its own reaction marks a pruned alert.
            if payload.message_id in _expired_answered:
                return
            # Claimed before the fetch so a quick re-react cannot answer twice.
            _expired_answered.add(payload.message_id)
            channel = bot.get_partial_messageable(payload.channel_id)
            message = await channel.fetch_message(payload.message_id)
            if message.author.id != bot.user.id or not any(
                r.me and str(r.emoji) == MUTE_EMOJI for r in message.reactions
            ):
                _expired_answered.discard(payload.message_id)
                return
            await channel.send(_t("dm_mute_expired"))
            return
        source, was_on = result
        channel = bot.get_partial_messageable(payload.channel_id)
        key = "dm_mute_done" if was_on else "dm_mute_already"
        # Button labels can carry a trailing arrow ("PUBG →"); the reply wants the bare name.
        name = _t(f"sub_btn_{source}").removesuffix("→").strip()
        await channel.send(_t(key).format(name=name))
        logger.info("mute reaction uid=%s source=%s was_on=%s", payload.user_id, source, was_on)
    except discord.HTTPException as e:
        logger.warning("mute reaction failed: %s %s", type(e).__name__, e)
    except Exception as e:
        logger.exception("mute reaction failed: %s %s", type(e).__name__, e)
