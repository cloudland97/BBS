"""Drop alert_time column from morning_subscribers.

Loop is fixed at 08:00 KST — per-user alert time is no longer needed.

Revision ID: 0002
Revises: 0001
Create Date: 2026-04-17
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("morning_subscribers") as batch_op:
        batch_op.drop_column("alert_time")


def downgrade() -> None:
    with op.batch_alter_table("morning_subscribers") as batch_op:
        batch_op.add_column(sa.Column("alert_time", sa.Text(), nullable=True))
