import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _upgrade_head(db_path: Path) -> subprocess.CompletedProcess:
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


def _columns(conn: sqlite3.Connection) -> dict[str, set[str]]:
    tables = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
        " AND name NOT LIKE 'sqlite_%' AND name != 'alembic_version'"
    )
    return {
        t: {r[1] for r in conn.execute(f"PRAGMA table_info({t})")} for (t,) in tables.fetchall()
    }


def test_upgrade_head_builds_the_schema_the_code_declares(tmp_path):
    from utils.database import SCHEMA

    fresh_db = tmp_path / "fresh.db"
    result = _upgrade_head(fresh_db)
    assert result.returncode == 0, f"alembic upgrade head failed:\n{result.stderr}"

    migrated = sqlite3.connect(fresh_db)
    declared = sqlite3.connect(tmp_path / "declared.db")
    try:
        declared.executescript(SCHEMA)
        assert _columns(migrated) == _columns(declared)
    finally:
        migrated.close()
        declared.close()
