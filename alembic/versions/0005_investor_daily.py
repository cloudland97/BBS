from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS investor_daily (
            trade_date TEXT NOT NULL,
            market TEXT NOT NULL,
            retail INTEGER NOT NULL DEFAULT 0,
            foreign_inv INTEGER NOT NULL DEFAULT 0,
            institutional INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (trade_date, market)
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS idx_investor_daily_date ON investor_daily(trade_date)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS investor_daily")
