import json
import logging
from collections.abc import Iterable
from pathlib import Path

logger = logging.getLogger(__name__)

_PATH = Path(__file__).with_name("ark_names_ko.json")


def _load() -> dict[str, str]:
    try:
        data = json.loads(_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        logger.warning("ark_names_ko.json unreadable: %s %s", type(e).__name__, e)
        return {}
    return data if isinstance(data, dict) else {}


_NAMES = _load()


def _lookup(ticker: str) -> str | None:
    # The feed sends exchange-suffixed forms ("ARCT UQ") for the same company.
    return _NAMES.get(ticker) or _NAMES.get(ticker.split(" ", 1)[0])


def ark_name_ko(ticker: str) -> str:
    """Korean company name from utils/ark_names_ko.json; the ticker itself when unlisted."""
    return _lookup(ticker) or ticker


def unknown_ark_tickers(tickers: Iterable[str]) -> list[str]:
    """Sorted unique tickers without a Korean name, for the scheduled send path to report."""
    return sorted({t for t in tickers if t and t != "?" and _lookup(t) is None})
