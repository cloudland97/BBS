"""SQLite database layer for BBS Bot (single bbs.db file)."""

import os
import sqlite3
import logging
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from contextlib import contextmanager

from config import KST

DB_PATH = Path(__file__).parent.parent / "data" / "bbs.db"
_LIVE_DB_PATH = DB_PATH
# Only these entry points may open the live database; anything else (a
# scratch script, python -c, a stray test) must set BBS_ALLOW_LIVE_DB=1.
_LIVE_DB_ENTRYPOINTS = {"bot.py", "alembic", "run_tests.py"}
_local = threading.local()


def _guard_live_db(path: Path) -> None:
    if os.environ.get("BBS_ALLOW_LIVE_DB") == "1":
        return
    try:
        if Path(path).resolve() != _LIVE_DB_PATH.resolve():
            return
    except OSError:
        return
    entry = os.path.basename(sys.argv[0] or "")
    if entry in _LIVE_DB_ENTRYPOINTS or entry.startswith("bot"):
        return
    raise RuntimeError(
        f"refusing to open the live database from {entry or '<stdin>'}; "
        "redirect utils.database.DB_PATH or set BBS_ALLOW_LIVE_DB=1"
    )


# Throttle record_loop_run to once per 5 minutes per loop.
# In-memory only — resets on restart. Safe because loop IDs are a fixed set (~10 loops).
_loop_run_last_recorded: dict[str, datetime] = {}
_LOOP_RUN_THROTTLE_SEC = 300
# Milliseconds a writer waits for the write lock before giving up.
_BUSY_TIMEOUT_MS = 5000
logger = logging.getLogger(__name__)

SCHEMA = """
-- Subscribers (replaces subscribers.json)
CREATE TABLE IF NOT EXISTS subscribers (
    user_id INTEGER PRIMARY KEY,
    mode TEXT NOT NULL DEFAULT 'all',  -- 'all', 'spurs', 'f1'
    live_level TEXT NOT NULL DEFAULT 'all'  -- Spurs in-play alerts: 'all', 'key'
);

-- Market subscribers (replaces market_subscribers.json)
CREATE TABLE IF NOT EXISTS market_subscribers (
    user_id INTEGER PRIMARY KEY,
    mode TEXT NOT NULL DEFAULT 'all'  -- 'all', 'kr', 'us'
);

-- ARK subscribers (replaces ark_subscribers.json)
CREATE TABLE IF NOT EXISTS ark_subscribers (
    user_id INTEGER PRIMARY KEY
);

-- Treasury subscribers (SEC 8-K Strategy BTC purchase/sale alerts)
CREATE TABLE IF NOT EXISTS treasury_subscribers (
    user_id INTEGER PRIMARY KEY
);

-- Blue Archive event subscribers (Nexon forum event-thread alerts)
CREATE TABLE IF NOT EXISTS bluearchive_subscribers (
    user_id INTEGER PRIMARY KEY
);

-- Booth free-asset subscribers (booth-signal feed alerts)
CREATE TABLE IF NOT EXISTS booth_subscribers (
    user_id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT 'all'
);

-- South Korea national team subscribers (kickoff and result DMs)
CREATE TABLE IF NOT EXISTS kor_nt_subscribers (
    user_id INTEGER PRIMARY KEY
);

-- Escape from Tarkov subscribers (news and server-status DMs)
CREATE TABLE IF NOT EXISTS tarkov_subscribers (
    user_id INTEGER PRIMARY KEY
);

-- Epic Games Store free-game subscribers
CREATE TABLE IF NOT EXISTS epic_subscribers (
    user_id INTEGER PRIMARY KEY
);

-- BongBong News subscribers (replaces bongnews_subscribers.json)
CREATE TABLE IF NOT EXISTS bongnews_subscribers (
    user_id INTEGER PRIMARY KEY
);

-- Morning briefing subscribers (replaces morning_subscribers.json)
CREATE TABLE IF NOT EXISTS morning_subscribers (
    user_id INTEGER PRIMARY KEY,
    cities TEXT NOT NULL DEFAULT '[]',  -- JSON array of city names
    intl_cities TEXT  -- JSON array of world-city keys; NULL = default (kyoto, qingdao)
);

-- Guild settings (replaces guild_settings.json)
CREATE TABLE IF NOT EXISTS guild_settings (
    guild_id INTEGER PRIMARY KEY,
    channel_id INTEGER,
    feed_message_id INTEGER
);

-- Notification state (replaces notified.json, lineup_sent.json, result_sent.json, etc.)
CREATE TABLE IF NOT EXISTS notification_state (
    category TEXT NOT NULL,  -- 'notify', 'lineup', 'result', 'market', 'ark', 'morning', 'feed'
    state_key TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (category, state_key)
);

-- PUBG subscribers (replaces pubg_subscribers.json)
-- Composite PK allows up to 4 subscriptions per user (enforced in add_pubg_subscription).
CREATE TABLE IF NOT EXISTS pubg_subscribers (
    user_id INTEGER NOT NULL,
    account_id TEXT NOT NULL,
    nickname TEXT NOT NULL,
    season_snapshot_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (user_id, account_id)
);

-- DM channel cache (replaces dm_channels.json)
CREATE TABLE IF NOT EXISTS dm_channels (
    user_id INTEGER PRIMARY KEY,
    channel_id INTEGER NOT NULL
);

-- Consecutive HTTP 403 (Forbidden) responses per DM recipient. A user who
-- blocked the bot or closed DMs costs two API calls per alert forever, so the
-- sender stops trying once the streak crosses the limit. Cleared on the first
-- successful DM; the subscription itself is never touched.
CREATE TABLE IF NOT EXISTS dm_failures (
    user_id INTEGER PRIMARY KEY,
    forbidden_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- User DM log (bot silently stores DMs from users). No username column: the
-- user_id identifies the sender and a display name was stored but never read.
CREATE TABLE IF NOT EXISTS user_dm (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Command usage log (written only; no in-code reader)
CREATE TABLE IF NOT EXISTS command_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    command TEXT NOT NULL,
    used_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Temp-banned users (rate limiter, survives restarts)
CREATE TABLE IF NOT EXISTS temp_bans (
    user_id INTEGER PRIMARY KEY,
    expires_at TEXT NOT NULL  -- ISO UTC datetime
);

-- Ban strike history for repeat-offender escalation (rows pruned past the window)
CREATE TABLE IF NOT EXISTS ban_strikes (
    user_id INTEGER NOT NULL,
    banned_at TEXT NOT NULL  -- ISO UTC datetime
);
CREATE INDEX IF NOT EXISTS idx_ban_strikes_user ON ban_strikes(user_id, banned_at);

-- Loop health tracking (last run time per loop)
CREATE TABLE IF NOT EXISTS loop_health (
    loop_id TEXT PRIMARY KEY,
    last_run TEXT NOT NULL,       -- ISO UTC datetime
    run_count INTEGER NOT NULL DEFAULT 0
);

-- Daily loop run counts (one row per loop per day, 90 days: cleanup_loop_health_daily)
CREATE TABLE IF NOT EXISTS loop_health_daily (
    loop_id TEXT NOT NULL,
    date    TEXT NOT NULL,         -- KST date YYYY-MM-DD
    run_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (loop_id, date)
);

-- Indexes for frequent queries and cleanup operations
CREATE INDEX IF NOT EXISTS idx_command_usage_used_at ON command_usage(used_at);
CREATE INDEX IF NOT EXISTS idx_user_dm_created_at ON user_dm(created_at);

-- Restart-surviving loop baseline; types `f1_alerted` and `f1_result_sent` are read back
CREATE TABLE IF NOT EXISTS context_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL,
    snapshot_date TEXT NOT NULL,
    data_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(type, snapshot_date)
);
CREATE INDEX IF NOT EXISTS idx_context_snapshots_lookup ON context_snapshots(type, snapshot_date DESC);

-- Daily KOSPI investor net buying (100M KRW) — weekly sum computed from these rows
CREATE TABLE IF NOT EXISTS investor_daily (
    trade_date TEXT NOT NULL,
    market TEXT NOT NULL,
    retail INTEGER NOT NULL DEFAULT 0,
    foreign_inv INTEGER NOT NULL DEFAULT 0,
    institutional INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (trade_date, market)
);
CREATE INDEX IF NOT EXISTS idx_investor_daily_date ON investor_daily(trade_date);

-- Subscribe / unsubscribe event log (created by Alembic migration 0004)
CREATE TABLE IF NOT EXISTS subscription_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    source TEXT NOT NULL,
    action TEXT NOT NULL,
    ts TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_sub_events_user ON subscription_events(user_id);
-- Created by Alembic migrations 0013 (category) and 0004 (ts); mirrored here
-- so a fresh install gets the same query plans as production.
CREATE INDEX IF NOT EXISTS idx_notification_state_category ON notification_state(category);
CREATE INDEX IF NOT EXISTS idx_sub_events_ts ON subscription_events(ts);

-- Alert DMs that carry the mute reaction: which subscription a message belongs to (migration 0023)
CREATE TABLE IF NOT EXISTS dm_alert_messages (
    message_id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL,
    source TEXT NOT NULL,
    sent_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Per-user silent-DM window: KST minutes since 00:00, days = weekday() digits (migration 0024)
CREATE TABLE IF NOT EXISTS user_quiet_hours (
    user_id INTEGER PRIMARY KEY,
    start_min INTEGER NOT NULL,
    end_min INTEGER NOT NULL,
    days TEXT NOT NULL
);
"""


def wal_checkpoint() -> None:
    """Run WAL checkpoint (TRUNCATE) to reclaim disk space."""
    try:
        conn = get_connection()
        # The pragma returns (busy, log_pages, checkpointed) and raises nothing
        # when a reader blocks it: busy=1 means the WAL was left as it was.
        row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if row and row[0]:
            logger.warning("WAL checkpoint busy, WAL not truncated: %s", tuple(row))
        else:
            logger.info("WAL checkpoint completed")
    except Exception as e:
        logger.warning("WAL checkpoint failed: %s %s", type(e).__name__, e)


def backup_db(dst: Path) -> None:
    """Copy the database to *dst* with SQLite's online backup API (WAL-consistent).
    Written to a temp file and renamed, so a failed copy never leaves a partial *dst*."""
    _guard_live_db(DB_PATH)
    tmp = dst.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)  # a copy killed mid-write must not poison the next one
    src = sqlite3.connect(str(DB_PATH))
    try:
        out = sqlite3.connect(str(tmp))
        try:
            src.backup(out)
            # The copy inherits WAL mode; DELETE folds it into one self-contained file.
            out.execute("PRAGMA journal_mode=DELETE")
        finally:
            out.close()
    finally:
        src.close()
    os.replace(tmp, dst)  # noqa: TID251 - a database file, not JSON


def get_connection() -> sqlite3.Connection:
    """Thread-local database connection, reused across calls; PRAGMAs are set once per thread."""
    conn = getattr(_local, "conn", None)
    if conn is not None:
        return conn
    _guard_live_db(DB_PATH)
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute("PRAGMA journal_mode=WAL")
    # Explicit busy_timeout: without it, a writer fails instantly with "database
    # is locked" instead of waiting out a WAL checkpoint or a long read.
    conn.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.row_factory = sqlite3.Row
    _local.conn = conn
    return conn


@contextmanager
def get_db():
    """Context manager for database operations."""
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def close_db():
    """Close the thread-local connection (call on shutdown)."""
    conn = getattr(_local, "conn", None)
    if conn is not None:
        try:
            conn.close()
        except Exception as e:
            logger.debug("close_db failed: %s", e)
        _local.conn = None


def _fix_pubg_subscribers_pk(conn: sqlite3.Connection) -> None:
    """Idempotent safety net: rebuild pubg_subscribers with PK (user_id, account_id) if 0003 missed."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='pubg_subscribers'"
    ).fetchone()
    if not row or not row["sql"]:
        return
    ddl = row["sql"]
    if "PRIMARY KEY (user_id, account_id)" in ddl.replace("\n", " "):
        return
    logger.warning(
        "pubg_subscribers has legacy PK; rebuilding with composite (user_id, account_id)"
    )
    # One explicit transaction, since executescript() commits implicitly before
    # it runs — the four steps here must stay atomic.
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "CREATE TABLE pubg_subscribers_new ("
            " user_id INTEGER NOT NULL,"
            " account_id TEXT NOT NULL,"
            " nickname TEXT NOT NULL,"
            " season_snapshot_json TEXT NOT NULL DEFAULT '{}',"
            " PRIMARY KEY (user_id, account_id))"
        )
        conn.execute(
            "INSERT INTO pubg_subscribers_new"
            " SELECT user_id, account_id, nickname, season_snapshot_json FROM pubg_subscribers"
        )
        conn.execute("DROP TABLE pubg_subscribers")
        conn.execute("ALTER TABLE pubg_subscribers_new RENAME TO pubg_subscribers")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def init_db():
    """Create all tables if missing (column migrations are Alembic's), then the pubg PK safety net."""
    with get_db() as conn:
        conn.executescript(SCHEMA)
        _fix_pubg_subscribers_pk(conn)
    logger.info("Database initialized: %s", DB_PATH)


def load_temp_bans() -> dict:
    """Return {user_id: expires_at_datetime} for all active bans."""
    now = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        conn.execute("DELETE FROM temp_bans WHERE expires_at <= ?", (now,))
        rows = conn.execute("SELECT user_id, expires_at FROM temp_bans").fetchall()
    return {row["user_id"]: datetime.fromisoformat(row["expires_at"]) for row in rows}


def save_temp_ban(user_id: int, expires_at: datetime) -> None:
    """Persist a temp ban to DB."""
    with get_db() as conn:
        conn.execute(
            "INSERT INTO temp_bans (user_id, expires_at) VALUES (?, ?)"
            " ON CONFLICT(user_id) DO UPDATE SET expires_at = excluded.expires_at",
            (user_id, expires_at.isoformat()),
        )


def delete_temp_ban(user_id: int) -> None:
    """Remove an expired ban from DB."""
    with get_db() as conn:
        conn.execute("DELETE FROM temp_bans WHERE user_id = ?", (user_id,))


def record_ban_strike(user_id: int, window_hours: int = 48) -> int:
    """Record a rate-limit ban strike; returns the user's count in the window, this strike included.

    Old rows (any user) are pruned in the same transaction. The count drives the ban ladder."""
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(hours=window_hours)).isoformat()
    with get_db() as conn:
        conn.execute("DELETE FROM ban_strikes WHERE banned_at <= ?", (cutoff,))
        conn.execute(
            "INSERT INTO ban_strikes (user_id, banned_at) VALUES (?, ?)",
            (user_id, now.isoformat()),
        )
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM ban_strikes WHERE user_id = ?", (user_id,)
        ).fetchone()
        return row["n"]


def record_command_usage(user_id: int, command: str) -> None:
    """Insert a single command_usage row (called via asyncio.to_thread from async context)."""
    with get_db() as conn:
        conn.execute(
            "INSERT INTO command_usage (user_id, command) VALUES (?, ?)",
            (user_id, command),
        )


def record_subscription_event(user_id: int, source: str, action: str) -> None:
    """Record a subscribe/unsubscribe event (called via asyncio.to_thread)."""
    with get_db() as conn:
        conn.execute(
            "INSERT INTO subscription_events (user_id, source, action) VALUES (?, ?, ?)",
            (user_id, source, action),
        )


def cleanup_usage_logs(days: int = 90) -> None:
    """Delete command_usage and subscription_events rows older than N days; user_dm is kept."""
    # Match the stored "YYYY-MM-DD HH:MM:SS" (datetime('now')) format: an isoformat cutoff's "T"
    # sorts after the space and would prune the boundary day early.
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    with get_db() as conn:
        conn.execute("DELETE FROM command_usage WHERE used_at < ?", (cutoff,))
        conn.execute("DELETE FROM subscription_events WHERE ts < ?", (cutoff,))
        mute_cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        conn.execute("DELETE FROM dm_alert_messages WHERE sent_at < ?", (mute_cutoff,))


# Categories whose state_key starts with a YYYY-MM-DD date, so they can be pruned
# by string comparison. Add new daily-dedup categories here or they accumulate
# forever.
_DAILY_DEDUP_CATEGORIES = ("morning_daily", "feed_daily", "pubg_daily", "sub_welcome", "dm_help")


def cleanup_daily_notification_state(days: int = 7) -> None:
    """Delete daily dedup entries older than N days for every date-keyed category."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    placeholders = ",".join("?" for _ in _DAILY_DEDUP_CATEGORIES)
    with get_db() as conn:
        conn.execute(
            f"DELETE FROM notification_state WHERE category IN ({placeholders}) AND state_key < ?",
            (*_DAILY_DEDUP_CATEGORIES, cutoff),
        )


def cleanup_ark_notification_state(days: int = 7) -> None:
    """Delete ark dedup entries older than N days using a safe direct DELETE (no load-delete-insert)."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    with get_db() as conn:
        conn.execute(
            "DELETE FROM notification_state WHERE category = 'ark' AND state_key < ?",
            (cutoff,),
        )


# Categories that must never be age-pruned:
#   lockdown    live guardian state, deleted explicitly when the lockdown expires.
#   treasury    SEC accession numbers; pruning one re-sends the same 8-K alert.
#   market      rate_* can stay unchanged >180 days.
#   bluearchive thread ids; pinned threads stay on forum page 1 past 180 days.
#   tarkov      news ids/titles and status ids; the first-run seed check reads them.
#   epic        the "seeded" marker; pruning it re-seeds silently and drops a pending alert.
#   disaster    the per-source "seeded:" markers; same re-seed hazard.
_PRUNE_EXEMPT_CATEGORIES = (
    "lockdown",
    "treasury",
    "market",
    "bluearchive",
    "tarkov",
    "epic",
    "disaster",
)


def cleanup_event_notification_state(days: int = 180) -> None:
    """Age-prune event-keyed dedup entries (booth posts, match ids, ...)
    by created_at. Categories where pruning would cause a duplicate or missed
    alert are listed in _PRUNE_EXEMPT_CATEGORIES instead."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    placeholders = ",".join("?" for _ in _PRUNE_EXEMPT_CATEGORIES)
    with get_db() as conn:
        conn.execute(
            f"DELETE FROM notification_state WHERE category NOT IN ({placeholders})"
            " AND created_at < ?",
            (*_PRUNE_EXEMPT_CATEGORIES, cutoff),
        )


def cleanup_investor_daily(days: int = 400) -> None:
    """investor_daily keeps 400 days. trade_date is KRX YYYYMMDD, so an ISO cutoff would never match."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y%m%d")
    with get_db() as conn:
        conn.execute("DELETE FROM investor_daily WHERE trade_date < ?", (cutoff,))


def cleanup_loop_health_daily(days: int = 90) -> None:
    """Age-prune loop_health_daily rows. The BBS-SCV monitor reads only the last
    3 dates; 90 days keeps ample trend history while bounding growth (~20 rows/day)."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    with get_db() as conn:
        conn.execute("DELETE FROM loop_health_daily WHERE date < ?", (cutoff,))


def load_loop_last_runs() -> dict[str, datetime]:
    """Return {loop_id: last_run} as aware UTC datetimes; unparseable rows are skipped."""
    result: dict[str, datetime] = {}
    with get_db() as conn:
        rows = conn.execute("SELECT loop_id, last_run FROM loop_health").fetchall()
    for row in rows:
        try:
            dt = datetime.fromisoformat(row["last_run"])
        except (TypeError, ValueError):
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        result[row["loop_id"]] = dt
    return result


def record_loop_run(loop_id: str) -> None:
    """Record a loop execution timestamp and daily run count (throttled to once per 5 min)."""
    now_utc = datetime.now(timezone.utc)
    last = _loop_run_last_recorded.get(loop_id)
    if last and (now_utc - last).total_seconds() < _LOOP_RUN_THROTTLE_SEC:
        return
    _loop_run_last_recorded[loop_id] = now_utc

    now = now_utc.isoformat()
    today = datetime.now(KST).strftime("%Y-%m-%d")
    with get_db() as conn:
        conn.execute(
            "INSERT INTO loop_health (loop_id, last_run, run_count) VALUES (?, ?, 1)"
            " ON CONFLICT(loop_id) DO UPDATE SET"
            "  last_run = excluded.last_run,"
            "  run_count = loop_health.run_count + 1",
            (loop_id, now),
        )
        conn.execute(
            "INSERT INTO loop_health_daily (loop_id, date, run_count) VALUES (?, ?, 1)"
            " ON CONFLICT(loop_id, date) DO UPDATE SET"
            "  run_count = loop_health_daily.run_count + 1",
            (loop_id, today),
        )
