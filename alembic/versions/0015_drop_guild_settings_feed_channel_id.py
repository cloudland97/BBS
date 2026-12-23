"""Drop guild_settings.feed_channel_id; purge dead reer_* market dedup keys.

feed_channel_id has had no writer since the commit that removed it (7637b97);
db_storage.load_guild_settings still reads it into a dict, but nothing
downstream consumes that key. Both live rows hold a value equal to channel_id,
so no distinct data is lost. The reer_* keys under category 'market' were
written by reer_alert_loop, removed in 7c0cd99 (2026-05-22) when REER moved
into the inline /bbmk DM; the market category's age-pruner exemption is kept
for rate_* keys.

Revision ID: 0015
Revises: 0014
Create Date: 2026-09-14
"""

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # SQLite has supported DROP COLUMN since 3.35; this project runs 3.45.
    op.execute("ALTER TABLE guild_settings DROP COLUMN feed_channel_id")
    op.execute(
        "DELETE FROM notification_state WHERE category = 'market' AND state_key LIKE 'reer_%'"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE guild_settings ADD COLUMN feed_channel_id INTEGER")
    # reer_* rows are intentionally not restored: the loop that wrote them is gone.
