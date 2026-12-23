from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def _has_kind() -> bool | None:
    bind = op.get_bind()
    cols = bind.exec_driver_sql("PRAGMA table_info(booth_subscribers)").fetchall()
    if not cols:
        return None
    return any(c[1] == "kind" for c in cols)


def upgrade() -> None:
    if _has_kind() is False:
        op.execute("ALTER TABLE booth_subscribers ADD COLUMN kind TEXT NOT NULL DEFAULT 'all'")


def downgrade() -> None:
    if _has_kind():
        op.execute("ALTER TABLE booth_subscribers DROP COLUMN kind")
