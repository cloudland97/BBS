from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DROP TABLE IF EXISTS user_lang")
    op.execute("DELETE FROM notification_state WHERE category = 'welcome_dm'")


def downgrade() -> None:
    op.execute(
        "CREATE TABLE user_lang (user_id INTEGER PRIMARY KEY, lang TEXT NOT NULL DEFAULT 'ko')"
    )
