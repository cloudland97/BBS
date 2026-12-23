from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE TABLE IF NOT EXISTS epic_subscribers (user_id INTEGER PRIMARY KEY)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS epic_subscribers")
