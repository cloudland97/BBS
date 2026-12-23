"""Purge the World Cup result dedup keys left by the removed wc_result_loop.

`cleanup_old_state` only drops keys containing an ISO timestamp, and these keys
look like `wc_result:537327::final` — no date, no matching category cleanup — so
they would sit in notification_state forever now that the loop is gone.

0006 could not cover this: it had already been applied to the live database by
the time these rows were found.

Revision ID: 0007
Revises: 0006
Create Date: 2026-07-21
"""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def _table_exists(name: str) -> bool:
    """notification_state is created by init_db(), which runs after alembic on boot."""
    bind = op.get_bind()
    return (
        bind.exec_driver_sql(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        is not None
    )


def upgrade() -> None:
    if _table_exists("notification_state"):
        op.execute("DELETE FROM notification_state WHERE category = 'wc_result'")


def downgrade() -> None:
    # Not restorable, and pointless to restore: the loop that read these keys is gone.
    pass
