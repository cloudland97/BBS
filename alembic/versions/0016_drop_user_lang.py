"""Drop user_lang; purge welcome_dm notification_state keys.

user_lang had 3 live rows, all 'ko' — every user is Korean, so per-user
language selection is dead. welcome_dm notification_state keys belong to
the welcome DM removed in c6c5b00.

Revision ID: 0016
Revises: 0015
Create Date: 2026-09-14
"""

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
    # welcome_dm rows intentionally not restored: the DM flow that wrote them is gone.
