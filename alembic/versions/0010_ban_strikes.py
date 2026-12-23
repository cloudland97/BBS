"""Add ban_strikes for repeat-offender rate-limit escalation.

Revision ID: 0010
Revises: 0009
Create Date: 2026-08-21
"""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS ban_strikes (
            user_id INTEGER NOT NULL,
            banned_at TEXT NOT NULL
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS idx_ban_strikes_user ON ban_strikes(user_id, banned_at)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ban_strikes")
