"""Alembic migration tests.

The bot runs `alembic upgrade head` at startup (bot.py) BEFORE init_db() creates
the non-migration tables, and it swallows failures with a warning. A migration
that assumes an init_db() table exists therefore fails silently on a fresh
database and blocks every later revision until the second restart. These tests
run the real migration chain against an empty DB to catch that.
"""

import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _upgrade_head(db_path: Path) -> subprocess.CompletedProcess:
    """Run `alembic upgrade head` against db_path in a subprocess.

    Alembic reads the URL from BBS_DB_URL (alembic/env.py); a subprocess keeps
    its global config out of the test session.
    """
    return subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT,
        env={
            "PATH": __import__("os").environ.get("PATH", ""),
            "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", ""),
            "BBS_DB_URL": f"sqlite:///{db_path.as_posix()}",
        },
        capture_output=True,
        text=True,
    )


@pytest.fixture
def fresh_db(tmp_path):
    return tmp_path / "fresh.db"


def test_upgrade_head_succeeds_on_empty_database(fresh_db):
    """A brand-new DB must reach head — migrations may not assume init_db() ran."""
    result = _upgrade_head(fresh_db)
    assert result.returncode == 0, f"alembic upgrade head failed:\n{result.stderr}"

    conn = sqlite3.connect(fresh_db)
    try:
        versions = conn.execute("SELECT version_num FROM alembic_version").fetchall()
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()
    assert versions == [("0030",)], f"expected head 0030, got {versions}"
    # Added by 0013: init_db() alone used to create these.
    assert {
        "treasury_subscribers",
        "bluearchive_subscribers",
        "booth_subscribers",
        "context_snapshots",
        "dm_failures",
    } <= tables


def test_0006_purges_dead_rows_but_keeps_f1_alerted(fresh_db):
    """0006 drops bot_settings and dead loop rows, preserving the f1_alerted baseline."""
    conn = sqlite3.connect(fresh_db)
    conn.executescript("""
        CREATE TABLE bot_settings (key TEXT PRIMARY KEY, value TEXT);
        INSERT INTO bot_settings VALUES ('ollama_model', 'bbs-bongbong');
        CREATE TABLE context_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            type TEXT NOT NULL,
            snapshot_date TEXT NOT NULL,
            data_json TEXT NOT NULL,
            UNIQUE(type, snapshot_date)
        );
        INSERT INTO context_snapshots (type, snapshot_date, data_json)
        VALUES ('f1_alerted', 'latest', '{}'),
               ('market', '2026-07-20', '{}'),
               ('spurs_result', '2026-07-20', '{}');
        CREATE TABLE loop_health (loop_id TEXT PRIMARY KEY, last_run TEXT);
        INSERT INTO loop_health VALUES ('wc_notify_loop', '2026-07-19T00:00:00'),
                                       ('notify_loop', '2026-07-21T00:00:00');
        CREATE TABLE loop_health_daily (loop_id TEXT, day TEXT);
        INSERT INTO loop_health_daily VALUES ('wc_result_loop', '2026-07-19'),
                                             ('notify_loop', '2026-07-21');
        CREATE TABLE notification_state (
            category TEXT NOT NULL,
            state_key TEXT NOT NULL,
            created_at TEXT
        );
        INSERT INTO notification_state (category, state_key)
        VALUES ('wc_result', 'wc_result:537327::final'),
               ('treasury', 'treasury:abc');
    """)
    conn.commit()
    conn.close()

    result = _upgrade_head(fresh_db)
    assert result.returncode == 0, f"alembic upgrade head failed:\n{result.stderr}"

    conn = sqlite3.connect(fresh_db)
    try:
        assert (
            conn.execute(
                "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='bot_settings'"
            ).fetchone()[0]
            == 0
        )
        snapshot_types = [r[0] for r in conn.execute("SELECT type FROM context_snapshots")]
        assert snapshot_types == ["f1_alerted"]
        assert [r[0] for r in conn.execute("SELECT loop_id FROM loop_health")] == ["notify_loop"]
        assert [r[0] for r in conn.execute("SELECT loop_id FROM loop_health_daily")] == [
            "notify_loop"
        ]
        # 0007: World Cup dedup keys have no ISO date, so nothing else ever removes them.
        assert [r[0] for r in conn.execute("SELECT category FROM notification_state")] == [
            "treasury"
        ]
    finally:
        conn.close()


def test_0015_drops_feed_channel_id_and_purges_reer_keys(fresh_db):
    """0015 drops the write-only feed_channel_id column and the reer_* dedup
    keys the retired reer_alert_loop left behind, keeping rate_* untouched."""
    conn = sqlite3.connect(fresh_db)
    conn.executescript("""
        CREATE TABLE guild_settings (
            guild_id INTEGER PRIMARY KEY,
            channel_id INTEGER,
            feed_channel_id INTEGER,
            feed_message_id INTEGER
        );
        INSERT INTO guild_settings VALUES (111, 222, 222, 333);
        CREATE TABLE notification_state (
            category TEXT NOT NULL,
            state_key TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            PRIMARY KEY (category, state_key)
        );
        INSERT INTO notification_state (category, state_key)
        VALUES ('market', 'reer_2024-01'),
               ('market', 'rate_bok_2.75_3.00_25.01.16'),
               ('notify', 'reer_keepme');
    """)
    conn.commit()
    conn.close()

    result = _upgrade_head(fresh_db)
    assert result.returncode == 0, f"alembic upgrade head failed:\n{result.stderr}"

    conn = sqlite3.connect(fresh_db)
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(guild_settings)")}
        assert "feed_channel_id" not in columns
        row = conn.execute(
            "SELECT channel_id, feed_message_id FROM guild_settings WHERE guild_id = 111"
        ).fetchone()
        assert row == (222, 333)

        keys = {
            r[0]
            for r in conn.execute(
                "SELECT state_key FROM notification_state WHERE category = 'market'"
            )
        }
        assert keys == {"rate_bok_2.75_3.00_25.01.16"}
        # The purge is scoped to the market category, not to the key prefix.
        other = {
            r[0]
            for r in conn.execute(
                "SELECT state_key FROM notification_state WHERE category = 'notify'"
            )
        }
        assert other == {"reer_keepme"}
    finally:
        conn.close()


def test_0016_drops_user_lang_and_purges_welcome_dm_keys(fresh_db):
    """0016 drops the dead user_lang table and purges welcome_dm dedup keys
    left behind by the welcome DM removed in c6c5b00."""
    conn = sqlite3.connect(fresh_db)
    conn.executescript("""
        CREATE TABLE user_lang (
            user_id INTEGER PRIMARY KEY,
            lang TEXT NOT NULL DEFAULT 'ko'
        );
        INSERT INTO user_lang VALUES (12345, 'ko');
        CREATE TABLE notification_state (
            category TEXT NOT NULL,
            state_key TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            PRIMARY KEY (category, state_key)
        );
        INSERT INTO notification_state (category, state_key)
        VALUES ('welcome_dm', '12345'),
               ('notify', 'keepme');
    """)
    conn.commit()
    conn.close()

    result = _upgrade_head(fresh_db)
    assert result.returncode == 0, f"alembic upgrade head failed:\n{result.stderr}"

    conn = sqlite3.connect(fresh_db)
    try:
        assert (
            conn.execute(
                "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='user_lang'"
            ).fetchone()[0]
            == 0
        )
        rows = {
            (r[0], r[1]) for r in conn.execute("SELECT category, state_key FROM notification_state")
        }
        assert rows == {("notify", "keepme")}
    finally:
        conn.close()
