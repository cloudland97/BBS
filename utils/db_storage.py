"""SQLite-backed storage for persistent state: notification dedupe, subscribers, guild settings."""

import re
from datetime import datetime, timedelta, timezone

from utils.database import get_db, init_db
from utils.cache import TTLKeyCache

_ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:\d{2}|Z)?")
# Keys whose first 10 characters are a plain YYYY-MM-DD date, so they can be
# compared against a cutoff as strings.
_DATE_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")

# Subscriber list cache — TTL 60s, invalidated on subscribe/unsubscribe
_subscribers_cache = TTLKeyCache(default_ttl=60)


def ensure_db():
    """Initialize the SQLite database (called on startup)."""
    init_db()


# The notification category list lives in docs/LOOPS.md.


def _load_category(category: str) -> dict:
    """Return {state_key: True} for a given category."""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT state_key FROM notification_state WHERE category = ?",
            (category,),
        ).fetchall()
    return {row["state_key"]: True for row in rows}


def make_subscriber_crud(table: str):
    """Build the add/remove/is/get quartet for a `(user_id)` subscriber table.

    The table name is interpolated (SQLite cannot bind identifiers): pass a literal, never user input."""

    def add(user_id: int) -> None:
        with get_db() as conn:
            conn.execute(f"INSERT OR IGNORE INTO {table} (user_id) VALUES (?)", (user_id,))

    def remove(user_id: int) -> None:
        with get_db() as conn:
            conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))

    def is_subscriber(user_id: int) -> bool:
        with get_db() as conn:
            row = conn.execute(f"SELECT 1 FROM {table} WHERE user_id = ?", (user_id,)).fetchone()
        return row is not None

    def get_all() -> list[int]:
        with get_db() as conn:
            rows = conn.execute(f"SELECT user_id FROM {table}").fetchall()
        return [row["user_id"] for row in rows]

    return add, remove, is_subscriber, get_all


def mark_notification_sent(category: str, state_key: str) -> bool:
    """Insert (category, state_key) if absent; True if newly inserted, False on duplicate."""
    with get_db() as conn:
        rowcount = conn.execute(
            "INSERT OR IGNORE INTO notification_state (category, state_key) VALUES (?, ?)",
            (category, state_key),
        ).rowcount
    return rowcount == 1


def clear_notification_sent(category: str, state_key: str) -> None:
    """Drop a dedup key so a failed send can be retried inside its alert window.

    Releases the pre-fetch claim, so a transient upstream error does not cost the day's alert."""
    with get_db() as conn:
        conn.execute(
            "DELETE FROM notification_state WHERE category = ? AND state_key = ?",
            (category, state_key),
        )


def _like_prefix(prefix: str) -> str:
    """Escape *prefix* for a LIKE ... ESCAPE '\\' match (rate keys are full of underscores, which LIKE reads as wildcards)."""
    return prefix.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_") + "%"


def latest_notification_key(category: str, prefix: str) -> str | None:
    """Newest stored key in *category* starting with *prefix*; rowid breaks created_at ties."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT state_key FROM notification_state WHERE category = ?"
            " AND state_key LIKE ? ESCAPE '\\'"
            " ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (category, _like_prefix(prefix)),
        ).fetchone()
    return row["state_key"] if row else None


def has_notification_key(category: str, state_key: str) -> bool:
    """True when this exact key is recorded; a pure read that never claims (unlike mark_notification_sent)."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT 1 FROM notification_state WHERE category = ? AND state_key = ?",
            (category, state_key),
        ).fetchone()
    return row is not None


def latest_notification_time(category: str) -> datetime | None:
    """When *category* last recorded a key, as aware UTC (created_at is naive UTC CURRENT_TIMESTAMP)."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT MAX(created_at) AS last FROM notification_state WHERE category = ?",
            (category,),
        ).fetchone()
    raw = row["last"] if row else None
    if not raw:
        return None
    try:
        return datetime.strptime(str(raw), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def notification_keys_with_prefix(category: str, prefix: str, limit: int = 200) -> list[str]:
    """Stored keys in *category* starting with *prefix*, newest first; callers filter key format."""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT state_key FROM notification_state WHERE category = ?"
            " AND state_key LIKE ? ESCAPE '\\'"
            " ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (category, _like_prefix(prefix), limit),
        ).fetchall()
    return [row["state_key"] for row in rows]


def _event_key_expired(key: str, cutoff: datetime) -> bool:
    """True when the ISO timestamp inside *key* is at or before *cutoff*; keys without one never expire."""
    m = _ISO_RE.search(key)
    if not m:
        return False
    try:
        dt = datetime.fromisoformat(m.group())
    except ValueError:
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt <= cutoff


def prune_dated_notification_keys() -> int:
    """Delete match keys 7+ days past kickoff and market day keys over 2 days old; return the count.

    Undated keys (rate_*, REER) stay: dropping one would re-send its alert."""
    from config import KST

    event_cutoff = datetime.now(timezone.utc) - timedelta(days=7)
    day_cutoff = (datetime.now(KST) - timedelta(days=2)).strftime("%Y-%m-%d")
    expired = [
        (category, key)
        for category in ("notify", "lineup", "result")
        for key in _load_category(category)
        if _event_key_expired(key, event_cutoff)
    ]
    expired += [
        ("market", key)
        for key in _load_category("market")
        if _DATE_PREFIX_RE.match(key) and key[:10] < day_cutoff
    ]
    if expired:
        with get_db() as conn:
            conn.executemany(
                "DELETE FROM notification_state WHERE category = ? AND state_key = ?", expired
            )
    return len(expired)


def make_key(source: str, uid: str, start_iso: str, kind: str) -> str:
    """Build a composite notification state key."""
    return f"{source}:{uid}:{start_iso}:{kind}"


def add_subscriber(user_id: int, mode: str = "all") -> None:
    with get_db() as conn:
        conn.execute(
            "INSERT INTO subscribers (user_id, mode) VALUES (?, ?)"
            " ON CONFLICT(user_id) DO UPDATE SET mode = excluded.mode",
            (user_id, mode),
        )
    _subscribers_cache.clear()


def remove_subscriber(user_id: int) -> None:
    with get_db() as conn:
        conn.execute("DELETE FROM subscribers WHERE user_id = ?", (user_id,))
    _subscribers_cache.clear()


def get_subscribers_for_source(source: str) -> list:
    cached = _subscribers_cache.get(source)
    if cached is not None:
        return cached
    with get_db() as conn:
        rows = conn.execute(
            "SELECT user_id FROM subscribers WHERE mode = 'all' OR mode = ?",
            (source,),
        ).fetchall()
    result = [row["user_id"] for row in rows]
    _subscribers_cache.set(source, result)
    return result


SPURS_LIVE_LEVELS = ("all", "key")
# Shares _subscribers_cache so add/remove_subscriber invalidate it too.
_SPURS_KEY_ONLY_CACHE_KEY = "__spurs_live_key_only__"


def get_spurs_live_level(user_id: int) -> str:
    """Return the subscriber's Spurs in-play alert level, "all" when there is no row."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT live_level FROM subscribers WHERE user_id = ?", (user_id,)
        ).fetchone()
    return row["live_level"] if row and row["live_level"] in SPURS_LIVE_LEVELS else "all"


def set_spurs_live_level(user_id: int, level: str) -> None:
    """Set the Spurs in-play alert level of an existing subscriber row."""
    if level not in SPURS_LIVE_LEVELS:
        raise ValueError(f"invalid spurs live level: {level!r}")
    with get_db() as conn:
        conn.execute("UPDATE subscribers SET live_level = ? WHERE user_id = ?", (level, user_id))
    _subscribers_cache.invalidate(_SPURS_KEY_ONLY_CACHE_KEY)


def get_spurs_key_only_uids() -> frozenset:
    """Return user_ids whose Spurs in-play level is 'key'."""
    cached = _subscribers_cache.get(_SPURS_KEY_ONLY_CACHE_KEY)
    if cached is not None:
        return cached
    with get_db() as conn:
        rows = conn.execute("SELECT user_id FROM subscribers WHERE live_level = 'key'").fetchall()
    result = frozenset(row["user_id"] for row in rows)
    _subscribers_cache.set(_SPURS_KEY_ONLY_CACHE_KEY, result)
    return result


# South Korea national team subscribers: separate from `subscribers`, so mode 'all' excludes them.
(
    add_kor_nt_subscriber,
    remove_kor_nt_subscriber,
    is_kor_nt_subscriber,
    get_kor_nt_subscribers,
) = make_subscriber_crud("kor_nt_subscribers")


def get_subscriber_mode(user_id: int):
    with get_db() as conn:
        row = conn.execute(
            "SELECT mode FROM subscribers WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    return row["mode"] if row else None


def load_guild_settings() -> dict:
    """Return {guild_id_str: {channel_id, feed_message_id}} dict."""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT guild_id, channel_id, feed_message_id FROM guild_settings"
        ).fetchall()
    result = {}
    for row in rows:
        entry = {}
        if row["channel_id"] is not None:
            entry["channel_id"] = row["channel_id"]
        if row["feed_message_id"] is not None:
            entry["feed_message_id"] = row["feed_message_id"]
        result[str(row["guild_id"])] = entry
    return result


def set_guild_channel(guild_id: int, channel_id: int) -> None:
    with get_db() as conn:
        conn.execute(
            "INSERT INTO guild_settings (guild_id, channel_id) VALUES (?, ?)"
            " ON CONFLICT(guild_id) DO UPDATE SET channel_id = excluded.channel_id",
            (guild_id, channel_id),
        )


def get_guild_channel_id(guild_id: int):
    with get_db() as conn:
        row = conn.execute(
            "SELECT channel_id FROM guild_settings WHERE guild_id = ?",
            (guild_id,),
        ).fetchone()
    return row["channel_id"] if row else None


def set_guild_feed_message(guild_id: int, message_id: int) -> None:
    with get_db() as conn:
        conn.execute(
            "INSERT INTO guild_settings (guild_id, feed_message_id) VALUES (?, ?)"
            " ON CONFLICT(guild_id) DO UPDATE SET feed_message_id = excluded.feed_message_id",
            (guild_id, message_id),
        )


def get_guild_feed_message(guild_id: int):
    with get_db() as conn:
        row = conn.execute(
            "SELECT feed_message_id FROM guild_settings WHERE guild_id = ?",
            (guild_id,),
        ).fetchone()
    return row["feed_message_id"] if row else None
