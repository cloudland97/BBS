"""The pubg PK rebuild must be one transaction; scratch scripts must not open the live DB."""

import sqlite3

import pytest


class TestPubgPkRebuild:
    def _legacy_table(self, conn):
        conn.execute("DROP TABLE IF EXISTS pubg_subscribers")
        conn.execute(
            "CREATE TABLE pubg_subscribers ("
            " user_id INTEGER PRIMARY KEY,"
            " account_id TEXT NOT NULL,"
            " nickname TEXT NOT NULL,"
            " season_snapshot_json TEXT NOT NULL DEFAULT '{}')"
        )
        conn.execute(
            "INSERT INTO pubg_subscribers (user_id, account_id, nickname)"
            " VALUES (1, 'acc-1', 'nick-1')"
        )
        conn.commit()

    def test_rebuild_moves_to_the_composite_primary_key(self):
        from utils.database import _fix_pubg_subscribers_pk, get_connection

        conn = get_connection()
        self._legacy_table(conn)
        _fix_pubg_subscribers_pk(conn)

        ddl = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='pubg_subscribers'"
        ).fetchone()["sql"]
        assert "PRIMARY KEY (user_id, account_id)" in ddl.replace("\n", " ")

    def test_existing_rows_survive_the_rebuild(self):
        from utils.database import _fix_pubg_subscribers_pk, get_connection

        conn = get_connection()
        self._legacy_table(conn)
        _fix_pubg_subscribers_pk(conn)

        rows = conn.execute("SELECT user_id, nickname FROM pubg_subscribers").fetchall()
        assert [(r["user_id"], r["nickname"]) for r in rows] == [(1, "nick-1")]

    def test_a_failed_rebuild_leaves_the_table_intact(self):
        """The old executescript committed between steps, so a failure after
        DROP TABLE destroyed every PUBG subscription. sqlite3.Connection does not
        allow patching execute, so the failure is injected with a proxy."""
        from utils.database import _fix_pubg_subscribers_pk, get_connection

        conn = get_connection()
        self._legacy_table(conn)

        class _FailingProxy:
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, name):
                return getattr(self._inner, name)

            @property
            def in_transaction(self):
                return self._inner.in_transaction

            def execute(self, sql, *args):
                if sql.startswith("ALTER TABLE pubg_subscribers_new"):
                    raise sqlite3.OperationalError("simulated failure")
                return self._inner.execute(sql, *args)

        with pytest.raises(sqlite3.OperationalError):
            _fix_pubg_subscribers_pk(_FailingProxy(conn))

        rows = conn.execute("SELECT user_id FROM pubg_subscribers").fetchall()
        assert [r["user_id"] for r in rows] == [1]


# ---------------------------------------------------------------------------
# Live-database guard: scratch scripts must not reach data/bbs.db
# ---------------------------------------------------------------------------


class TestLiveDbGuard:
    def test_a_scratch_process_is_refused(self, monkeypatch):
        import utils.database as db

        monkeypatch.delenv("BBS_ALLOW_LIVE_DB", raising=False)
        monkeypatch.setattr(db.sys, "argv", ["-"])
        with pytest.raises(RuntimeError):
            db._guard_live_db(db._LIVE_DB_PATH)
