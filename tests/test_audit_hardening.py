"""Smaller hardening fixes from the 2026-09-06 audit.

- DB-03 the pubg PK rebuild must be one transaction
- DB-06 alembic must own the tables that only SCHEMA used to create
"""

import pytest
import importlib.util
import os
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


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

    def test_rebuild_is_a_no_op_when_the_pk_is_already_composite(self):
        from utils.database import _fix_pubg_subscribers_pk, get_connection

        conn = get_connection()
        conn.execute(
            "INSERT OR IGNORE INTO pubg_subscribers (user_id, account_id, nickname)"
            " VALUES (5, 'acc-5', 'nick-5')"
        )
        conn.commit()
        _fix_pubg_subscribers_pk(conn)
        row = conn.execute("SELECT nickname FROM pubg_subscribers WHERE user_id = 5").fetchone()
        assert row["nickname"] == "nick-5"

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

        try:
            _fix_pubg_subscribers_pk(_FailingProxy(conn))
        except sqlite3.OperationalError:
            pass

        rows = conn.execute("SELECT user_id FROM pubg_subscribers").fetchall()
        assert [r["user_id"] for r in rows] == [1]


# ---------------------------------------------------------------------------
# DB-06 — alembic owns the previously untracked tables
# ---------------------------------------------------------------------------


class TestMigration0013:
    def test_upgrade_creates_the_previously_untracked_tables(self, tmp_path):
        db = tmp_path / "m13.db"
        conn = sqlite3.connect(db)
        conn.execute(
            "CREATE TABLE notification_state (category TEXT, state_key TEXT, created_at TEXT)"
        )
        conn.execute("CREATE TABLE danawa_subscriptions (user_id INTEGER, product_code TEXT)")
        conn.commit()

        spec = importlib.util.spec_from_file_location(
            "migration_0013",
            os.path.join(
                os.path.dirname(__file__),
                "..",
                "alembic",
                "versions",
                "0013_catch_up_untracked_tables.py",
            ),
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        for statement in module._STATEMENTS:
            conn.execute(statement)
        conn.commit()

        names = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        conn.close()
        assert {
            "treasury_subscribers",
            "bluearchive_subscribers",
            "booth_subscribers",
            "context_snapshots",
            "dm_failures",
        } <= names

    def test_statements_are_idempotent(self, tmp_path):
        import importlib.util

        db = tmp_path / "m13b.db"
        conn = sqlite3.connect(db)
        conn.execute(
            "CREATE TABLE notification_state (category TEXT, state_key TEXT, created_at TEXT)"
        )
        conn.execute("CREATE TABLE danawa_subscriptions (user_id INTEGER, product_code TEXT)")
        conn.commit()

        spec = importlib.util.spec_from_file_location(
            "migration_0013b",
            os.path.join(
                os.path.dirname(__file__),
                "..",
                "alembic",
                "versions",
                "0013_catch_up_untracked_tables.py",
            ),
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        for _ in range(2):
            for statement in module._STATEMENTS:
                conn.execute(statement)
        conn.commit()
        conn.close()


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
