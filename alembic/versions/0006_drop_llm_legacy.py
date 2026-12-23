from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

# Tables below are created by utils/database.py init_db(), which runs AFTER
# alembic on boot — so on a fresh DB they do not exist yet and must be guarded.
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
    op.execute("DROP TABLE IF EXISTS bot_settings")

    if _table_exists("context_snapshots"):
        op.execute("DELETE FROM context_snapshots WHERE type <> 'f1_alerted'")

    dead = ", ".join(f"'{loop_id}'" for loop_id in _DEAD_LOOPS)
    for table in ("loop_health", "loop_health_daily"):
        if _table_exists(table):
            op.execute(f"DELETE FROM {table} WHERE loop_id IN ({dead})")


def downgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS bot_settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)
