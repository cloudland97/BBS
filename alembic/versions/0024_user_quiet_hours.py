"""Add user_quiet_hours (per-user silent-DM window).

Revision ID: 0024
Revises: 0023
Create Date: 2026-11-10
"""

from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS user_quiet_hours ("
        "user_id INTEGER PRIMARY KEY, "
        "start_min INTEGER NOT NULL, "
        "end_min INTEGER NOT NULL, "
        "days TEXT NOT NULL)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS user_quiet_hours")
