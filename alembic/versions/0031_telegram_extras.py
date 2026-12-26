from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None

_COLUMNS = (("subscribers", "transfer_news"), ("market_subscribers", "kr_brief"))


def _has_column(table: str, column: str) -> bool | None:
    bind = op.get_bind()
    cols = bind.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()
    if not cols:
        return None
    return any(c[1] == column for c in cols)


def upgrade() -> None:
    for table, column in _COLUMNS:
        if _has_column(table, column) is False:
            op.execute(f"ALTER TABLE {table} ADD COLUMN {column} INTEGER NOT NULL DEFAULT 1")


def downgrade() -> None:
    for table, column in _COLUMNS:
        if _has_column(table, column):
            op.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
