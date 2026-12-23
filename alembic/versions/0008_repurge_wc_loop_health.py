from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

_DEAD_LOOPS = ("wc_notify_loop", "wc_result_loop")


def _table_exists(name: str) -> bool:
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
    pass
