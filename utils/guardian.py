import logging
import os
from collections import Counter, deque
from datetime import datetime, timedelta, timezone

from utils.database import get_db
from utils.i18n import t as _t
from utils.tasks import fire_and_forget
from utils.tg_notify import notify_lockdown

logger = logging.getLogger(__name__)


# Set at import, logged by a bot.py startup step: no log handler exists yet when this module loads.
ENV_PROBLEM: str | None = None


# Must not raise: bot.py imports this module at the top, so an error here is a restart loop.
def _parse_guild_ids(raw: str) -> frozenset[int]:
    global ENV_PROBLEM
    ids: set[int] = set()
    skipped = 0
    for token in raw.split(","):
        if not token.strip():
            continue
        try:
            ids.add(int(token))
        except ValueError:
            skipped += 1
    if skipped:
        ENV_PROBLEM = f"WHITELIST_GUILD_IDS: skipped {skipped} non-numeric token(s)"
    return frozenset(ids)


WHITELIST_GUILD_IDS: frozenset[int] = _parse_guild_ids(os.getenv("WHITELIST_GUILD_IDS", ""))
ACCOUNT_MIN_AGE_DAYS: int = 30
GLOBAL_RATE_WINDOW: int = 60
# 60 per minute locked a 50-member server out; a user counts at most 8, so 300 needs ~38 accounts.
GLOBAL_RATE_LIMIT: int = 300
GLOBAL_RATE_MIN_USERS: int = 30
_PER_USER_GLOBAL_CAP: int = 8
LOCKDOWN_DURATION_MIN: int = 30

_global_cmd_times: deque = deque()
_user_counts: Counter = Counter()
_capped_total: int = 0
_lockdown: bool = False
_lockdown_until: datetime | None = None


def is_whitelisted(guild_id: int | None) -> bool:
    return guild_id in WHITELIST_GUILD_IDS


def _dm_member_whitelisted(interaction) -> bool:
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


BAN_LADDER_SEC: tuple[int, ...] = (300, 3600, 86400)


def ban_duration_for_strikes(strikes: int) -> int:
    if strikes < 1:
        strikes = 1
    return BAN_LADDER_SEC[min(strikes, len(BAN_LADDER_SEC)) - 1]


def _account_age_ok(user) -> bool:
    age = datetime.now(timezone.utc) - user.created_at
    return age.days >= ACCOUNT_MIN_AGE_DAYS


def is_in_lockdown() -> bool:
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


def _window_add(uid: int) -> None:
    global _capped_total
    if _user_counts[uid] < _PER_USER_GLOBAL_CAP:
        _capped_total += 1
    _user_counts[uid] += 1


def _window_drop(uid: int) -> None:
    global _capped_total
    if _user_counts[uid] <= _PER_USER_GLOBAL_CAP:
        _capped_total -= 1
    _user_counts[uid] -= 1
    if _user_counts[uid] <= 0:
        del _user_counts[uid]


def _record_and_count(uid: int) -> int:
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=GLOBAL_RATE_WINDOW)
    while _global_cmd_times and _global_cmd_times[0][0] < cutoff:
        _window_drop(_global_cmd_times.popleft()[1])
    _global_cmd_times.append((now, uid))
    _window_add(uid)
    return _capped_total


def _save_lockdown_to_db(lockdown_until: datetime) -> None:
    try:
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
        with get_db() as conn:
            conn.execute("DELETE FROM notification_state WHERE category = 'lockdown'")
    except Exception as e:
        logger.warning("guardian: lockdown DB clear failed: %s", e)


def restore_lockdown_from_db() -> None:
    global _lockdown, _lockdown_until
    try:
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
        fire_and_forget(notify_lockdown(reason, LOCKDOWN_DURATION_MIN), "notify_lockdown")
    except Exception as e:
        logger.warning("guardian: lockdown tg alert failed: %s", e)


async def check(interaction) -> bool:
    guild_id = interaction.guild_id
    user = interaction.user
    whitelisted = is_whitelisted(guild_id) or _dm_member_whitelisted(interaction)

    if is_in_lockdown() and not whitelisted:
        await _send_reject(interaction, _t("guardian_lockdown"))
        return False

    if not whitelisted and not _account_age_ok(user):
        age_days = (datetime.now(timezone.utc) - user.created_at).days
        logger.info("guardian: new account blocked user=%s age=%dd", user.id, age_days)
        await _send_reject(interaction, _t("guardian_new_account"))
        return False

    count = _record_and_count(user.id)
    limit, min_users = _scaled_thresholds(interaction.client)
    if count >= limit and len(_user_counts) >= min_users:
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
