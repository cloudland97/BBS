"""Drop user_dm.username: written on every logged DM, never read.

The 2026-09-11 audit found the column write-only. It held a Discord display
name next to the DM text, so it was stored personal data with no consumer.
The live table had 0 rows when this ran, so nothing is being discarded here;
the code-side removal happens in the same commit.

Revision ID: 0014
Revises: 0013
Create Date: 2026-09-11
"""

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # SQLite has supported DROP COLUMN since 3.35; this project runs 3.45.
    op.execute("ALTER TABLE user_dm DROP COLUMN username")


def downgrade() -> None:
    op.execute("ALTER TABLE user_dm ADD COLUMN username TEXT NOT NULL DEFAULT ''")
