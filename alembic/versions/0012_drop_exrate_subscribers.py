"""Drop exrate_subscribers: no UI, no loop, no command ever consumed it.

The 2026-08-26 audit (8c) found the table's CRUD was referenced only by its
own unit tests; the lone row was deleted then, but the table, DDL, CRUD and
tests were left behind. This migration removes the table; the code-side
removal happens in the same commit.

Revision ID: 0012
Revises: 0011
Create Date: 2026-08-27
"""

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DROP TABLE IF EXISTS exrate_subscribers")


def downgrade() -> None:
    # Intentionally not recreated: the table has no readers or writers.
    pass
