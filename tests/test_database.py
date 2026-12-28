from datetime import datetime, timedelta

import pytest

import utils.database as db
from config import KST
from utils.db_storage import mark_notification_sent


def test_boot_and_cleanup_keep_every_key_that_still_blocks_a_resend():
    now = datetime.now(KST)
    recent = {
        ("market", f"{now:%Y-%m-%d}:15:35"),
        ("ark", f"{now - timedelta(days=3):%Y-%m-%d}"),
        ("result", f"spurs_result:m1:{now - timedelta(days=6):%Y-%m-%dT%H:%M:%S}+09:00"),
        ("notify", "dropped:m1"),
    }
    exempt = "lockdown treasury market bluearchive tarkov epic disaster telegram".split()
    ageless = {(category, "undated") for category in exempt}
    expired = {
        ("market", "2020-01-01:15:35"),
        ("ark", "2020-01-01"),
        ("result", "spurs_result:m1:2020-01-01T00:00:00+09:00"),
        ("booth", "undated"),
    }
    for key in recent | ageless | expired:
        mark_notification_sent(*key)
    with db.get_db() as conn:
        conn.execute("INSERT INTO subscribers (user_id, mode) VALUES (1, 'all')")
        conn.execute(
            "UPDATE notification_state SET created_at = '2020-01-01 00:00:00'"
            " WHERE state_key = 'undated'"
        )

    db.init_db()
    db.prune_dated_notification_keys()
    db.cleanup_daily_notification_state()
    db.cleanup_event_notification_state()

    with db.get_db() as conn:
        left = conn.execute("SELECT category, state_key FROM notification_state").fetchall()
        subscribers = conn.execute("SELECT COUNT(*) FROM subscribers").fetchone()[0]
    assert {tuple(row) for row in left} == recent | ageless
    assert subscribers == 1


def test_a_scratch_process_is_refused_the_live_database(monkeypatch):
    monkeypatch.delenv("BBS_ALLOW_LIVE_DB", raising=False)
    monkeypatch.setattr(db.sys, "argv", ["-"])
    with pytest.raises(RuntimeError):
        db._guard_live_db(db._LIVE_DB_PATH)
