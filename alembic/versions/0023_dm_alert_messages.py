from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS dm_alert_messages ("
        "message_id INTEGER PRIMARY KEY, "
        "user_id INTEGER NOT NULL, "
        "source TEXT NOT NULL, "
        "sent_at TEXT NOT NULL DEFAULT (datetime('now')))"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS dm_alert_messages")
