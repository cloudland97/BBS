"""Morning briefing subscriber management — city config + DB helpers."""

import json
import logging

from utils.database import get_db

logger = logging.getLogger(__name__)

# (display_name, station_name (AQICN uid key), kma_nx, kma_ny)
CITY_LIST: list[tuple[str, str, int, int]] = [
    ("서울 종로", "종로구", 60, 127),
    ("서울 강남", "강남구", 61, 125),
    ("서울 마포", "마포구", 59, 127),
    ("서울 성동", "성동구", 61, 127),
    ("서울 광진", "광진구", 62, 126),
    ("서울 노원", "노원구", 61, 129),
    ("서울 강서", "강서구", 58, 126),
    ("서울 송파", "송파구", 62, 126),
    ("인천 연수(송도)", "송도", 54, 123),
    ("인천 중구", "신흥", 54, 125),
    ("경기 수원", "인계동", 60, 121),
    ("경기 성남", "정자동", 63, 124),
    ("경기 고양", "행신동", 57, 128),
    ("경기 용인", "기흥", 62, 120),
    ("세종", "아름동", 66, 103),
    ("대전", "노은동", 67, 100),
    ("충북 청주", "복대동", 69, 107),
    ("대구", "만촌동", 89, 90),
    ("부산", "학장동", 97, 74),
    ("울산", "삼산동", 102, 84),
    ("광주", "평동", 58, 74),
    ("전북 전주", "효자동", 63, 89),
    ("강원 강릉", "초당동", 92, 131),
    ("제주", "이도동", 52, 38),
]

_CITY_MAP: dict[str, tuple[str, int, int]] = {
    name: (stn, nx, ny) for name, stn, nx, ny in CITY_LIST
}


DEFAULT_INTL_KEYS = ("kyoto", "qingdao")


def _parse_intl(raw: str | None) -> list[str]:
    if raw is None:
        return list(DEFAULT_INTL_KEYS)
    try:
        keys = json.loads(raw)
    except Exception as e:
        logger.warning("Failed to parse morning intl cities JSON: %s", e)
        return list(DEFAULT_INTL_KEYS)
    return [k for k in keys if isinstance(k, str)] if isinstance(keys, list) else []


def get_morning_intl(user_id: int) -> list[str]:
    """Return the user's world-city keys; the default pair when never chosen."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT intl_cities FROM morning_subscribers WHERE user_id = ?", (user_id,)
        ).fetchone()
    return _parse_intl(row["intl_cities"] if row else None)


def set_morning_intl(user_id: int, keys: list[str]) -> bool:
    """Save world cities for an existing briefing row; False when the user has no row yet."""
    with get_db() as conn:
        cur = conn.execute(
            "UPDATE morning_subscribers SET intl_cities = ? WHERE user_id = ?",
            (json.dumps(list(keys)), user_id),
        )
    return cur.rowcount > 0


def _parse_cities(raw: str) -> list:
    """Decode a stored city list; ValueError when it is not one, so no writer treats it as empty."""
    cities = json.loads(raw)
    if not isinstance(cities, list):
        raise ValueError(f"cities is {type(cities).__name__}, not a list")
    return cities


def _read_cities(user_id: int) -> list:
    """Stored cities, [] when there is no row; raises ValueError on a corrupt row."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT cities FROM morning_subscribers WHERE user_id = ?", (user_id,)
        ).fetchone()
    return _parse_cities(row["cities"]) if row else []


def get_morning_cities(user_id: int) -> list:
    """Subscribed city display names for the user; for display only, as a corrupt row reads as []."""
    try:
        return _read_cities(user_id)
    except ValueError as e:
        logger.error("Failed to parse morning cities JSON for user %s: %s", user_id, e)
        return []


def add_morning_city(user_id: int, display_name: str) -> None:
    """Add one city; raises on a corrupt row instead of overwriting it."""
    cities = _read_cities(user_id)
    if display_name not in cities:
        cities.append(display_name)
    cities_json = json.dumps(cities, ensure_ascii=False)
    with get_db() as conn:
        conn.execute(
            "INSERT INTO morning_subscribers (user_id, cities) VALUES (?, ?)"
            " ON CONFLICT(user_id) DO UPDATE SET cities = excluded.cities",
            (user_id, cities_json),
        )


def remove_morning_city(user_id: int, display_name: str) -> None:
    """Remove one city (the row goes with the last one); raises on a corrupt row."""
    cities = _read_cities(user_id)
    if display_name in cities:
        cities.remove(display_name)
    if not cities:
        with get_db() as conn:
            conn.execute("DELETE FROM morning_subscribers WHERE user_id = ?", (user_id,))
    else:
        cities_json = json.dumps(cities, ensure_ascii=False)
        with get_db() as conn:
            conn.execute(
                "UPDATE morning_subscribers SET cities = ? WHERE user_id = ?",
                (cities_json, user_id),
            )


def is_morning_subscriber(user_id: int) -> bool:
    return bool(get_morning_cities(user_id))


def get_all_morning_subscribers() -> dict:
    """Return {uid_str: {"cities": [...], "intl": [...]}} for all subscribers."""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT user_id, cities, intl_cities FROM morning_subscribers"
        ).fetchall()
    result = {}
    for row in rows:
        try:
            cities = _parse_cities(row["cities"])
        except ValueError as e:
            logger.error("Failed to parse morning cities JSON for user %s: %s", row["user_id"], e)
            cities = []
        if cities:
            result[str(row["user_id"])] = {
                "cities": cities,
                "intl": _parse_intl(row["intl_cities"]),
            }
    return result
