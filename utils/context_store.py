import json
import logging

from utils.database import get_db

logger = logging.getLogger(__name__)


def save_snapshot(type_: str, snapshot_date: str, data: dict) -> None:
    try:
        with get_db() as conn:
            conn.execute(
                "INSERT INTO context_snapshots (type, snapshot_date, data_json)"
                " VALUES (?, ?, ?)"
                " ON CONFLICT(type, snapshot_date) DO UPDATE SET data_json=excluded.data_json",
                (type_, snapshot_date, json.dumps(data, ensure_ascii=False)),
            )
    except Exception as e:
        logger.warning("context_store.save_snapshot(%s %s): %s", type_, snapshot_date, e)


def get_snapshots(type_: str, days: int) -> list[dict]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT snapshot_date, data_json FROM context_snapshots"
            " WHERE type=? ORDER BY snapshot_date DESC LIMIT ?",
            (type_, days),
        ).fetchall()
    return [{"date": r["snapshot_date"], **json.loads(r["data_json"])} for r in rows]
