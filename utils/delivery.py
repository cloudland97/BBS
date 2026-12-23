"""Discord DM fan-out and message splitting.
In-memory DM channel cache backed by SQLite; DB writes run via asyncio.to_thread()."""

import asyncio
import html
import json
import logging
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

import discord

from utils.database import get_db

if TYPE_CHECKING:
    from utils.cards import Card

logger = logging.getLogger(__name__)

_DM_CONCURRENCY = 15  # concurrent DM sends
_DM_MAX_ATTEMPTS = 3  # attempts per uid on HTTP 429 before giving up
MUTE_EMOJI = "\U0001f515"  # bell with slash

_dm_cache: dict[str, int] | None = None


def _ensure_dm_cache() -> dict[str, int]:
    """Load DM cache from SQLite on first call; return the shared dict thereafter."""
    global _dm_cache
    if _dm_cache is None:
        with get_db() as conn:
            rows = conn.execute("SELECT user_id, channel_id FROM dm_channels").fetchall()
        _dm_cache = {str(row["user_id"]): row["channel_id"] for row in rows}
        logger.debug("dm_cache loaded: %d entries", len(_dm_cache))
    return _dm_cache


def _sync_upsert(uid: int, channel_id: int) -> None:
    """Persist upsert to SQLite and update the in-memory cache."""
    with get_db() as conn:
        conn.execute(
            "INSERT INTO dm_channels (user_id, channel_id) VALUES (?, ?)"
            " ON CONFLICT(user_id) DO UPDATE SET channel_id = excluded.channel_id",
            (uid, channel_id),
        )
    if _dm_cache is not None:
        _dm_cache[str(uid)] = channel_id


def _sync_delete(uid: int) -> None:
    """Remove from SQLite and from the in-memory cache."""
    with get_db() as conn:
        conn.execute("DELETE FROM dm_channels WHERE user_id = ?", (uid,))
    if _dm_cache is not None:
        _dm_cache.pop(str(uid), None)


# user_id -> (start_min, end_min, days); days = digits of datetime.weekday()
_quiet_cache: dict[int, tuple[int, int, str]] | None = None


def _now_kst() -> datetime:
    from config import KST

    return datetime.now(KST)


def is_quiet(setting: tuple[int, int, str] | None, now_kst: datetime) -> bool:
    """True when now falls in the window; a window crossing midnight belongs to its start day."""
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


# After this many consecutive 403s (blocked bot / closed DMs), the sender
# stops trying for that uid. The subscription is left alone — reversible, and
# any DM that gets through clears the counter.
_DM_FORBIDDEN_LIMIT = 5

# Not permanent — a user can unblock/reopen DMs without touching the panel, so
# retry once a week instead of giving up for good.
_DM_RETRY_AFTER_SEC = 7 * 24 * 3600

# uid -> (consecutive 403 count, time of the last 403 as aware UTC)
_forbidden_cache: dict[int, tuple[int, datetime]] | None = None
# After a failed load, nobody counts as blocked until this monotonic time; then the load is retried.
_FORBIDDEN_RELOAD_S = 60.0
_forbidden_retry_at = 0.0


def _parse_sqlite_utc(value: str) -> datetime:
    """Read a SQLite datetime('now') string as an aware UTC datetime."""
    return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def _ensure_forbidden_cache() -> dict[int, tuple[int, datetime]]:
    """Load the Forbidden counters from SQLite on first call; a failed load is never cached."""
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
                    # An unreadable timestamp must never leave a uid blocked
                    # forever, so treat it as due for a retry right now.
                    stamp = datetime.now(timezone.utc) - timedelta(seconds=_DM_RETRY_AFTER_SEC)
                loaded[row["user_id"]] = (row["forbidden_count"], stamp)
        except Exception as e:
            logger.warning("dm_failures load failed: %s %s", type(e).__name__, e)
            _forbidden_retry_at = time.monotonic() + _FORBIDDEN_RELOAD_S
            return {}
        _forbidden_cache = loaded
    return _forbidden_cache


def _is_dm_blocked(uid: int, now: datetime | None = None) -> bool:
    """True when uid is over the limit and its weekly retry is not yet due."""
    entry = _ensure_forbidden_cache().get(uid)
    if entry is None:
        return False
    count, last_failure = entry
    if count < _DM_FORBIDDEN_LIMIT:
        return False
    now = now or datetime.now(timezone.utc)
    return (now - last_failure).total_seconds() < _DM_RETRY_AFTER_SEC


def _sync_record_forbidden(uid: int) -> int:
    """Increment and persist the consecutive-Forbidden counter; return the new value."""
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
    """Forget the Forbidden streak after a DM gets through."""
    cache = _ensure_forbidden_cache()
    cache.pop(uid, None)
    with get_db() as conn:
        conn.execute("DELETE FROM dm_failures WHERE user_id = ?", (uid,))


def _may_have_streak(uid: int) -> bool:
    """False only when a loaded cache has no streak; after a failed load a stored row may still exist."""
    return _ensure_forbidden_cache().get(uid) is not None or _forbidden_cache is None


def reset_dm_block(uid: int) -> None:
    """Drop any stored Forbidden streak for *uid* (re-subscribe skips the weekly retry delay)."""
    if not _may_have_streak(uid):
        return
    try:
        _sync_clear_forbidden(uid)
    except Exception as e:
        logger.warning("dm block reset failed for %s: %s %s", uid, type(e).__name__, e)


async def _note_dm_success(uid: int) -> None:
    """Clear a stored Forbidden streak, doing no DB work in the common case."""
    if not _may_have_streak(uid):
        return
    try:
        await asyncio.to_thread(_sync_clear_forbidden, uid)
    except Exception as e:
        # The DM is out: raising here would count it as a failed send.
        logger.warning("dm streak clear failed for %s: %s %s", uid, type(e).__name__, e)


async def _note_dm_forbidden(uid: int, label: str) -> None:
    """Count a 403 and warn once when the uid crosses the give-up limit."""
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
    """Split msg into chunks of at most limit chars.
    Closes and reopens code fences at split boundaries to avoid render breaks."""
    if len(msg) <= limit:
        return [msg]
    chunks = []
    current = []
    current_len = 0
    in_code = False
    for line in msg.split("\n"):
        line_len = len(line) + 1
        # Flush first, toggle after: the fence state that matters when closing a
        # chunk is the state of the lines already in it.
        # Inside a fence, keep 4 chars for the closing "\n```" so the chunk stays within limit.
        if current_len + line_len > limit - (4 if in_code else 0) and current:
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
        if line_len > limit:
            # A single line longer than the limit is hard-split. When inside a
            # code fence, wrap each segment so it stays rendered as code instead
            # of leaking out as plain text.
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
    """DM channel for uid; a cached id becomes a partial channel (stale -> NotFound at send)."""
    cid = dm_cache.get(str(uid))
    if cid is not None:
        return bot.get_channel(cid) or bot.get_partial_messageable(
            cid, type=discord.ChannelType.private
        )
    return await _create_dm_channel(bot, uid)


async def _send_recovering(bot: discord.Client, uid: int, channel, push):
    """Run push(channel); on NotFound (stale cached DM id) drop it, create the DM and retry once."""
    try:
        return await push(channel)
    except discord.NotFound:
        await asyncio.to_thread(_sync_delete, uid)
        return await push(await _create_dm_channel(bot, uid))


# One marker per running fan-out; a marker left at boot means the process died mid-send.
_FANOUT_DIR = Path(__file__).resolve().parent.parent / "logs" / "fanout_inflight"


_MARKER_WRITE_INTERVAL_S = 2.0  # min seconds between in-flight marker rewrites


def _write_fanout_marker(path: Path, state: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        # save_json would sleep on a locked file, and this runs on the event loop mid-fan-out.
        os.replace(tmp, path)  # noqa: TID251
    except Exception as e:
        logger.warning("fanout marker write failed: %s %s", type(e).__name__, e)


async def report_interrupted_fanouts() -> int:
    """Page once per fan-out marker left by a previous process, delete it; return the count."""
    from config import KST
    from utils.tg_notify import _send

    if not _FANOUT_DIR.is_dir():
        return 0
    reported = 0
    for path in sorted(_FANOUT_DIR.glob("*.json")):
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning("fanout marker unreadable (%s): %s %s", path.name, type(e).__name__, e)
            state = {}
        # No pid check: this runs before any fan-out of this process, and Windows reuses pids.
        try:
            started = (
                datetime.fromisoformat(state["started_at"])
                .astimezone(KST)
                .strftime("%Y-%m-%d %H:%M KST")
            )
        except Exception:
            started = "?"
        text = (
            f"DM fan-out interrupted: {html.escape(str(state.get('label', '?')))} "
            f"{state.get('done', '?')}/{state.get('total', '?')} recipients reached "
            f"(started {started})"
        )
        logger.warning("%s", text)
        if not await _send(text):
            continue  # keep the marker so the next boot reports it again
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
    """Best-effort: add the mute reaction. Never raises, never retries."""
    try:
        await message.add_reaction(MUTE_EMOJI)
    except Exception as e:
        logger.warning("mute reaction failed (uid=%s %s): %s %s", uid, source, type(e).__name__, e)


def _count_gather_errors(results: list, label: str, failed_types: list[str]) -> None:
    """Log and collect exceptions that escaped a per-uid sender into gather's results."""
    for r in results:
        if isinstance(r, BaseException):
            logger.warning("%s DM sender raised: %s", label, type(r).__name__)
            failed_types.append(type(r).__name__)


def _record_fanout(label: str, source: str | None, total: int, failed_types: list[str]) -> None:
    """Alert on a fan-out with non-403/404 failures; no retry (a timeout or 5xx may have delivered)."""
    from utils.failure_alert import record_failure, record_success

    # Per feature, so one feature's healthy sends cannot reset another's streak;
    # labels carry per-event keys, so only their first word is stable.
    key = f"DM delivery {source or label.split()[0]}"
    if failed_types:
        types = ", ".join(sorted(set(failed_types)))
        detail = f"{label} {len(failed_types)}/{total} failed: {types}"
        record_failure(key, after_s=10 * 60, detail=detail)
    elif total:
        record_success(key)


async def send_dms(
    bot: discord.Client,
    uids: list[int],
    msg: "str | Card",
    label: str,
    source: str | None = None,
) -> int:
    """DM each uid concurrently, retrying HTTP 429; source adds the mute reaction to the last part.
    Returns the number of uids delivered to; per-user failures are swallowed ("no raise" != "delivered").
    """
    if not uids:
        return 0
    from utils.cards import Card, card_messages

    # (args, kwargs) per channel.send call; the str path keeps its positional chunk.
    if isinstance(msg, Card):
        chunks = [((), kwargs) for kwargs in card_messages(msg)]
    else:
        chunks = [((c,), {}) for c in split_message(msg)]
    dm_cache = _ensure_dm_cache()  # shared in-memory dict, no SQLite read
    _ensure_forbidden_cache()
    quiet = _ensure_quiet_cache()
    sem = asyncio.Semaphore(_DM_CONCURRENCY)
    delivered = 0
    failed_types: list[str] = []
    # Mute reactions run after the fan-out so they never hold a send slot (goal DMs are time-sensitive).
    to_mark: list[tuple["discord.Message", int]] = []
    marker = _FANOUT_DIR / f"{os.getpid()}-{uuid.uuid4().hex[:12]}.json"
    marker_state = {
        "label": label,
        "total": len(uids),
        "done": 0,
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "pid": os.getpid(),
    }

    async def _send_one(uid: int) -> None:
        nonlocal delivered, last_marker_write
        if _is_dm_blocked(uid):
            logger.debug("%s DM skipped (uid=%s): Forbidden limit reached", label, uid)
            return
        async with sem:
            sent = 0  # chunks already delivered this uid; resume here on retry
            last_message = None
            extra = {"silent": True} if is_quiet(quiet.get(uid), _now_kst()) else {}
            for attempt in range(_DM_MAX_ATTEMPTS):
                try:
                    channel = await _resolve_dm_channel(bot, uid, dm_cache)

                    async def _push(ch):
                        nonlocal sent, last_message
                        for args, kwargs in chunks[sent:]:
                            last_message = await ch.send(*args, **{**kwargs, **extra})
                            sent += 1

                    await _send_recovering(bot, uid, channel, _push)
                    delivered += 1
                    marker_state["done"] = delivered
                    now = time.monotonic()
                    if now - last_marker_write >= _MARKER_WRITE_INTERVAL_S:
                        last_marker_write = now
                        _write_fanout_marker(marker, marker_state)
                    if source and last_message is not None:
                        to_mark.append((last_message, uid))
                    await _note_dm_success(uid)
                    return
                except discord.HTTPException as e:
                    if e.status == 429 and attempt < _DM_MAX_ATTEMPTS - 1:
                        wait = (attempt + 1) * 10
                        logger.warning(
                            "%s DM 429 retry %d/%d (uid=%s, wait=%ds)",
                            label,
                            attempt + 1,
                            _DM_MAX_ATTEMPTS,
                            uid,
                            wait,
                        )
                        await asyncio.sleep(wait)
                    else:
                        logger.warning("%s DM failed (%s): %s %s", label, uid, type(e).__name__, e)
                        if e.status in (403, 404):
                            await asyncio.to_thread(_sync_delete, uid)
                        else:
                            failed_types.append(type(e).__name__)
                        if e.status == 403:
                            await _note_dm_forbidden(uid, label)
                        return
                except Exception as e:
                    logger.warning("%s DM failed (%s): %s %s", label, uid, type(e).__name__, e)
                    failed_types.append(type(e).__name__)
                    return

    _write_fanout_marker(marker, marker_state)
    last_marker_write = time.monotonic()
    interrupted = False
    try:
        results = await asyncio.gather(*[_send_one(uid) for uid in uids], return_exceptions=True)
    except asyncio.CancelledError:
        interrupted = True
        raise
    finally:
        # A shutdown mid-send (bot.close()) leaves the marker for the next boot to report.
        closed = getattr(bot, "is_closed", None)
        if interrupted or (callable(closed) and closed()):
            # Rewrites are throttled, so persist the final count or the boot page under-reports.
            _write_fanout_marker(marker, marker_state)
        else:
            try:
                marker.unlink(missing_ok=True)
            except OSError as e:
                logger.warning("fanout marker delete failed (%s): %s", marker.name, e)
    logger.info("DM fan-out sent %d/%d (%s)", delivered, len(uids), label)
    _count_gather_errors(results, label, failed_types)
    _record_fanout(label, source, len(uids), failed_types)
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


async def send_dms_file(
    bot: discord.Client, uids: list, filename: str, file_bytes: bytes, label: str
) -> int:
    """File DM to each uid, retrying HTTP 429 like send_dms.
    Returns the number of uids delivered to; per-user failures are swallowed.
    """
    if not uids:
        return 0
    import io

    dm_cache = _ensure_dm_cache()
    quiet = _ensure_quiet_cache()
    sem = asyncio.Semaphore(_DM_CONCURRENCY)
    delivered = 0
    failed_types: list[str] = []

    async def _send_one(uid: int) -> None:
        nonlocal delivered
        if _is_dm_blocked(uid):
            logger.debug("%s file DM skipped (uid=%s): Forbidden limit reached", label, uid)
            return
        async with sem:
            extra = {"silent": True} if is_quiet(quiet.get(uid), _now_kst()) else {}
            for attempt in range(_DM_MAX_ATTEMPTS):
                try:
                    channel = await _resolve_dm_channel(bot, uid, dm_cache)
                    # a File is consumed by a send, so build a fresh one per attempt
                    await _send_recovering(
                        bot,
                        uid,
                        channel,
                        lambda ch: ch.send(
                            file=discord.File(io.BytesIO(file_bytes), filename=filename), **extra
                        ),
                    )
                    delivered += 1
                    await _note_dm_success(uid)
                    return
                except discord.HTTPException as e:
                    if e.status == 429 and attempt < _DM_MAX_ATTEMPTS - 1:
                        wait = (attempt + 1) * 10
                        logger.warning(
                            "%s file DM 429 retry %d/%d (uid=%s, wait=%ds)",
                            label,
                            attempt + 1,
                            _DM_MAX_ATTEMPTS,
                            uid,
                            wait,
                        )
                        await asyncio.sleep(wait)
                    else:
                        logger.warning(
                            "%s file DM failed (%s): %s %s", label, uid, type(e).__name__, e
                        )
                        if e.status in (403, 404):
                            await asyncio.to_thread(_sync_delete, uid)
                        else:
                            failed_types.append(type(e).__name__)
                        if e.status == 403:
                            await _note_dm_forbidden(uid, label)
                        return
                except Exception as e:
                    logger.warning("%s file DM failed (%s): %s %s", label, uid, type(e).__name__, e)
                    failed_types.append(type(e).__name__)
                    return

    results = await asyncio.gather(*[_send_one(uid) for uid in uids], return_exceptions=True)
    logger.info("DM file fan-out sent %d/%d (%s)", delivered, len(uids), label)
    _count_gather_errors(results, label, failed_types)
    _record_fanout(label, None, len(uids), failed_types)
    return delivered


async def send_long(target, msg: str, **kwargs) -> None:
    """Send a potentially long message, splitting into chunks as needed."""
    kwargs.pop("delete_after", None)  # Webhook.send() does not support delete_after
    for chunk in split_message(msg):
        await target.send(chunk, **kwargs)
