"""Add subscription_events table.

Revision ID: 0004
Revises: 0003
Create Date: 2026-04-18
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS subscription_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            source TEXT NOT NULL,
            action TEXT NOT NULL,
            ts TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS idx_sub_events_user ON subscription_events(user_id)")
    op.execute("CREATE INDEX IF NOT EXISTS idx_sub_events_ts ON subscription_events(ts)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS subscription_events")
