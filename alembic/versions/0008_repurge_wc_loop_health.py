"""Re-purge the World Cup loop_health rows that the old process wrote back.

0006 removed these, but the bot running at the time still had the pre-removal
code in memory and recorded wc_notify_loop and wc_result_loop once more before
it stopped. Now that the process has been restarted on code without those
loops, nothing can re-create them, so this pass is final.

Revision ID: 0008
Revises: 0007
Create Date: 2026-07-21
"""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

_DEAD_LOOPS = ("wc_notify_loop", "wc_result_loop")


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
    # Not restorable, and pointless: the loops these rows tracked no longer exist.
    pass
