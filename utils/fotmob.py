"""Korean team/player name mapping and odds helpers.
No FotMob API calls: it began rejecting unsigned requests (2026-12-17)."""

import json
import logging
import re
import unicodedata
from pathlib import Path

logger = logging.getLogger(__name__)


# UK/US-licensed books whose name may appear in a DM; for anything else (offshore books, renamed keys)
# the odds line is dropped, so a partner change can never surface an offshore brand.
_LICENSED_BOOKS = (
    ("bet365", "bet365"),
    ("betfair", "Betfair"),
    ("william hill", "William Hill"),
    ("williamhill", "William Hill"),
    ("sky bet", "Sky Bet"),
    ("skybet", "Sky Bet"),
    ("sky_bet", "Sky Bet"),
    ("paddy power", "Paddy Power"),
    ("paddypower", "Paddy Power"),
    ("betfred", "Betfred"),
    ("ladbrokes", "Ladbrokes"),
    ("coral", "Coral"),
    ("draftkings", "DraftKings"),
    ("fanduel", "FanDuel"),
    ("betmgm", "BetMGM"),
    ("caesars", "Caesars"),
    ("espn bet", "ESPN BET"),
)


def licensed_book_name(raw: str) -> str | None:
    """Short display name when *raw* starts with an allowlisted licensed book, else None (neutral)."""
    # Whole-word match on the part before "_", so "bet365xyz" or "CoralBet" never borrow a licensed name.
    low = raw.split("_")[0].strip().lower() if "sky_bet" not in raw.lower() else "sky bet"
    return next((n for key, n in _LICENSED_BOOKS if low == key or low.startswith(key + " ")), None)


def implied_pct(odds) -> tuple[int, int, int] | None:
    """Margin-removed win/draw/win percentages summing to 100 (largest remainder)."""
    try:
        inv = [1 / float(o) for o in odds]
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    if len(inv) != 3:
        return None
    raw = [x / sum(inv) * 100 for x in inv]
    out = [int(r) for r in raw]
    for i in sorted(range(3), key=lambda i: raw[i] - out[i], reverse=True)[: 100 - sum(out)]:
        out[i] += 1
    return out[0], out[1], out[2]


_TEAM_KO_PATH = Path(__file__).with_name("team_names_ko.json")
_team_ko: dict[str, str] = {}
_team_ko_mtime: float | None = None


def ko_team_name(name: str) -> str:
    """Short Korean team name from utils/team_names_ko.json (re-read on change); the input when unlisted."""
    global _team_ko, _team_ko_mtime
    try:
        mtime = _TEAM_KO_PATH.stat().st_mtime
        if mtime != _team_ko_mtime:
            data = json.loads(_TEAM_KO_PATH.read_text(encoding="utf-8"))
            _team_ko = data if isinstance(data, dict) else {}
            _team_ko_mtime = mtime
    except (OSError, ValueError) as e:
        logger.warning("team_names_ko.json unreadable: %s %s", type(e).__name__, e)
        return name
    return _team_ko.get(name, name)


# Spurs first: its hand-picked names win when both files list a player.
_PLAYER_KO_PATHS = (
    Path(__file__).with_name("spurs_names_ko.json"),
    Path(__file__).with_name("pl_names_ko.json"),
)
_player_ko: dict[str, str] = {}
_player_ko_surnames: dict[str, list[tuple[str, str]]] = {}
_spurs_mononyms: dict[str, str] = {}
_player_ko_mtimes: tuple[float, ...] | None = None
_NON_DECOMPOSING = str.maketrans({"ø": "o", "æ": "ae", "ł": "l", "đ": "d", "ð": "d", "ß": "ss"})


def _name_key(name: str) -> str:
    folded = unicodedata.normalize("NFKD", name.casefold().translate(_NON_DECOMPOSING))
    folded = "".join(c for c in folded if not unicodedata.combining(c))
    return " ".join(re.sub(r"[-.'‘’]", " ", folded).split())


def _load_name_table(path: Path) -> dict[str, str]:
    # Per file, so a missing or broken league table never blanks the Spurs names.
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        logger.warning("%s unreadable: %s %s", path.name, type(e).__name__, e)
        return {}
    if not isinstance(data, dict):
        logger.warning("%s is not a JSON object", path.name)
        return {}
    return {
        _name_key(k): v for k, v in data.items() if isinstance(k, str) and isinstance(v, str) and v
    }


def _reload_player_ko() -> None:
    global _player_ko, _player_ko_surnames, _spurs_mononyms
    spurs, league = (_load_name_table(p) for p in _PLAYER_KO_PATHS)
    _player_ko = {**league, **spurs}
    _spurs_mononyms = {k: v for k, v in spurs.items() if " " not in k}
    _player_ko_surnames = {}
    for k, v in _player_ko.items():
        first, _, last = k.rpartition(" ")
        _player_ko_surnames.setdefault(last, []).append(((first or last).split(" ", 1)[0], v))


def ko_player_name(name: str) -> str:
    """Short Korean name of a Premier League player (utils/*_names_ko.json); the input when unlisted."""
    global _player_ko_mtimes
    try:
        mtimes = tuple(p.stat().st_mtime if p.exists() else 0.0 for p in _PLAYER_KO_PATHS)
        if mtimes != _player_ko_mtimes:
            _reload_player_ko()
            _player_ko_mtimes = mtimes
        key = _name_key(name)
        if not key:
            return name
        if key in _player_ko:
            return _player_ko[key]
        first, _, last = key.rpartition(" ")
        # Surname fallback needs the given name's initial (or its first two letters,
        # which admits Andy/Andrew and Mykhailo/Mykhaylo but not Rico/Reece), so
        # "Pablo Fernandez" never borrows Enzo Fernández's name; a bare surname must be unambiguous.
        given = first.split(" ", 1)[0]
        cands = {
            v
            for f, v in _player_ko_surnames.get(last, ())
            if not given or f.startswith(given) or given[:2] == f[:2]
        }
        if len(cands) == 1:
            return cands.pop()
        # Spurs mononyms ("Sávio") arrive as the first token of a longer legal name.
        return _spurs_mononyms.get(key.split(" ", 1)[0], name)
    except (OSError, ValueError, AttributeError, TypeError) as e:
        logger.warning("player name table unreadable: %s %s", type(e).__name__, e)
        return name
