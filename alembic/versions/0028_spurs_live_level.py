from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def _has_live_level() -> bool | None:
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
