"""Add whale (EDGAR investor watch) and ETF holdings subscriber tables.

Revision ID: 0009
Revises: 0008
Create Date: 2026-07-22
"""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS whale_subscribers (
            user_id INTEGER PRIMARY KEY
        )
    """)
    # Per-fund rows so GRNY (Tom Lee) and IVES (Dan Ives) are independent subscriptions.
    op.execute("""
        CREATE TABLE IF NOT EXISTS etf_subscribers (
            user_id INTEGER NOT NULL,
            fund TEXT NOT NULL,
            PRIMARY KEY (user_id, fund)
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS whale_subscribers")
    op.execute("DROP TABLE IF EXISTS etf_subscribers")
