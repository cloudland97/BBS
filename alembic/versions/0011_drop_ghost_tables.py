"""Drop tables no code references: portfolio, etf_holdings_subscribers, feedback.

- portfolio: the user-holdings feature was deleted from source long ago; the
  table (created by 0001) and its notification_state category were left behind
  with 0 rows.
- etf_holdings_subscribers: a pre-0009 single-column prototype of the ETF
  subscription table. Never present in tracked DDL, migrations or git history -
  created manually during development and superseded by etf_subscribers.
- feedback: defined in 0001 but never created on the production DB (which was
  alembic-stamped rather than replayed). Dropping it keeps fresh installs from
  carrying a table nothing uses.

Revision ID: 0011
Revises: 0010
Create Date: 2026-08-22
"""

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
    # Intentionally not recreated: these tables have no readers or writers.
    pass
