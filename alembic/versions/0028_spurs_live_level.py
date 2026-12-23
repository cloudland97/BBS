"""Add subscribers.live_level (all / key Spurs in-play alert level).

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-19
"""

from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def _has_live_level() -> bool | None:
    """None when the table is absent: init_db() creates it with the column on first boot."""
    bind = op.get_bind()
    cols = bind.exec_driver_sql("PRAGMA table_info(subscribers)").fetchall()
    if not cols:
        return None
    return any(c[1] == "live_level" for c in cols)


def upgrade() -> None:
    if _has_live_level() is False:
        op.execute("ALTER TABLE subscribers ADD COLUMN live_level TEXT NOT NULL DEFAULT 'all'")


def downgrade() -> None:
    if _has_live_level():
        op.execute("ALTER TABLE subscribers DROP COLUMN live_level")
