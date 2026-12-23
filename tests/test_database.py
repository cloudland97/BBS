"""Unit tests for utils/database.py.

Covers: init_db.

The _use_temp_db autouse fixture in conftest.py redirects DB_PATH to a
per-test temp SQLite file and calls init_db() before each test.
"""


class TestInitDb:
    def test_every_schema_table_is_created(self):
        """Every CREATE TABLE in SCHEMA must actually land in sqlite_master —
        replaces separate per-table existence checks with one full-set check."""
        import re

        from utils.database import SCHEMA, get_db

        expected = set(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", SCHEMA))
        assert expected  # sanity: the regex still matches SCHEMA's shape

        with get_db() as conn:
            rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        actual = {row["name"] for row in rows}

        assert expected <= actual

    def test_init_db_is_idempotent(self):
        """Calling init_db a second time must not raise or drop existing rows."""
        from utils.database import init_db, get_db

        with get_db() as conn:
            conn.execute("INSERT INTO subscribers (user_id, mode) VALUES (1, 'all')")

        init_db()  # second call

        with get_db() as conn:
            count = conn.execute("SELECT COUNT(*) FROM subscribers").fetchone()[0]
        assert count == 1
