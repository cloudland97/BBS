from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def _table_exists(name: str) -> bool:
    bind = op.get_bind()
    return (
        bind.exec_driver_sql(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        is not None
    )


def upgrade() -> None:
    op.execute("DROP TABLE IF EXISTS etf_subscribers")
    for table in ("loop_health", "loop_health_daily"):
        if _table_exists(table):
            op.execute(f"DELETE FROM {table} WHERE loop_id = 'etf_holdings_loop'")


def downgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS etf_subscribers (
            user_id INTEGER NOT NULL,
            fund TEXT NOT NULL,
            PRIMARY KEY (user_id, fund)
        )
    """)
