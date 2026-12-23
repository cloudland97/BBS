import json
import logging
from pathlib import Path

_S: dict[str, str] = json.loads((Path(__file__).parent / "i18n.json").read_text(encoding="utf-8"))


_missing_reported: set[str] = set()


def t(key: str) -> str:
    value = _S.get(key)
    if not value:
        if key not in _missing_reported:
            _missing_reported.add(key)
            logging.getLogger(__name__).warning("i18n key missing: %s", key)
        return key
    return value


def weekday_ko(dt) -> str:
    return t(f"weekday_{dt.weekday()}")
