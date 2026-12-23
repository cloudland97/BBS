"""Drop the data kept after the Danawa and whale removals (operator decision 2026-11-02).

Drops danawa_subscriptions and whale_subscribers, and deletes the whale and
danawa_daily dedup keys from notification_state.

Revision ID: 0019
Revises: 0018
Create Date: 2026-11-02
"""

from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def _table_exists(name: str) -> bool:
    bind = op.get_bind()
    return (
        bind.exec_driver_sql(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        is not None
    )


def upgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_danawa_subscriptions_user_id")
    op.execute("DROP TABLE IF EXISTS danawa_subscriptions")
    op.execute("DROP TABLE IF EXISTS whale_subscribers")
    if _table_exists("notification_state"):
        op.execute("DELETE FROM notification_state WHERE category IN ('whale', 'danawa_daily')")


def downgrade() -> None:
    # Empty tables only: the dropped rows are not restorable.
    op.execute("CREATE TABLE IF NOT EXISTS whale_subscribers (user_id INTEGER PRIMARY KEY)")
    op.execute("""
        CREATE TABLE IF NOT EXISTS danawa_subscriptions (
            user_id INTEGER NOT NULL,
            product_code TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            last_price INTEGER DEFAULT 0,
            subscribed_price INTEGER DEFAULT 0,
            alert_mode TEXT NOT NULL DEFAULT 'on_drop',
            target_price INTEGER,
            PRIMARY KEY (user_id, product_code)
        )
    """)
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_danawa_subscriptions_user_id"
        " ON danawa_subscriptions(user_id)"
    )
