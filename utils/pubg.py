"""PUBG — re-export layer (pubg_fetch + pubg_format)."""

from utils.pubg_fetch import (
    PUBG_API_ERROR,
    PUBG_MAX_SUBS,
    fetch_pubg_player,
    fetch_pubg_season_stats,
    fetch_pubg_recent_match_ids,
    fetch_pubg_match_participant,
    fetch_pubg_recent_matches,
    fetch_pubg_recent_matches_last_day,
    pubg_wait_seconds,
    get_pubg_subscribers,
    get_pubg_subscription,
    get_pubg_subscriptions,
    add_pubg_subscription,
    remove_pubg_subscription,
    remove_pubg_subscription_by_nickname,
    update_pubg_snapshot,
    is_pubg_subscriber,
)
from utils.pubg_format import (
    format_pubg_stats,
    fetch_and_format_pubg,
    format_pubg_recent_summary,
)


async def handle_pubg_error(interaction, error_type: str) -> bool:
    """Handle PUBG fetch errors. Returns True if an error was handled (caller should return)."""
    from utils.i18n import t as _t

    if error_type == "api_error":
        await interaction.followup.send(f"\u26a0\ufe0f {_t('pubg_api_error')}", ephemeral=True)
        return True
    if error_type == "rate_limited":
        sec = max(pubg_wait_seconds(3), 5)
        await interaction.followup.send(
            f"⏳ {_t('pubg_rate_limited').format(sec=sec)}", ephemeral=True
        )
        return True
    if error_type == "not_found":
        await interaction.followup.send(f"\u274c {_t('pubg_not_found')}", ephemeral=True)
        return True
    if error_type == "stats_error":
        await interaction.followup.send(f"\u274c {_t('pubg_stats_error')}", ephemeral=True)
        return True
    return False


__all__ = [
    "PUBG_MAX_SUBS",
    "fetch_pubg_player",
    "fetch_pubg_season_stats",
    "fetch_pubg_recent_match_ids",
    "fetch_pubg_match_participant",
    "fetch_pubg_recent_matches",
    "fetch_pubg_recent_matches_last_day",
    "pubg_wait_seconds",
    "get_pubg_subscribers",
    "get_pubg_subscription",
    "get_pubg_subscriptions",
    "add_pubg_subscription",
    "remove_pubg_subscription",
    "remove_pubg_subscription_by_nickname",
    "update_pubg_snapshot",
    "is_pubg_subscriber",
    "format_pubg_stats",
    "fetch_and_format_pubg",
    "format_pubg_recent_summary",
    "handle_pubg_error",
    "PUBG_API_ERROR",
]
