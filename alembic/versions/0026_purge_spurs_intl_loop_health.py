"""Purge loop_health rows of the removed spurs_intl_loop.

The BBS-SCV monitor alerts off every row in loop_health rather than off
LOOP_REGISTRY, so a stale row emits "no response" warnings every cooldown.
This runs on the first boot of code without that loop, so nothing can
re-create the row afterwards.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-17
"""

from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None

_DEAD_LOOPS = ("spurs_intl_loop",)


def _table_exists(name: str) -> bool:
    """loop_health is created by init_db(), which runs after alembic on boot."""
    bind = op.get_bind()
    return (
        bind.exec_driver_sql(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        is not None
    )


def upgrade() -> None:
    dead = ", ".join(f"'{loop_id}'" for loop_id in _DEAD_LOOPS)
    for table in ("loop_health", "loop_health_daily"):
        if _table_exists(table):
            op.execute(f"DELETE FROM {table} WHERE loop_id IN ({dead})")


def downgrade() -> None:
    # Not restorable, and pointless: the loop these rows tracked no longer exists.
    pass
