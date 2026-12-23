"""PUBG format, snapshot, and combined fetch+format helpers."""

import asyncio

from utils import pubg_fetch
from utils.cache import SingleFlight, TTLKeyCache
from utils.cards import ACCENT_PUBG, Card, as_section, heading
from utils.i18n import t as _t
from utils.pubg_fetch import (
    PUBG_API_ERROR,
    fetch_pubg_match_participant,
    fetch_pubg_player,
    pubg_wait_seconds,
    fetch_pubg_season_stats,
    fetch_pubg_recent_matches,
)


def _pick_mode(stats: dict, base: str) -> dict:
    """Pick the mode variant (base-fpp vs base) with more rounds played."""
    fpp_key = f"{base}-fpp"
    fpp = stats.get(fpp_key, {})
    tpp = stats.get(base, {})
    fpp_rounds = fpp.get("roundsPlayed", 0)
    tpp_rounds = tpp.get("roundsPlayed", 0)
    if fpp_rounds >= tpp_rounds and fpp_rounds > 0:
        return fpp
    if tpp_rounds > 0:
        return tpp
    return {}


def _calc_kd(stats: dict) -> float:
    """K/D = kills / max(1, losses). Falls back to roundsPlayed - wins."""
    kills = stats.get("kills", 0)
    losses = stats.get("losses")
    if losses is None or losses == 0:
        deaths = max(1, stats.get("roundsPlayed", 1) - stats.get("wins", 0))
    else:
        deaths = max(1, losses)
    return kills / deaths


def _fmt_ranked_mode(mode_stats: dict, label: str) -> str | None:
    """Format a single ranked mode section. Returns None if no rounds."""
    rounds = mode_stats.get("roundsPlayed", 0)
    if rounds == 0:
        return None

    tier_info = mode_stats.get("currentTier", {})
    tier = tier_info.get("tier", "")
    sub_tier = tier_info.get("subTier", "")
    tier_str = f"{tier} {sub_tier}".strip() if tier else "Unranked"
    rp = mode_stats.get("currentRankPoint", 0)

    kd = _calc_kd(mode_stats)
    avg_dmg = mode_stats.get("damageDealt", 0) / max(1, rounds)
    wins = mode_stats.get("wins", 0)

    games_label = _t("pubg_games")
    avg_dmg_label = _t("pubg_avg_dmg")
    wins_label = _t("pubg_wins")
    lines = [
        f"\U0001f3c6 **{label}**  {tier_str} | {rp:,} RP  ({rounds}{games_label})",
        f"   K/D {kd:.2f} \u00b7 {avg_dmg_label} {avg_dmg:.0f} \u00b7 {wins}{wins_label}",
    ]
    return "\n".join(lines)


def _fmt_normal_mode(mode_stats: dict, label: str) -> str | None:
    """Format a single normal mode section. Returns None if no rounds."""
    rounds = mode_stats.get("roundsPlayed", 0)
    if rounds == 0:
        return None

    kd = _calc_kd(mode_stats)
    avg_dmg = mode_stats.get("damageDealt", 0) / max(1, rounds)
    wins = mode_stats.get("wins", 0)

    games_label = _t("pubg_games")
    avg_dmg_label = _t("pubg_avg_dmg")
    wins_label = _t("pubg_wins")
    lines = [
        f"\U0001f52b **{label}**  {rounds}{games_label}",
        f"   K/D {kd:.2f} \u00b7 {avg_dmg_label} {avg_dmg:.0f} \u00b7 {wins}{wins_label}",
    ]
    return "\n".join(lines)


def format_pubg_stats(
    normal: dict, ranked: dict, nickname: str, recent_section: str | None = None
) -> Card:
    """PUBG stats card: recent matches, then season totals; the summary names the recent window."""
    title = f"\U0001f3ae {nickname}"
    parts = [as_section(recent_section)] if recent_section else []

    sections = [
        _fmt_normal_mode(_pick_mode(normal, "squad"), _t("pubg_mode_squad")),
        _fmt_ranked_mode(_pick_mode(ranked, "squad"), _t("pubg_mode_squad_ranked")),
        _fmt_normal_mode(_pick_mode(normal, "duo"), _t("pubg_mode_duo")),
        _fmt_ranked_mode(_pick_mode(ranked, "duo"), _t("pubg_mode_duo_ranked")),
        _fmt_normal_mode(_pick_mode(normal, "solo"), _t("pubg_mode_solo")),
    ]
    season_body = "\n\n".join(s for s in sections if s) or _t("pubg_no_season_data")
    season_head = heading("\U0001f4ca " + _t("pubg_season_total"))
    parts.append(f"{season_head}\n{season_body}")
    recent_head = recent_section.partition("\n")[0].replace("**", "") if recent_section else ""
    summary = f"{title} · {recent_head}" if recent_head else title
    return Card(ACCENT_PUBG, title, "Steam", parts, summary=summary)


_result_cache = TTLKeyCache(600)
_result_flight = SingleFlight()
_PANEL_WAIT_S = 10


async def fetch_and_format_pubg(
    nickname: str,
    api_key: str,
    *,
    player: dict | None = None,
) -> tuple[str | None, Card | None]:
    """Fetch player stats -> (error_type, card); 10-minute per-nickname cache; `player` skips lookup.
    error_type: None, "not_found", "api_error", "rate_limited" or "stats_error"."""
    key = nickname.casefold()
    cached = _result_cache.get(key)
    if cached is not None:
        return cached
    if pubg_wait_seconds(3) > 5:
        return "rate_limited", None

    async def _work():
        throttled_before = pubg_fetch.rate_limited_count
        result = await _fetch_and_format_uncached(nickname, api_key, player=player)
        # A 429 mid-run can drop the ranked or stats half silently; never cache that card.
        if result[0] is None and pubg_fetch.rate_limited_count == throttled_before:
            _result_cache.set(key, result)
        return result

    try:
        # The run keeps going after a timeout and fills the cache for the retry.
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

    match_ids = player.get("match_ids")
    if isinstance(match_ids, list):

        async def _recent_from_ids() -> list:
            results = await asyncio.gather(
                *[
                    fetch_pubg_match_participant(mid, player["account_id"], api_key)
                    for mid in match_ids[:10]
                ]
            )
            return [r for r in results if r is not None]

        recent_coro = _recent_from_ids()
    else:
        recent_coro = fetch_pubg_recent_matches(player["account_id"], api_key, limit=10)
    stats, recent = await asyncio.gather(
        fetch_pubg_season_stats(player["account_id"], api_key), recent_coro
    )
    if not stats:
        return ("rate_limited" if pubg_wait_seconds() > 0 else "stats_error"), None

    recent_section = format_pubg_recent_summary(recent, stats["normal"], stats["ranked"])
    return None, format_pubg_stats(
        stats["normal"], stats["ranked"], player["nickname"], recent_section
    )


def _fmt_match_group(
    matches: list,
    label: str,
    emoji: str,
    season_kd: float | None,
    season_dmg: float | None,
) -> str | None:
    """Format aggregate stats for a group of matches with optional season comparison."""
    n = len(matches)
    if n == 0:
        return None
    total_kills = sum(m["kills"] for m in matches)
    total_dmg = sum(m["damageDealt"] for m in matches)
    wins = sum(1 for m in matches if m["winPlace"] == 1)
    avg_dmg = total_dmg / n
    avg_place = sum(m["winPlace"] for m in matches) / n
    kd = total_kills / max(1, n - wins)

    games_label = _t("pubg_games")
    avg_dmg_label = _t("pubg_avg_dmg")
    wins_label = _t("pubg_wins")

    if season_kd is not None and season_dmg is not None:

        def _arrow(cur: str, base: str) -> str:
            # Compare as displayed, so a tie never shows a direction.
            return "" if cur == base else "\u2191" if float(cur) > float(base) else "\u2193"

        kd_arrow = _arrow(f"{kd:.2f}", f"{season_kd:.2f}")
        dmg_arrow = _arrow(f"{avg_dmg:.0f}", f"{season_dmg:.0f}")
        kd_str = f"K/D {kd:.2f}{kd_arrow}"
        dmg_str = f"{avg_dmg_label} {avg_dmg:.0f}{dmg_arrow}"
        season_label = _t("pubg_season")
        compare = f"   ({season_label}: K/D {season_kd:.2f} / {avg_dmg_label} {season_dmg:.0f})"
    else:
        kd_str = f"K/D {kd:.2f}"
        dmg_str = f"{avg_dmg_label} {avg_dmg:.0f}"
        compare = ""

    wins_str = f" \u00b7 {wins}{wins_label}" if wins > 0 else ""
    lines = [
        f"{emoji} **{label}**  {n}{games_label}",
        f"   {kd_str} \u00b7 {dmg_str}{wins_str} \u00b7 {_t('pubg_avg_rank').format(n=f'{avg_place:.1f}')}",
    ]
    if compare:
        lines.append(compare)
    return "\n".join(lines)


def format_pubg_recent_summary(
    matches: list,
    season_normal: dict,
    season_ranked: dict,
    date_range: str | None = None,
) -> str:
    """Format recent-match aggregate split by ranked vs normal, with season comparison arrows."""
    games_label = _t("pubg_games")
    if not matches:
        date_info = f" ({date_range})" if date_range else ""
        return f"\U0001f579 **{_t('pubg_no_recent_data').format(info=date_info)}**"

    ranked_matches = [m for m in matches if m.get("matchType") == "competitive"]
    normal_matches = [m for m in matches if m.get("matchType") != "competitive"]

    n = len(matches)
    date_info = f" ({date_range})" if date_range else ""
    recent_label = _t("pubg_recent_matches")
    parts = [f"\U0001f579 **{recent_label}{date_info}**  {n}{games_label}"]

    def _season_kd_dmg_for(src: dict, base: str) -> tuple:
        ms = _pick_mode(src, base)
        rounds = ms.get("roundsPlayed", 0)
        if rounds == 0:
            return None, None
        wins = ms.get("wins", 0)
        kd = ms.get("kills", 0) / max(1, rounds - wins)
        dmg = ms.get("damageDealt", 0.0) / rounds
        return kd, dmg

    sq_r_matches = [m for m in ranked_matches if "squad" in m.get("gameMode", "")]
    du_r_matches = [m for m in ranked_matches if "duo" in m.get("gameMode", "")]
    sq_r_kd, sq_r_dmg = _season_kd_dmg_for(season_ranked, "squad")
    du_r_kd, du_r_dmg = _season_kd_dmg_for(season_ranked, "duo")
    squad_ranked_section = _fmt_match_group(
        sq_r_matches, _t("pubg_mode_squad_ranked"), "\U0001f3c6", sq_r_kd, sq_r_dmg
    )
    duo_ranked_section = _fmt_match_group(
        du_r_matches, _t("pubg_mode_duo_ranked"), "\U0001f3c6", du_r_kd, du_r_dmg
    )

    squad_matches = [m for m in normal_matches if "squad" in m.get("gameMode", "")]
    duo_matches = [m for m in normal_matches if "duo" in m.get("gameMode", "")]
    solo_matches = [m for m in normal_matches if "solo" in m.get("gameMode", "")]
    other_matches = [
        m
        for m in normal_matches
        if not any(k in m.get("gameMode", "") for k in ("squad", "duo", "solo"))
    ]

    sq_kd, sq_dmg = _season_kd_dmg_for(season_normal, "squad")
    du_kd, du_dmg = _season_kd_dmg_for(season_normal, "duo")
    so_kd, so_dmg = _season_kd_dmg_for(season_normal, "solo")

    squad_section = _fmt_match_group(
        squad_matches, _t("pubg_mode_squad"), "\U0001f52b", sq_kd, sq_dmg
    )
    duo_section = _fmt_match_group(duo_matches, _t("pubg_mode_duo"), "\U0001f52b", du_kd, du_dmg)
    solo_section = _fmt_match_group(solo_matches, _t("pubg_mode_solo"), "\U0001f52b", so_kd, so_dmg)
    other_section = _fmt_match_group(other_matches, _t("pubg_mode_other"), "\U0001f52b", None, None)

    has_any = (
        squad_ranked_section
        or duo_ranked_section
        or squad_section
        or duo_section
        or solo_section
        or other_section
    )
    if squad_section:
        parts.append(squad_section)
    if squad_ranked_section:
        parts.append(squad_ranked_section)
    if duo_section:
        parts.append(duo_section)
    if duo_ranked_section:
        parts.append(duo_ranked_section)
    if solo_section:
        parts.append(solo_section)
    if other_section:
        parts.append(other_section)
    if not has_any:
        parts.append(_t("feed_nodata"))

    return "\n".join(parts)
