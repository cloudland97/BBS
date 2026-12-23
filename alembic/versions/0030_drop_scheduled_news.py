"""Drop the orphan scheduled_news table.

BBS-SCV created and owned it; that feature was removed there on 2026-11-08 and
neither repo has read or written the table since.

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-20
"""

from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DROP TABLE IF EXISTS scheduled_news")


def downgrade() -> None:
    # Not restorable: the rows are gone and nothing reads the table.
    pass
