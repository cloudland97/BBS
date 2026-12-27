import pytest


def test_init_db_is_idempotent():
    from utils.database import get_db, init_db

    with get_db() as conn:
        conn.execute("INSERT INTO subscribers (user_id, mode) VALUES (1, 'all')")

    init_db()

    with get_db() as conn:
        count = conn.execute("SELECT COUNT(*) FROM subscribers").fetchone()[0]
    assert count == 1


def test_a_scratch_process_is_refused_the_live_database(monkeypatch):
    import utils.database as db

    monkeypatch.delenv("BBS_ALLOW_LIVE_DB", raising=False)
    monkeypatch.setattr(db.sys, "argv", ["-"])
    with pytest.raises(RuntimeError):
        db._guard_live_db(db._LIVE_DB_PATH)
