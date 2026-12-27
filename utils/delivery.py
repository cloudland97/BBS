import asyncio
import hashlib
import html
import io
import json
import logging
import os
import time
import uuid
from collections.abc import Callable
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

import aiohttp
import discord

from config import KST
from utils import tg_notify
from utils.database import get_db
from utils.i18n import t as _t

if TYPE_CHECKING:
    from utils.cards import Card

logger = logging.getLogger(__name__)


def _is_transient(e: Exception) -> bool:
    if isinstance(e, discord.HTTPException):
        return e.status >= 500
    return isinstance(e, (aiohttp.ClientError, OSError))


# Names the alert, so a resend from a later tick gets the same nonce while the content is unchanged.
# Unset, each send_dms call is its own alert: live events send the same text twice on purpose
# (two cancelled goals).
resend_id: ContextVar[str | None] = ContextVar("resend_id", default=None)

_DM_CONCURRENCY = 15
_DM_MAX_ATTEMPTS = 3
# send_dms returns when its slowest user is done, so every retry delays everyone's next alert.
# discord.py has already retried a part that fails this slowly. It is also far below Discord's
# nonce memory ("the past few minutes"), past which a retry could post twice.
_NONCE_SAFE_S = 20
_DM_BUDGET_S = 60
MUTE_EMOJI = "\U0001f515"

_dm_cache: dict[str, int] | None = None


def _ensure_dm_cache() -> dict[str, int]:
    global _dm_cache
    if _dm_cache is None:
        with get_db() as conn:
            rows = conn.execute("SELECT user_id, channel_id FROM dm_channels").fetchall()
        _dm_cache = {str(row["user_id"]): row["channel_id"] for row in rows}
        logger.debug("dm_cache loaded: %d entries", len(_dm_cache))
    return _dm_cache


def _sync_upsert(uid: int, channel_id: int) -> None:
    with get_db() as conn:
        conn.execute(
            "INSERT INTO dm_channels (user_id, channel_id) VALUES (?, ?)"
            " ON CONFLICT(user_id) DO UPDATE SET channel_id = excluded.channel_id",
            (uid, channel_id),
        )
    if _dm_cache is not None:
        _dm_cache[str(uid)] = channel_id


def _sync_delete(uid: int) -> None:
    with get_db() as conn:
        conn.execute("DELETE FROM dm_channels WHERE user_id = ?", (uid,))
    if _dm_cache is not None:
        _dm_cache.pop(str(uid), None)


_quiet_cache: dict[int, tuple[int, int, str]] | None = None


def _now_kst() -> datetime:
    return datetime.now(KST)


def is_quiet(setting: tuple[int, int, str] | None, now_kst: datetime) -> bool:
    if setting is None:
        return False
    start, end, days = setting
    minute = now_kst.hour * 60 + now_kst.minute
    today = now_kst.weekday()
    if start < end:
        return str(today) in days and start <= minute < end
    return (str(today) in days and minute >= start) or (
        str((today - 1) % 7) in days and minute < end
    )


def _ensure_quiet_cache() -> dict[int, tuple[int, int, str]]:
    global _quiet_cache
    if _quiet_cache is None:
        with get_db() as conn:
            rows = conn.execute(
                "SELECT user_id, start_min, end_min, days FROM user_quiet_hours"
            ).fetchall()
        _quiet_cache = {r["user_id"]: (r["start_min"], r["end_min"], r["days"]) for r in rows}
    return _quiet_cache


def get_quiet_hours(uid: int) -> tuple[int, int, str] | None:
    return _ensure_quiet_cache().get(uid)


def set_quiet_hours(uid: int, start_min: int, end_min: int, days: str) -> None:
    cache = _ensure_quiet_cache()
    with get_db() as conn:
        conn.execute(
            "INSERT INTO user_quiet_hours (user_id, start_min, end_min, days) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(user_id) DO UPDATE SET start_min = excluded.start_min,"
            " end_min = excluded.end_min, days = excluded.days",
            (uid, start_min, end_min, days),
        )
    cache[uid] = (start_min, end_min, days)


def clear_quiet_hours(uid: int) -> None:
    cache = _ensure_quiet_cache()
    with get_db() as conn:
        conn.execute("DELETE FROM user_quiet_hours WHERE user_id = ?", (uid,))
    cache.pop(uid, None)


_DM_FORBIDDEN_LIMIT = 5

_DM_RETRY_AFTER_SEC = 7 * 24 * 3600

_forbidden_cache: dict[int, tuple[int, datetime]] | None = None
_FORBIDDEN_RELOAD_S = 60.0
_forbidden_retry_at = 0.0


def _parse_sqlite_utc(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def _ensure_forbidden_cache() -> dict[int, tuple[int, datetime]]:
    global _forbidden_cache, _forbidden_retry_at
    if _forbidden_cache is None:
        if time.monotonic() < _forbidden_retry_at:
            return {}
        loaded: dict[int, tuple[int, datetime]] = {}
        try:
            with get_db() as conn:
                rows = conn.execute(
                    "SELECT user_id, forbidden_count, updated_at FROM dm_failures"
                ).fetchall()
            for row in rows:
                try:
                    stamp = _parse_sqlite_utc(row["updated_at"])
                except (TypeError, ValueError):
                    stamp = datetime.now(timezone.utc) - timedelta(seconds=_DM_RETRY_AFTER_SEC)
                loaded[row["user_id"]] = (row["forbidden_count"], stamp)
        except Exception as e:
            logger.warning("dm_failures load failed: %s %s", type(e).__name__, e)
            _forbidden_retry_at = time.monotonic() + _FORBIDDEN_RELOAD_S
            return {}
        _forbidden_cache = loaded
    return _forbidden_cache


def _is_dm_blocked(uid: int) -> bool:
    entry = _ensure_forbidden_cache().get(uid)
    if entry is None:
        return False
    count, last_failure = entry
    if count < _DM_FORBIDDEN_LIMIT:
        return False
    return (datetime.now(timezone.utc) - last_failure).total_seconds() < _DM_RETRY_AFTER_SEC


def _sync_record_forbidden(uid: int) -> int:
    cache = _ensure_forbidden_cache()
    entry = cache.get(uid)
    count = (entry[0] if entry else 0) + 1
    stamp = datetime.now(timezone.utc)
    cache[uid] = (count, stamp)
    with get_db() as conn:
        conn.execute(
            "INSERT INTO dm_failures (user_id, forbidden_count) VALUES (?, 1)"
            " ON CONFLICT(user_id) DO UPDATE SET"
            "  forbidden_count = dm_failures.forbidden_count + 1,"
            "  updated_at = datetime('now')",
            (uid,),
        )
        row = conn.execute(
            "SELECT forbidden_count, updated_at FROM dm_failures WHERE user_id = ?",
            (uid,),
        ).fetchone()
    if row is not None:
        count = row["forbidden_count"]
        try:
            stamp = _parse_sqlite_utc(row["updated_at"])
        except (TypeError, ValueError):
            pass
        cache[uid] = (count, stamp)
    return count


def _sync_clear_forbidden(uid: int) -> None:
    cache = _ensure_forbidden_cache()
    cache.pop(uid, None)
    with get_db() as conn:
        conn.execute("DELETE FROM dm_failures WHERE user_id = ?", (uid,))


def _may_have_streak(uid: int) -> bool:
    return _ensure_forbidden_cache().get(uid) is not None or _forbidden_cache is None


def reset_dm_block(uid: int) -> None:
    if not _may_have_streak(uid):
        return
    try:
        _sync_clear_forbidden(uid)
    except Exception as e:
        logger.warning("dm block reset failed for %s: %s %s", uid, type(e).__name__, e)


async def _note_dm_success(uid: int) -> None:
    if not _may_have_streak(uid):
        return
    try:
        await asyncio.to_thread(_sync_clear_forbidden, uid)
    except Exception as e:
        logger.warning("dm streak clear failed for %s: %s %s", uid, type(e).__name__, e)


async def _note_dm_forbidden(uid: int, label: str) -> None:
    count = await asyncio.to_thread(_sync_record_forbidden, uid)
    if count == _DM_FORBIDDEN_LIMIT:
        logger.warning(
            "%s DM giving up on uid=%s after %d consecutive Forbidden responses "
            "(subscription kept; one successful DM re-enables it)",
            label,
            uid,
            count,
        )


def split_message(msg: str, limit: int = 1900) -> list:
    if len(msg) <= limit:
        return [msg]
    chunks = []
    current = []
    current_len = 0
    in_code = False
    for line in msg.split("\n"):
        line_len = len(line) + 1
        if current_len + line_len > limit - 4 and current:
            if in_code:
                current.append("```")
                chunks.append("\n".join(current))
                current = ["```"]
                current_len = 4
            else:
                chunks.append("\n".join(current))
                current, current_len = [], 0
        if line.startswith("```"):
            in_code = not in_code
        if line_len > limit - (8 if in_code else 0):
            if in_code:
                seg_size = max(1, limit - len("```\n\n```"))
                for i in range(0, len(line), seg_size):
                    chunks.append("```\n" + line[i : i + seg_size] + "\n```")
            else:
                for i in range(0, len(line), limit - 1):
                    chunks.append(line[i : i + limit - 1])
            continue
        current.append(line)
        current_len += line_len
    if current:
        chunks.append("\n".join(current))
    return chunks


async def _create_dm_channel(bot: discord.Client, uid: int) -> discord.abc.Messageable:
    user = bot.get_user(uid) or await bot.fetch_user(uid)
    channel = await user.create_dm()
    await asyncio.to_thread(_sync_upsert, uid, channel.id)
    return channel


async def _resolve_dm_channel(
    bot: discord.Client, uid: int, dm_cache: dict[str, int]
) -> discord.abc.Messageable:
    cid = dm_cache.get(str(uid))
    if cid is not None:
        return bot.get_channel(cid) or bot.get_partial_messageable(
            cid, type=discord.ChannelType.private
        )
    return await _create_dm_channel(bot, uid)


async def _send_recovering(bot: discord.Client, uid: int, channel, push):
    try:
        return await push(channel)
    except discord.NotFound:
        await asyncio.to_thread(_sync_delete, uid)
        return await push(await _create_dm_channel(bot, uid))


_FANOUT_DIR = Path(__file__).resolve().parent.parent / "logs" / "fanout_inflight"


_MARKER_WRITE_INTERVAL_S = 2.0


def _write_fanout_marker(path: Path, state: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        os.replace(tmp, path)  # noqa: TID251
    except Exception as e:
        logger.warning("fanout marker write failed: %s %s", type(e).__name__, e)


async def report_interrupted_fanouts() -> int:
    if not _FANOUT_DIR.is_dir():
        return 0
    reported = 0
    for path in sorted(_FANOUT_DIR.glob("*.json")):
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning("fanout marker unreadable (%s): %s %s", path.name, type(e).__name__, e)
            state = {}
        try:
            started = (
                datetime.fromisoformat(state["started_at"])
                .astimezone(KST)
                .strftime("%Y-%m-%d %H:%M KST")
            )
        except Exception:
            started = "?"
        label, done, total = (state.get(k, "?") for k in ("label", "done", "total"))
        logger.warning("DM fan-out interrupted: %s %s/%s (started %s)", label, done, total, started)
        text = _t("tg_fanout_interrupted").format(
            label=html.escape(str(label)), done=done, total=total, started=started
        )
        if not await tg_notify._send(text):
            continue
        try:
            path.unlink()
        except OSError as e:
            logger.warning("fanout marker delete failed (%s): %s", path.name, e)
        reported += 1
    return reported


def _sync_record_alert_messages(rows: list[tuple[int, int, str]]) -> None:
    with get_db() as conn:
        conn.executemany(
            "INSERT OR REPLACE INTO dm_alert_messages (message_id, user_id, source) VALUES (?, ?, ?)",
            rows,
        )


async def _add_mute_reaction(message: "discord.Message", uid: int, source: str) -> None:
    try:
        await message.add_reaction(MUTE_EMOJI)
    except Exception as e:
        logger.warning("mute reaction failed (uid=%s %s): %s %s", uid, source, type(e).__name__, e)


def _count_gather_errors(results: list, label: str, failed_types: list[str]) -> None:
    for r in results:
        if isinstance(r, BaseException):
            logger.warning("%s DM sender raised: %s", label, type(r).__name__)
            failed_types.append(type(r).__name__)


async def send_dms(
    bot: discord.Client,
    uids: list[int],
    msg: "str | Card",
    label: str,
    source: str | None = None,
) -> int:
    """DM each uid concurrently, retrying 429, 5xx and network errors.
    source adds the mute reaction to the last part.
    Returns the number of uids delivered to; per-user failures are swallowed ("no raise" != "delivered").
    """
    if not uids:
        return 0
    from utils.cards import Card, card_messages

    if isinstance(msg, Card):
        parts = [lambda kwargs=kwargs: ((), kwargs) for kwargs in card_messages(msg)]
    else:
        parts = [lambda c=c: ((c,), {}) for c in split_message(msg)]
    return await _fan_out(bot, uids, parts, label, source, repr(msg).encode())


async def send_dms_file(
    bot: discord.Client, uids: list[int], filename: str, file_bytes: bytes, label: str
) -> int:
    if not uids:
        return 0

    def _part():
        return (), {"file": discord.File(io.BytesIO(file_bytes), filename=filename)}

    return await _fan_out(bot, uids, [_part], label, None, filename.encode() + file_bytes)


def _alert_digest(label: str, content: bytes) -> str:
    # The whole message, not the single part: two alerts may share a headline and differ in links.
    name = resend_id.get() or uuid.uuid4().hex
    return hashlib.sha256(f"{name}\n{label}\n".encode() + content).hexdigest()


def _part_nonce(digest: str, uid: int, idx: int) -> str:
    """Discord accepts at most 25 characters and matches per author, so the uid must be in it."""
    return hashlib.sha256(f"{digest}:{uid}:{idx}".encode()).hexdigest()[:24]


async def _fan_out(
    bot: discord.Client,
    uids: list[int],
    parts: list[Callable[[], tuple[tuple, dict]]],
    label: str,
    source: str | None,
    content: bytes,
) -> int:
    fan_out_since = time.monotonic()
    digest = _alert_digest(label, content)
    dm_cache = _ensure_dm_cache()
    _ensure_forbidden_cache()
    quiet = _ensure_quiet_cache()
    sem = asyncio.Semaphore(_DM_CONCURRENCY)
    delivered = 0
    failed_types: list[str] = []
    to_mark: list[tuple["discord.Message", int]] = []
    marker = _FANOUT_DIR / f"{os.getpid()}-{uuid.uuid4().hex[:12]}.json"
    marker_state = {
        "label": label,
        "total": len(uids),
        "done": 0,
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }

    async def _send_one(uid: int) -> None:
        if _is_dm_blocked(uid):
            logger.debug("%s DM skipped (uid=%s): Forbidden limit reached", label, uid)
            return
        sent = 0
        failures = 0
        user_since: float | None = None
        part_since: float | None = None
        last_message = None

        def _count_delivered() -> None:
            nonlocal delivered, last_marker_write
            delivered += 1
            marker_state["done"] = delivered
            now = time.monotonic()
            if now - last_marker_write >= _MARKER_WRITE_INTERVAL_S:
                last_marker_write = now
                _write_fanout_marker(marker, marker_state)
            if source and last_message is not None:
                to_mark.append((last_message, uid))

        def _failed(e: Exception) -> None:
            if not sent:
                logger.warning("%s DM failed (%s): %s %s", label, uid, type(e).__name__, e)
                return
            # The main message landed; counting this uid as failed would resend it.
            logger.warning(
                "%s DM partial (%s): %d/%d parts, then %s %s",
                label,
                uid,
                sent,
                len(parts),
                type(e).__name__,
                e,
            )
            _count_delivered()

        def _retry_wait(e: Exception, status: int | None) -> int | None:
            if failures >= _DM_MAX_ATTEMPTS:
                return None
            now = time.monotonic()
            if status == 429:
                wait = failures * 10
            elif _is_transient(e):
                wait = failures * 3 - 1
                if part_since is not None and now + wait - part_since >= _NONCE_SAFE_S:
                    return None
            else:
                return None
            return wait if now + wait - user_since < _DM_BUDGET_S else None

        while True:
            async with sem:
                if user_since is None:
                    user_since = time.monotonic()
                extra = {"silent": True} if is_quiet(quiet.get(uid), _now_kst()) else {}
                try:
                    channel = await _resolve_dm_channel(bot, uid, dm_cache)

                    async def _push(ch):
                        nonlocal sent, failures, part_since, last_message
                        for idx in range(sent, len(parts)):
                            args, kwargs = parts[idx]()
                            if part_since is None:
                                part_since = time.monotonic()
                            nonce = _part_nonce(digest, uid, idx)
                            last_message = await ch.send(*args, **{**kwargs, **extra}, nonce=nonce)
                            sent += 1
                            # A partial send is never resent, so every part gets its own tries.
                            failures = 0
                            part_since = None

                    await _send_recovering(bot, uid, channel, _push)
                    _count_delivered()
                    await _note_dm_success(uid)
                    return
                except Exception as e:
                    failures += 1
                    status = e.status if isinstance(e, discord.HTTPException) else None
                    wait = _retry_wait(e, status)
                    if wait is None:
                        _failed(e)
                        if status in (403, 404):
                            await asyncio.to_thread(_sync_delete, uid)
                        else:
                            failed_types.append(type(e).__name__)
                        if status == 403:
                            await _note_dm_forbidden(uid, label)
                        return
                    logger.warning(
                        "%s DM retry %d/%d (uid=%s, wait=%ds): %s %s",
                        label,
                        failures,
                        _DM_MAX_ATTEMPTS,
                        uid,
                        wait,
                        type(e).__name__,
                        e,
                    )
                if status == 429:
                    await asyncio.sleep(wait)
                    continue
            # Outside the semaphore, so a waiting user does not take a slot from the others.
            await asyncio.sleep(wait)

    _write_fanout_marker(marker, marker_state)
    last_marker_write = time.monotonic()
    interrupted = False
    try:
        results = await asyncio.gather(*[_send_one(uid) for uid in uids], return_exceptions=True)
    except asyncio.CancelledError:
        interrupted = True
        raise
    finally:
        closed = getattr(bot, "is_closed", None)
        if interrupted or (callable(closed) and closed()):
            _write_fanout_marker(marker, marker_state)
        else:
            try:
                marker.unlink(missing_ok=True)
            except OSError as e:
                logger.warning("fanout marker delete failed (%s): %s", marker.name, e)
    logger.info(
        "DM fan-out sent %d/%d (%s) in %.1fs",
        delivered,
        len(uids),
        label,
        time.monotonic() - fan_out_since,
    )
    _count_gather_errors(results, label, failed_types)
    if failed_types:
        # Not record_failure: the next subscriber's success would announce a false recovery.
        types = ", ".join(sorted(set(failed_types)))
        logger.error("DM fan-out %s: %d/%d failed: %s", label, len(failed_types), len(uids), types)
    if to_mark:
        try:
            await asyncio.to_thread(
                _sync_record_alert_messages, [(m.id, u, source) for m, u in to_mark]
            )
        except Exception as e:
            logger.warning(
                "mute record failed (%s, %d msgs): %s %s", source, len(to_mark), type(e).__name__, e
            )
            return delivered
        mark_sem = asyncio.Semaphore(5)

        async def _mark(message: "discord.Message", uid: int) -> None:
            async with mark_sem:
                await _add_mute_reaction(message, uid, source)

        await asyncio.gather(*[_mark(m, u) for m, u in to_mark], return_exceptions=True)
    return delivered


async def send_long(target, msg: str) -> None:
    for chunk in split_message(msg):
        await target.send(chunk, ephemeral=True)
