"""Add kor_nt_subscribers (South Korea national team DM subscribers).

Revision ID: 0020
Revises: 0019
Create Date: 2026-11-10
"""

from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE TABLE IF NOT EXISTS kor_nt_subscribers (user_id INTEGER PRIMARY KEY)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS kor_nt_subscribers")
