"""Recreate pubg_subscribers with composite PK (user_id, account_id).

Allows up to 4 PUBG subscriptions per user instead of 1.

Revision ID: 0003
Revises: 0002
Create Date: 2026-04-17
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE pubg_subscribers_new (
            user_id INTEGER NOT NULL,
            account_id TEXT NOT NULL,
            nickname TEXT NOT NULL,
            season_snapshot_json TEXT NOT NULL DEFAULT '{}',
            PRIMARY KEY (user_id, account_id)
        )
    """)
    op.execute("""
        INSERT INTO pubg_subscribers_new SELECT user_id, account_id, nickname, season_snapshot_json FROM pubg_subscribers
    """)
    op.execute("DROP TABLE pubg_subscribers")
    op.execute("ALTER TABLE pubg_subscribers_new RENAME TO pubg_subscribers")


def downgrade() -> None:
    op.execute("""
        CREATE TABLE pubg_subscribers_old (
            user_id INTEGER PRIMARY KEY,
            account_id TEXT NOT NULL,
            nickname TEXT NOT NULL,
            season_snapshot_json TEXT NOT NULL DEFAULT '{}'
        )
    """)
    op.execute("""
        INSERT OR IGNORE INTO pubg_subscribers_old
        SELECT user_id, account_id, nickname, season_snapshot_json FROM pubg_subscribers
    """)
    op.execute("DROP TABLE pubg_subscribers")
    op.execute("ALTER TABLE pubg_subscribers_old RENAME TO pubg_subscribers")
