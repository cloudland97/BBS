"""Add morning_subscribers.intl_cities (per-user world cities, JSON array of keys).

NULL means the default pair (kyoto, qingdao); "[]" means no world section.

Revision ID: 0025
Revises: 0024
Create Date: 2026-11-10
"""

from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # init_db()'s SCHEMA may already have created the table with this column.
    cols = [r[1] for r in op.get_bind().exec_driver_sql("PRAGMA table_info(morning_subscribers)")]
    if "intl_cities" not in cols:
        op.execute("ALTER TABLE morning_subscribers ADD COLUMN intl_cities TEXT")


def downgrade() -> None:
    op.execute("ALTER TABLE morning_subscribers DROP COLUMN intl_cities")
