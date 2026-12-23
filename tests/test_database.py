"""Unit tests for utils/database.py.

Covers: init_db.

The _use_temp_db autouse fixture in conftest.py redirects DB_PATH to a
per-test temp SQLite file and calls init_db() before each test.
"""


class TestInitDb:
    def test_init_db_is_idempotent(self):
        """Calling init_db a second time must not raise or drop existing rows."""
        from utils.database import init_db, get_db

        with get_db() as conn:
            conn.execute("INSERT INTO subscribers (user_id, mode) VALUES (1, 'all')")

        init_db()  # second call

        with get_db() as conn:
            count = conn.execute("SELECT COUNT(*) FROM subscribers").fetchone()[0]
        assert count == 1
