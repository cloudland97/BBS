"""Add tarkov_subscribers (Escape from Tarkov news and server-status DM subscribers).

Revision ID: 0021
Revises: 0020
Create Date: 2026-11-10
"""

from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE TABLE IF NOT EXISTS tarkov_subscribers (user_id INTEGER PRIMARY KEY)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS tarkov_subscribers")
