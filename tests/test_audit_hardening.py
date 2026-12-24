import pytest


class TestLiveDbGuard:
    def test_a_scratch_process_is_refused(self, monkeypatch):
        import utils.database as db

        monkeypatch.delenv("BBS_ALLOW_LIVE_DB", raising=False)
        monkeypatch.setattr(db.sys, "argv", ["-"])
        with pytest.raises(RuntimeError):
            db._guard_live_db(db._LIVE_DB_PATH)
