"""F1DB circuit cards for the F1 race D-1 DM.
Source: F1DB (github.com/f1db/f1db, CC BY 4.0) latest-release sqlite; self-check label "F1DB"."""

import asyncio
import json
import logging
import os
import shutil
import sqlite3
import tempfile
import time
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import aiohttp

from utils.http_session import T_NORMAL, get_json_with_retry, get_session

logger = logging.getLogger(__name__)

CARDS_PATH = Path(__file__).parent.parent / "data" / "f1_circuit_cards.json"

_RELEASE_URL = "https://api.github.com/repos/f1db/f1db/releases/latest"
_ASSET_NAME = "f1db-sqlite.zip"
_DB_NAME = "f1db.db"
_HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/vnd.github+json"}
_SOURCE = "F1DB"
_DOWNLOAD_TIMEOUT = aiohttp.ClientTimeout(total=120)
_REFRESH_INTERVAL = 24 * 3600
_RETRY_AFTER_FAILURE = 3600
_ALERT_AFTER_S = 2 * _RETRY_AFTER_FAILURE
# f1db.db is ~74 MB (v2026.17.0); the cap rejects a decompression bomb in untrusted data.
_MAX_DB_BYTES = 512 * 1024 * 1024
_MAX_ZIP_BYTES = 64 * 1024 * 1024  # f1db-sqlite.zip is ~15.7 MB (v2026.17.0)
_QUERY_DEADLINE_SEC = 60
_CARD_SOURCE = "F1DB card"
# A missing card inside this window is a broken refresh, not a far-off race.
_EXPECT_AHEAD = timedelta(days=8)

_last_refresh: float | None = None


def _read_cards_file() -> dict | None:
    try:
        with open(CARDS_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        logger.warning("F1DB cards file unreadable: %s %s", type(e).__name__, e)
        return None
    return data if isinstance(data, dict) else None


def _build_cards(con: sqlite3.Connection, year: int) -> dict:
    cards = {}
    races = con.execute(
        "select r.id, r.date, r.circuit_id, r.circuit_layout_id, r.course_length, r.laps,"
        " r.distance, r.turns, c.full_name from race r join circuit c on c.id = r.circuit_id"
        " where r.year = ? order by r.round",
        (year,),
    ).fetchall()
    for race_id, race_date, circuit_id, layout_id, length, laps, distance, turns, name in races:
        first_year = con.execute(
            "select min(year) from race where circuit_id = ?", (circuit_id,)
        ).fetchone()[0]
        winner = con.execute(
            "select r.year, d.name from race r join race_result rr on rr.race_id = r.id"
            " join driver d on d.id = rr.driver_id"
            " where r.circuit_id = ? and r.year < ? and rr.position_number = 1"
            " order by r.year desc, r.date desc limit 1",
            (circuit_id, year),
        ).fetchone()
        record = con.execute(
            "select fl.time, d.name, r.year from fastest_lap fl join race r on r.id = fl.race_id"
            " join driver d on d.id = fl.driver_id"
            " where r.circuit_layout_id = ? and r.id <> ? and fl.time_millis is not null"
            " order by fl.time_millis asc limit 1",
            (layout_id, race_id),
        ).fetchone()
        cards[race_date] = {
            "name": name,
            "first_year": first_year,
            "laps": laps,
            "length_km": length,
            "distance_km": distance,
            "turns": turns,
            "lap_record": (
                {"time": record[0], "driver": record[1], "year": record[2]} if record else None
            ),
            "prev_winner": {"year": winner[0], "driver": winner[1]} if winner else None,
        }
    return cards


def _rebuild(blob: bytes, tag: str, year: int) -> int:
    """Extract f1db.db from the zip bytes, build this year's cards, write CARDS_PATH atomically."""
    with tempfile.TemporaryDirectory() as tmp:
        zip_path = os.path.join(tmp, _ASSET_NAME)
        db_path = os.path.join(tmp, _DB_NAME)
        with open(zip_path, "wb") as f:
            f.write(blob)
        with zipfile.ZipFile(zip_path) as zf:
            info = zf.getinfo(_DB_NAME)
            if info.file_size > _MAX_DB_BYTES:
                raise ValueError(f"{_DB_NAME} too large: {info.file_size}")
            with zf.open(info) as src, open(db_path, "wb") as dst:
                shutil.copyfileobj(src, dst)
        con = sqlite3.connect(f"{Path(db_path).as_uri()}?mode=ro", uri=True)
        deadline = time.monotonic() + _QUERY_DEADLINE_SEC
        # Untrusted schema: no SQL functions from views/triggers, abort runaway queries.
        con.execute("pragma trusted_schema=off")
        con.set_progress_handler(lambda: int(time.monotonic() > deadline), 10_000)
        try:
            cards = _build_cards(con, year)
        finally:
            con.close()
    if cards:
        CARDS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = CARDS_PATH.with_suffix(".json.tmp")
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump({"tag": tag, "year": year, "cards": cards}, f, ensure_ascii=False, indent=1)
        os.replace(tmp_path, CARDS_PATH)
    return len(cards)


async def refresh_f1db_cards() -> None:
    """Rebuild CARDS_PATH when F1DB publishes a new release; at most once per 24 h. Never raises."""
    global _last_refresh
    from utils.failure_alert import record_failure, record_success

    now = time.monotonic()
    if _last_refresh is not None and now - _last_refresh < _REFRESH_INTERVAL:
        return
    # Provisional stamp that expires in 1 h; only a clean pass below holds it for the full 24 h.
    _last_refresh = now - _REFRESH_INTERVAL + _RETRY_AFTER_FAILURE
    try:
        release = await get_json_with_retry(
            _RELEASE_URL,
            headers=_HEADERS,
            source=_SOURCE,
            attempts=2,
            backoff=5.0,
            timeout=T_NORMAL,
        )
        if not isinstance(release, dict):
            record_failure(_SOURCE, after_s=_ALERT_AFTER_S, detail="release JSON fetch failed")
            return
        tag = str(release.get("tag_name") or "")
        url = next(
            (
                a.get("browser_download_url")
                for a in release.get("assets") or []
                if isinstance(a, dict) and a.get("name") == _ASSET_NAME
            ),
            None,
        )
        if not tag or not url:
            logger.warning("F1DB release %r has no %s asset", tag, _ASSET_NAME)
            record_failure(
                _SOURCE, after_s=_ALERT_AFTER_S, detail=f"no {_ASSET_NAME} in release {tag!r}"
            )
            return
        year = datetime.now(timezone.utc).year
        stored = _read_cards_file()
        if stored is not None and stored.get("tag") == tag and stored.get("year") == year:
            _last_refresh = now
            record_success(_SOURCE)
            return
        async with get_session().get(url, headers=_HEADERS, timeout=_DOWNLOAD_TIMEOUT) as r:
            r.raise_for_status()
            if (r.content_length or 0) > _MAX_ZIP_BYTES:
                raise ValueError(f"{_ASSET_NAME} too large: {r.content_length}")
            buf = bytearray()
            async for chunk in r.content.iter_chunked(1 << 16):
                buf += chunk
                if len(buf) > _MAX_ZIP_BYTES:
                    raise ValueError(f"{_ASSET_NAME} exceeds {_MAX_ZIP_BYTES} bytes")
            blob = bytes(buf)
        count = await asyncio.to_thread(_rebuild, blob, tag, year)
        if count == 0:
            logger.warning("F1DB %s built zero cards", tag)
            record_failure(_SOURCE, after_s=_ALERT_AFTER_S, detail=f"zero cards built from {tag}")
            return
        _last_refresh = now
        record_success(_SOURCE)
        logger.info("F1DB cards refreshed: %s, %d races", tag, count)
    except Exception as e:
        logger.warning("F1DB refresh failed: %s %s", type(e).__name__, e)
        record_failure(_SOURCE, after_s=_ALERT_AFTER_S, detail=f"{type(e).__name__}: {e}")


def load_circuit_card(race_start_utc: datetime) -> dict | None:
    """Card whose F1DB race date is within +-1 day of *race_start_utc*, else None. Never raises."""
    from utils.failure_alert import record_failure, record_success

    try:
        data = _read_cards_file()
        if data is None:
            logger.warning("F1DB cards file missing or unreadable: %s", CARDS_PATH)
            data = {}
        race_day = race_start_utc.astimezone(timezone.utc).date()
        for key, card in (data.get("cards") or {}).items():
            try:
                card_day = date.fromisoformat(key)
            except (TypeError, ValueError):
                continue
            if abs((card_day - race_day).days) <= 1 and isinstance(card, dict):
                record_success(_CARD_SOURCE)
                return card
        now = datetime.now(timezone.utc)
        if now <= race_start_utc <= now + _EXPECT_AHEAD:
            logger.warning("F1DB: no card for %s", race_day)
            record_failure(_CARD_SOURCE, after_s=0, detail=f"no card for {race_day}")
        return None
    except Exception as e:
        logger.warning("F1DB card load failed: %s %s", type(e).__name__, e)
        return None


def format_circuit_card(card: dict) -> str:
    """Circuit card block for the F1 race D-1 DM."""
    from utils.i18n import t as _t

    facts = " · ".join(
        [
            _t("f1_card_first").format(year=card.get("first_year")),
            f"{card.get('laps')}{_t('f1_laps_unit')}",
            f"{card.get('length_km')}km",
            _t("f1_card_total").format(km=card.get("distance_km")),
        ]
    )
    lines = [f"🏟 **{card.get('name', '')}**", facts]
    record = card.get("lap_record")
    if record:
        lines.append(
            f"{_t('f1_card_lap_record')} {record['time']} · {record['driver']} ({record['year']})"
        )
    winner = card.get("prev_winner")
    if winner:
        lines.append(f"{_t('f1_card_prev_winner')} {winner['driver']} ({winner['year']})")
    return "\n".join(lines)
