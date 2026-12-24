import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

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


@pytest.fixture
def fresh_db(tmp_path):
    return tmp_path / "fresh.db"


def test_upgrade_head_succeeds_on_empty_database(fresh_db):
    result = _upgrade_head(fresh_db)
    assert result.returncode == 0, f"alembic upgrade head failed:\n{result.stderr}"

    conn = sqlite3.connect(fresh_db)
    try:
        versions = conn.execute("SELECT version_num FROM alembic_version").fetchall()
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()
    assert versions == [("0030",)], f"expected head 0030, got {versions}"
    assert {
        "treasury_subscribers",
        "bluearchive_subscribers",
        "booth_subscribers",
        "context_snapshots",
        "dm_failures",
    } <= tables
