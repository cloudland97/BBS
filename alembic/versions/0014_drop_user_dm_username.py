from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE user_dm DROP COLUMN username")


def downgrade() -> None:
    op.execute("ALTER TABLE user_dm ADD COLUMN username TEXT NOT NULL DEFAULT ''")
