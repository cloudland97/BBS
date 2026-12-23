from alembic import op

revision = "0007"
down_revision = "0006"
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
    if _table_exists("notification_state"):
        op.execute("DELETE FROM notification_state WHERE category = 'wc_result'")


def downgrade() -> None:
    pass
