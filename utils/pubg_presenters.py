import asyncio

from utils import pubg_fetch
from utils.cache import SingleFlight, TTLKeyCache
from utils.cards import Card
from utils.i18n import t as _t
from utils.pubg_fetch import (
    PUBG_API_ERROR,
    fetch_pubg_match_participant,
    fetch_pubg_player,
    fetch_pubg_season_stats,
    pubg_wait_seconds,
)
from utils.pubg_format import format_pubg_recent_summary, format_pubg_stats

_result_cache = TTLKeyCache(600)
_result_flight = SingleFlight()
_PANEL_WAIT_S = 10

_ERROR_ICONS = {"api_error": "\u26a0\ufe0f ", "not_found": "\u274c ", "stats_error": "\u274c "}
_ERROR_KEYS = {
    "api_error": "pubg_api_error",
    "not_found": "pubg_not_found",
    "stats_error": "pubg_stats_error",
}


async def fetch_and_format_pubg(
    nickname: str,
    api_key: str,
    *,
    player: dict | None = None,
) -> tuple[str | None, Card | None]:
    key = nickname.casefold()
    cached = _result_cache.get(key)
    if cached is not None:
        return cached
    if pubg_wait_seconds(3) > 5:
        return "rate_limited", None

    async def _work():
        throttled_before = pubg_fetch.rate_limited_count
        result = await _fetch_and_format_uncached(nickname, api_key, player=player)
        if result[0] is None and pubg_fetch.rate_limited_count == throttled_before:
            _result_cache.set(key, result)
        return result

    try:
        return await asyncio.wait_for(_result_flight.run(key, _work), _PANEL_WAIT_S)
    except TimeoutError:
        return "rate_limited", None


async def _fetch_and_format_uncached(
    nickname: str, api_key: str, *, player: dict | None = None
) -> tuple[str | None, Card | None]:
    if player is None:
        player = await fetch_pubg_player(nickname, api_key)
    if player is PUBG_API_ERROR:
        return ("rate_limited" if pubg_wait_seconds() > 0 else "api_error"), None
    if not player:
        return "not_found", None

    async def _recent() -> list:
        results = await asyncio.gather(
            *[
                fetch_pubg_match_participant(mid, player["account_id"], api_key)
                for mid in player["match_ids"][:10]
            ]
        )
        return [r for r in results if r is not None]

    stats, recent = await asyncio.gather(
        fetch_pubg_season_stats(player["account_id"], api_key), _recent()
    )
    if not stats:
        return ("rate_limited" if pubg_wait_seconds() > 0 else "stats_error"), None

    recent_section = format_pubg_recent_summary(recent, stats["normal"], stats["ranked"])
    return None, format_pubg_stats(
        stats["normal"], stats["ranked"], player["nickname"], recent_section
    )


def pubg_error_text(error_type: str) -> str:
    if error_type == "rate_limited":
        sec = max(pubg_wait_seconds(3), 5)
        return f"\u23f3 {_t('pubg_rate_limited').format(sec=sec)}"
    return _t(_ERROR_KEYS[error_type])


async def handle_pubg_error(interaction, error_type: str | None) -> bool:
    if not error_type:
        return False
    text = _ERROR_ICONS.get(error_type, "") + pubg_error_text(error_type)
    await interaction.followup.send(text, ephemeral=True)
    return True
