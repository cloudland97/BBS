"""Drop LLM-era leftovers: bot_settings table and write-only context snapshots.

`bot_settings` was a key/value store whose only consumer was the removed Ollama
model selector; no code references it any more.

`context_snapshots` stays, but only the `f1_alerted` type is ever read back
(loops/sports_f1.py uses it as the standings-delta baseline). The remaining
types were written by loops that had no reader, so their rows are unreachable
and are purged here.

Also drops the loop_health rows of the removed World Cup loops. The BBS-SCV
monitor alerts off every row in that table rather than off LOOP_REGISTRY, so
leaving them would emit "loop down" warnings for loops that no longer exist.

Revision ID: 0006
Revises: 0005
Create Date: 2026-07-21
"""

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
    # Data is not restorable, only the empty bot_settings shell: nothing read
    # its rows, the purged snapshot types have no reader, and the World Cup
    # loops they tracked no longer exist.
