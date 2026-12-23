"""Bot abuse guardian, in order: lockdown, account age, global rate circuit breaker.
Lockdown auto-expires; whitelisted guilds bypass lockdown and account-age checks."""

import logging
import os
from collections import Counter, deque
from datetime import datetime, timedelta, timezone
from utils.tasks import fire_and_forget

logger = logging.getLogger(__name__)

# Whitelisted guild ids from env (comma-separated); empty when unset, so a fresh
# deployment whitelists nothing until its home guild id is listed in bss.env.
WHITELIST_GUILD_IDS: frozenset[int] = frozenset(
    int(g.strip()) for g in os.getenv("WHITELIST_GUILD_IDS", "").split(",") if g.strip()
)
ACCOUNT_MIN_AGE_DAYS: int = 30  # reject accounts younger than N days
GLOBAL_RATE_WINDOW: int = 60  # rolling window in seconds
GLOBAL_RATE_LIMIT: int = 300  # max commands across ALL users within window
# Sized for a 50-member server (2026-12-17): /bbs plus one button is 2 clicks, so 60/10 locked
# everyone out at ~30 simultaneous users. A user counts at most 8, so 300 needs ~38 busy accounts,
# and a lockdown also needs this many distinct users.
GLOBAL_RATE_MIN_USERS: int = 30
_PER_USER_GLOBAL_CAP: int = 8  # same as config.RATE_LIMIT
LOCKDOWN_DURATION_MIN: int = 30  # auto-exit lockdown after N minutes

# In-memory state; resets on restart.
_global_cmd_times: deque = deque()
# Incremental view of _global_cmd_times: per-user entry counts, anonymous entries, and
# sum(min(n, cap)); mutate only through _window_add/_window_drop/_reset_cmd_window.
_user_counts: Counter = Counter()
_anonymous_count: int = 0
_capped_total: int = 0
_lockdown: bool = False
_lockdown_until: datetime | None = None


def is_whitelisted(guild_id: int | None) -> bool:
    return guild_id in WHITELIST_GUILD_IDS


def _dm_member_whitelisted(interaction) -> bool:
    """DM interaction from a member of a whitelisted guild, per the client cache only (no API call)."""
    if interaction.guild_id is not None or not WHITELIST_GUILD_IDS:
        return False
    client = getattr(interaction, "client", None)
    if client is None:
        return False
    for gid in WHITELIST_GUILD_IDS:
        guild = client.get_guild(gid)
        if guild is not None and guild.get_member(interaction.user.id) is not None:
            return True
    return False


# Escalating rate-limit ban ladder by 48h strike count: 5min -> 1h -> 24h.
BAN_LADDER_SEC: tuple[int, ...] = (300, 3600, 86400)


def ban_duration_for_strikes(strikes: int) -> int:
    """Return the temp-ban duration (seconds) for the Nth strike in the window."""
    if strikes < 1:
        strikes = 1
    return BAN_LADDER_SEC[min(strikes, len(BAN_LADDER_SEC)) - 1]


def _account_age_ok(user) -> bool:
    """Return True if the account is old enough to use the bot."""
    age = datetime.now(timezone.utc) - user.created_at
    return age.days >= ACCOUNT_MIN_AGE_DAYS


def is_in_lockdown() -> bool:
    """Return True if lockdown is active. Auto-clears on expiry."""
    global _lockdown, _lockdown_until
    if not _lockdown:
        return False
    if _lockdown_until and datetime.now(timezone.utc) >= _lockdown_until:
        _lockdown = False
        _lockdown_until = None
        logger.info("guardian: lockdown auto-expired")
        return False
    return True


def _scaled_thresholds(client) -> tuple[int, int]:
    """(limit, distinct users) at 6 and 0.6 per whitelisted-guild member; any other guild could inflate them."""
    try:
        members = max(
            (g.member_count or 0 for g in client.guilds if g.id in WHITELIST_GUILD_IDS),
            default=0,
        )
    except Exception:
        members = 0
    return max(GLOBAL_RATE_LIMIT, members * 6), max(GLOBAL_RATE_MIN_USERS, members * 3 // 5)


def _window_add(uid: int | None) -> None:
    global _anonymous_count, _capped_total
    if uid is None:
        _anonymous_count += 1
        return
    if _user_counts[uid] < _PER_USER_GLOBAL_CAP:
        _capped_total += 1
    _user_counts[uid] += 1


def _window_drop(uid: int | None) -> None:
    global _anonymous_count, _capped_total
    if uid is None:
        _anonymous_count -= 1
        return
    if _user_counts[uid] <= _PER_USER_GLOBAL_CAP:
        _capped_total -= 1
    _user_counts[uid] -= 1
    if _user_counts[uid] <= 0:
        del _user_counts[uid]


def _reset_cmd_window() -> None:
    """Empty the rolling window and its counters together."""
    global _anonymous_count, _capped_total
    _global_cmd_times.clear()
    _user_counts.clear()
    _anonymous_count = 0
    _capped_total = 0


def _record_and_count(uid: int | None = None) -> int:
    """Append (now, uid) and return the rolling count, each user capped at the per-user limit."""
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=GLOBAL_RATE_WINDOW)
    while _global_cmd_times and _global_cmd_times[0][0] < cutoff:
        _window_drop(_global_cmd_times.popleft()[1])
    _global_cmd_times.append((now, uid))
    _window_add(uid)
    # Rate-free clicks skip the per-user window, so one spammer must not fill the global one.
    return _anonymous_count + _capped_total


def _distinct_recent_users() -> int:
    return len(_user_counts)


def _save_lockdown_to_db(lockdown_until: datetime) -> None:
    try:
        from utils.database import get_db

        with get_db() as conn:
            conn.execute("DELETE FROM notification_state WHERE category = 'lockdown'")
            conn.execute(
                "INSERT INTO notification_state (category, state_key) VALUES ('lockdown', ?)",
                (lockdown_until.isoformat(),),
            )
    except Exception as e:
        logger.warning("guardian: lockdown DB save failed: %s", e)


def _clear_lockdown_from_db() -> None:
    try:
        from utils.database import get_db

        with get_db() as conn:
            conn.execute("DELETE FROM notification_state WHERE category = 'lockdown'")
    except Exception as e:
        logger.warning("guardian: lockdown DB clear failed: %s", e)


def restore_lockdown_from_db() -> None:
    """Restore lockdown state on startup if it was active before restart."""
    global _lockdown, _lockdown_until
    try:
        from utils.database import get_db

        with get_db() as conn:
            row = conn.execute(
                "SELECT state_key FROM notification_state WHERE category = 'lockdown' LIMIT 1"
            ).fetchone()
        if not row:
            return
        lockdown_until = datetime.fromisoformat(row["state_key"])
        if lockdown_until > datetime.now(timezone.utc):
            _lockdown = True
            _lockdown_until = lockdown_until
            logger.warning("guardian: lockdown restored from DB, expires %s", lockdown_until)
        else:
            _clear_lockdown_from_db()
    except Exception as e:
        logger.warning("guardian: lockdown DB restore failed: %s", e)


async def enter_lockdown(reason: str) -> None:
    """Activate lockdown and send a Telegram alert. No-op if already locked."""
    global _lockdown, _lockdown_until
    if _lockdown:
        return
    _lockdown = True
    _lockdown_until = datetime.now(timezone.utc) + timedelta(minutes=LOCKDOWN_DURATION_MIN)
    _save_lockdown_to_db(_lockdown_until)
    logger.warning(
        "guardian: LOCKDOWN entered — %s (auto-unlock in %dm)", reason, LOCKDOWN_DURATION_MIN
    )
    try:
        from utils.tg_notify import notify_lockdown

        fire_and_forget(notify_lockdown(reason, LOCKDOWN_DURATION_MIN), "notify_lockdown")
    except Exception as e:
        logger.warning("guardian: lockdown tg alert failed: %s", e)


async def check(interaction) -> bool:
    """Run all guardian checks; True to proceed. Call at the very top of
    _interaction_check() in commands.py, before any per-user rate-limit logic."""
    from utils.i18n import t as _t

    guild_id = interaction.guild_id
    user = interaction.user
    whitelisted = is_whitelisted(guild_id) or _dm_member_whitelisted(interaction)

    # Whitelisted guild members pass even during lockdown.
    if is_in_lockdown() and not whitelisted:
        await _send_reject(interaction, _t("guardian_lockdown"))
        return False

    if not whitelisted and not _account_age_ok(user):
        age_days = (datetime.now(timezone.utc) - user.created_at).days
        logger.info("guardian: new account blocked user=%s age=%dd", user.id, age_days)
        await _send_reject(interaction, _t("guardian_new_account"))
        return False

    # Counted after the age filter so bot accounts cannot inflate the global count.
    count = _record_and_count(user.id)
    limit, min_users = _scaled_thresholds(interaction.client)
    if count >= limit and _distinct_recent_users() >= min_users:
        reason = f"global rate {count}/{GLOBAL_RATE_WINDOW}s exceeded"
        await enter_lockdown(reason)
        if not whitelisted:
            await _send_reject(interaction, _t("guardian_lockdown"))
            return False

    return True


async def _send_reject(interaction, msg: str) -> None:
    try:
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
    except Exception as e:
        logger.warning("guardian: reject response failed: %s", e)
