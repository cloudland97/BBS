from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE guild_settings DROP COLUMN feed_channel_id")
    op.execute(
        "DELETE FROM notification_state WHERE category = 'market' AND state_key LIKE 'reer_%'"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE guild_settings ADD COLUMN feed_channel_id INTEGER")
