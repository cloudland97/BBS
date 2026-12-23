"""Initial schema — mirrors database.py SCHEMA after index cleanup.

Revision ID: 0001
Revises:
Create Date: 2026-04-16
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

# Full DDL from utils/database.py SCHEMA (post-cleanup, 3 redundant indexes removed)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS subscribers (
    user_id INTEGER PRIMARY KEY,
    mode TEXT NOT NULL DEFAULT 'all'
);

CREATE TABLE IF NOT EXISTS market_subscribers (
    user_id INTEGER PRIMARY KEY,
    mode TEXT NOT NULL DEFAULT 'all'
);

CREATE TABLE IF NOT EXISTS ark_subscribers (
    user_id INTEGER PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS bongnews_subscribers (
    user_id INTEGER PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS morning_subscribers (
    user_id INTEGER PRIMARY KEY,
    cities TEXT NOT NULL DEFAULT '[]',
    alert_time TEXT NOT NULL DEFAULT '07:30'
);

CREATE TABLE IF NOT EXISTS exrate_subscribers (
    user_id INTEGER PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS danawa_subscriptions (
    user_id INTEGER NOT NULL,
    product_code TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    last_price INTEGER DEFAULT 0,
    subscribed_price INTEGER DEFAULT 0,
    alert_mode TEXT NOT NULL DEFAULT 'on_drop',
    target_price INTEGER,
    PRIMARY KEY (user_id, product_code)
);

CREATE TABLE IF NOT EXISTS portfolio (
    user_id INTEGER NOT NULL,
    ticker TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    qty REAL NOT NULL DEFAULT 0,
    avg REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, ticker)
);

CREATE TABLE IF NOT EXISTS guild_settings (
    guild_id INTEGER PRIMARY KEY,
    channel_id INTEGER,
    feed_channel_id INTEGER,
    feed_message_id INTEGER
);

CREATE TABLE IF NOT EXISTS notification_state (
    category TEXT NOT NULL,
    state_key TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (category, state_key)
);

CREATE TABLE IF NOT EXISTS pubg_subscribers (
    user_id INTEGER PRIMARY KEY,
    account_id TEXT NOT NULL,
    nickname TEXT NOT NULL,
    season_snapshot_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS user_lang (
    user_id INTEGER PRIMARY KEY,
    lang TEXT NOT NULL DEFAULT 'ko'
);

CREATE TABLE IF NOT EXISTS dm_channels (
    user_id INTEGER PRIMARY KEY,
    channel_id INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    username TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS user_dm (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    username TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS command_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    command TEXT NOT NULL,
    used_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS temp_bans (
    user_id INTEGER PRIMARY KEY,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS loop_health (
    loop_id TEXT PRIMARY KEY,
    last_run TEXT NOT NULL,
    run_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS loop_health_daily (
    loop_id TEXT NOT NULL,
    date    TEXT NOT NULL,
    run_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (loop_id, date)
);

CREATE INDEX IF NOT EXISTS idx_command_usage_used_at ON command_usage(used_at);
CREATE INDEX IF NOT EXISTS idx_user_dm_created_at ON user_dm(created_at);
CREATE INDEX IF NOT EXISTS idx_feedback_created_at ON feedback(created_at);
"""


def upgrade() -> None:
    # op.execute() accepts only one SQL statement at a time in SQLite.
    # Split _SCHEMA on ';' and execute each non-empty statement individually.
    for stmt in _SCHEMA.split(";"):
        stripped = stmt.strip()
        if stripped:
            op.execute(stripped)


def downgrade() -> None:
    for table in [
        "loop_health_daily",
        "loop_health",
        "temp_bans",
        "command_usage",
        "user_dm",
        "feedback",
        "dm_channels",
        "user_lang",
        "pubg_subscribers",
        "notification_state",
        "guild_settings",
        "portfolio",
        "danawa_subscriptions",
        "exrate_subscribers",
        "morning_subscribers",
        "bongnews_subscribers",
        "ark_subscribers",
        "market_subscribers",
        "subscribers",
    ]:
        op.execute(f"DROP TABLE IF EXISTS {table}")
