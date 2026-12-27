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


def test_upgrade_head_succeeds_on_empty_database(tmp_path):
    fresh_db = tmp_path / "fresh.db"
    result = _upgrade_head(fresh_db)
    assert result.returncode == 0, f"alembic upgrade head failed:\n{result.stderr}"

    conn = sqlite3.connect(fresh_db)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()
    assert {
        "treasury_subscribers",
        "bluearchive_subscribers",
        "booth_subscribers",
        "context_snapshots",
        "dm_failures",
    } <= tables
