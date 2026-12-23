"""Bring four tables, dm_failures, and two indexes under Alembic — they existed
only in utils/database.py SCHEMA, so an Alembic-only database was missing them.
Every statement is IF NOT EXISTS: a no-op against the live database.

Revision ID: 0013
Revises: 0012
Create Date: 2026-09-06
"""

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS treasury_subscribers (
        user_id INTEGER PRIMARY KEY
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS bluearchive_subscribers (
        user_id INTEGER PRIMARY KEY
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS booth_subscribers (
        user_id INTEGER PRIMARY KEY
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS context_snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        type TEXT NOT NULL,
        snapshot_date TEXT NOT NULL,
        data_json TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        UNIQUE(type, snapshot_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS dm_failures (
        user_id INTEGER PRIMARY KEY,
        forbidden_count INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_context_snapshots_lookup"
    " ON context_snapshots(type, snapshot_date DESC)",
    "CREATE INDEX IF NOT EXISTS idx_notification_state_category ON notification_state(category)",
    "CREATE INDEX IF NOT EXISTS idx_danawa_subscriptions_user_id ON danawa_subscriptions(user_id)",
)


def upgrade() -> None:
    for statement in _STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    # Intentionally not dropped: these hold live subscriptions and snapshots,
    # and they predate this migration in every deployed database.
    pass
