from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DELETE FROM notification_state WHERE category = 'portfolio'")
    op.execute("DROP TABLE IF EXISTS portfolio")
    op.execute("DROP TABLE IF EXISTS etf_holdings_subscribers")
    op.execute("DROP INDEX IF EXISTS idx_feedback_created_at")
    op.execute("DROP TABLE IF EXISTS feedback")


def downgrade() -> None:
    pass
