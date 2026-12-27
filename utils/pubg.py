from utils.i18n import t as _t
from utils.pubg_fetch import pubg_wait_seconds


async def handle_pubg_error(interaction, error_type: str) -> bool:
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
