class TestInitDb:
    def test_init_db_is_idempotent(self):
        from utils.database import init_db, get_db

        with get_db() as conn:
            conn.execute("INSERT INTO subscribers (user_id, mode) VALUES (1, 'all')")

        init_db()

        with get_db() as conn:
            count = conn.execute("SELECT COUNT(*) FROM subscribers").fetchone()[0]
        assert count == 1
