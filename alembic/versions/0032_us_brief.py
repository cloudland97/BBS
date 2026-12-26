from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def _has_us_brief() -> bool | None:
    bind = op.get_bind()
    cols = bind.exec_driver_sql("PRAGMA table_info(market_subscribers)").fetchall()
    if not cols:
        return None
    return any(c[1] == "us_brief" for c in cols)


def upgrade() -> None:
    if _has_us_brief() is False:
        op.execute("ALTER TABLE market_subscribers ADD COLUMN us_brief INTEGER NOT NULL DEFAULT 1")


def downgrade() -> None:
    if _has_us_brief():
        op.execute("ALTER TABLE market_subscribers DROP COLUMN us_brief")
