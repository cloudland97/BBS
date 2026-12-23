import asyncio
import inspect
import logging
import logging.handlers
import re
import discord
from discord.ext import commands

import commands as bot_commands
from config import F1_ICS_URL, GUILD, SPURS_ICS_URL, TOKEN
from utils.database import wal_checkpoint
from utils.loop_registry import (
    check_loop_health,
    daily_schedule_drift,
    get_all_loops,
    missed_daily_loops,
)
from collections import defaultdict

from utils import (
    ensure_db,
    extract_opponent,
    f1_session_short,
    fetch_ics_bytes_cached,
    FeedView,
    find_next_event,
    parse_events,
    prune_dated_notification_keys,
)
from utils.cards import Card
from utils.delivery import send_dms as _delivery_send_dms
from utils.util_views import BBSButton
from utils.http_session import close_session as _close_http_session
from utils import single_instance as _single_instance

from loops import sports as _sports_loops
from loops import sports_f1 as _sports_f1_loops
from loops import sports_intl as _sports_intl_loops
from loops import market as _market_loops
from loops import content as _content_loops
from loops import pubg as _pubg_loops
from loops import maintenance as _maintenance_loops
from loops import treasury as _treasury_loops
from loops import bluearchive as _bluearchive_loops
from loops import booth as _booth_loops
from loops import tarkov as _tarkov_loops
from loops import epic as _epic_loops
from loops import disaster as _disaster_loops

from pathlib import Path


def setup_logging() -> None:
    log_dir = Path(__file__).parent / "logs"
    log_dir.mkdir(exist_ok=True)
    log_fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )

    error_handler = logging.handlers.TimedRotatingFileHandler(
        log_dir / "error.log",
        when="midnight",
        backupCount=30,
        encoding="utf-8",
    )
    error_handler.setLevel(logging.ERROR)
    error_handler.setFormatter(log_fmt)

    info_handler = logging.handlers.TimedRotatingFileHandler(
        log_dir / "bot.log",
        when="midnight",
        backupCount=30,
        encoding="utf-8",
    )
    info_handler.setLevel(logging.INFO)
    info_handler.setFormatter(log_fmt)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    logging.getLogger().addHandler(error_handler)
    logging.getLogger().addHandler(info_handler)
    tg_handler = None
    try:
        from utils.tg_notify import TelegramLogHandler as _TgHandler

        tg_handler = _TgHandler()
        tg_handler.setLevel(logging.ERROR)
        logging.getLogger().addHandler(tg_handler)
    except Exception as e:
        print(f"[warn] tg_notify handler not loaded: {e}")

    try:
        from utils.log_redact import install as _install_redactor

        _install_redactor(*logging.getLogger().handlers)
    except Exception as e:
        if tg_handler is not None:
            logging.getLogger().removeHandler(tg_handler)
        print(f"[warn] log redaction not installed; Telegram log forwarding disabled: {e}")


logger = logging.getLogger(__name__)

intents = discord.Intents.default()
intents.message_content = True
intents.members = True


class _Bot(commands.Bot):
    async def close(self):
        try:
            await _close_http_session()
        except Exception as e:
            logger.warning("close_http_session on shutdown failed: %s %s", type(e).__name__, e)
        try:
            from utils.database import close_db

            close_db()
        except Exception as e:
            logger.warning("close_db on shutdown failed: %s %s", type(e).__name__, e)
        await super().close()


# allowed_mentions=none: scheduled messages carry external feed text, and a feed
# title containing @everyone would otherwise notify a whole server.
bot = _Bot(
    command_prefix=[],
    intents=intents,
    allowed_mentions=discord.AllowedMentions.none(),
)


_last_presence: str | None = None


def _presence_when(dt) -> str:
    from utils.i18n import t as _t

    clock = _t("presence_hour").format(h=dt.hour) if dt.minute == 0 else f"{dt.hour}:{dt:%M}"
    return f"{dt:%m/%d} {clock}"


def _presence_team(name: str) -> str:
    if name.startswith("Man "):
        return name
    return re.sub(r"^AFC\s+|\s+(?:Town|City|United|FC|Hotspur|Albion)$", "", name).strip() or name


async def _presence_weather() -> str | None:
    from datetime import datetime

    from config import KST
    from utils.http_session import get_session
    from utils.morning_fetch import fetch_kma_forecast
    from utils.morning_format import _kma_icon
    from utils.morning_subscribers import CITY_LIST

    _, _, nx, ny = CITY_LIST[0]
    wx = await fetch_kma_forecast(nx, ny, get_session())
    if not wx:
        return None
    hour = datetime.now(KST).hour
    if not wx.get("pty") and wx.get("sky") == 1 and (hour >= 19 or hour < 6):
        return "🌙"
    return _kma_icon(wx.get("sky"), wx.get("pty"))


async def update_presence():
    try:
        parts = []
        try:
            icon = await _presence_weather()
            if icon:
                parts.append(icon)
        except Exception as e:
            logger.warning("presence weather fetch failed: %s %s", type(e).__name__, e)
        try:
            spurs_ics = await fetch_ics_bytes_cached(SPURS_ICS_URL)
            spurs_next = find_next_event(parse_events(spurs_ics))
            if spurs_next:
                from utils.fotmob import ko_team_name

                raw_opp = extract_opponent(spurs_next["summary"])
                opp = ko_team_name(raw_opp)
                if opp == raw_opp:
                    opp = _presence_team(raw_opp)
                parts.append(f"{opp} {_presence_when(spurs_next['start_kst'])}")
        except Exception as e:
            logger.warning("presence Spurs fetch failed: %s %s", type(e).__name__, e)

        try:
            from config import F1_SKIP_GPS

            f1_ics = await fetch_ics_bytes_cached(F1_ICS_URL)
            f1_events = [
                e
                for e in parse_events(f1_ics)
                if not any(skip.lower() in e["summary"].lower() for skip in F1_SKIP_GPS)
            ]
            f1_next = find_next_event(f1_events)
            if f1_next:
                label = f1_session_short(f1_next["summary"])
                parts.append(f"{label} {_presence_when(f1_next['start_kst'])}")
        except Exception as e:
            logger.warning("presence F1 fetch failed: %s %s", type(e).__name__, e)

        status_text = " ".join(parts) if parts else "Tottenham Alert Bot"
        global _last_presence
        if status_text == _last_presence:
            return
        await bot.change_presence(
            activity=discord.Activity(type=discord.ActivityType.watching, name=status_text)
        )
        _last_presence = status_text
        logger.info("presence updated: %s", status_text)

    except Exception as e:
        logger.error("update_presence failed: %s %s", type(e).__name__, e)


async def _send_dms(uids: list[int], msg: str | Card, label: str, source: str | None = None) -> int:
    return await _delivery_send_dms(bot, uids, msg, label, source)


def _setup_loop(loop, name: str):

    @loop.before_loop
    async def _before():
        await bot.wait_until_ready()


async def _run_step(name: str, factory, *, level: int = logging.WARNING) -> None:
    try:
        result = factory()
        if inspect.isawaitable(result):
            await result
    except Exception as e:
        logger.log(level, "%s failed: %s %s", name, type(e).__name__, e)


def _step_wal_checkpoint():
    wal_checkpoint()


async def _step_restart_storm():
    from utils.ops_health import check_restart_storm

    await check_restart_storm(Path(__file__).parent / "logs" / "startup_error.txt")


async def _step_alembic():
    from alembic.config import Config as _AlembicCfg
    from alembic import command as _alembic_cmd

    _ini = str(Path(__file__).parent / "alembic.ini")
    await asyncio.to_thread(_alembic_cmd.upgrade, _AlembicCfg(_ini), "head")
    logger.info("alembic upgrade completed")


def _step_lockdown_restore():
    from utils.guardian import restore_lockdown_from_db

    restore_lockdown_from_db()


def _step_state_init():
    ensure_db()
    prune_dated_notification_keys()


def _step_dedup_cleanup():
    from utils.database import (
        cleanup_daily_notification_state,
        cleanup_ark_notification_state,
        cleanup_event_notification_state,
        cleanup_loop_health_daily,
    )

    cleanup_daily_notification_state(days=7)
    cleanup_ark_notification_state(days=7)
    cleanup_event_notification_state(days=180)
    cleanup_loop_health_daily(days=90)
    logger.info("daily notification state cleaned up")


def _step_http_warmup():
    from utils.http_session import get_session
    from utils.tg_notify import resume_outbox

    get_session()
    resume_outbox()
    logger.info("aiohttp session warmed up")


async def _step_fanout_report():
    from utils.delivery import report_interrupted_fanouts

    await report_interrupted_fanouts()


def _step_persistent_view():
    bot.add_view(FeedView())
    bot.add_dynamic_items(BBSButton)
    logger.info("FeedView and BBSButton persistent items registered")


async def _step_command_sync():
    if GUILD:
        bot.tree.copy_global_to(guild=GUILD)
        synced = await bot.tree.sync(guild=GUILD)
    else:
        synced = await bot.tree.sync()
    names = [c.name for c in synced]
    logger.info("command sync: %s", names)


async def _step_presence():
    global _last_presence
    _last_presence = None
    await update_presence()


# Order matters: persistent view must run before command sync.
_PRE_LOOP_STARTUP_STEPS = [
    ("startup WAL checkpoint", _step_wal_checkpoint, logging.WARNING),
    ("restart storm check", _step_restart_storm, logging.ERROR),
    ("alembic upgrade", _step_alembic, logging.ERROR),
    ("lockdown restore", _step_lockdown_restore, logging.WARNING),
    ("state init", _step_state_init, logging.ERROR),
    ("daily notification state cleanup", _step_dedup_cleanup, logging.WARNING),
    ("aiohttp session warmup", _step_http_warmup, logging.WARNING),
    ("interrupted fan-out report", _step_fanout_report, logging.ERROR),
    ("persistent view registration", _step_persistent_view, logging.ERROR),
    ("command sync", _step_command_sync, logging.ERROR),
    ("presence init", _step_presence, logging.WARNING),
]


async def _startup():
    for name, factory, level in _PRE_LOOP_STARTUP_STEPS:
        await _run_step(name, factory, level=level)

    from loops.context import LoopContext

    ctx = LoopContext(
        bot=bot,
        send_dms=_send_dms,
        update_presence=update_presence,
    )
    _sports_loops.setup(ctx)
    _sports_f1_loops.setup(ctx)
    _sports_intl_loops.setup(ctx)
    _market_loops.setup(ctx)
    _content_loops.setup(ctx)
    _pubg_loops.setup(ctx)
    _maintenance_loops.setup(ctx)
    _treasury_loops.setup(ctx)
    _bluearchive_loops.setup(ctx)
    _booth_loops.setup(ctx)
    _tarkov_loops.setup(ctx)
    _epic_loops.setup(ctx)
    _disaster_loops.setup(ctx)

    all_entries = get_all_loops()
    for entry in all_entries:
        _setup_loop(entry.loop_obj, entry.definition.id)

    for entry in all_entries:
        if not entry.loop_obj.is_running():
            entry.loop_obj.start()

    running_ids = {
        entry.loop_obj.coro.__name__ for entry in all_entries if entry.loop_obj.is_running()
    }
    for issue in check_loop_health(running_ids):
        log_fn = logger.error if issue["criticality"] == "high" else logger.warning
        log_fn(
            "loop health issue [%s]: %s (criticality=%s)",
            issue["id"],
            issue["issue"],
            issue["criticality"],
        )

    for name, factory, level in _POST_LOOP_STARTUP_STEPS:
        await _run_step(name, factory, level=level)


_daily_catchup_task: asyncio.Task | None = None


def _on_daily_catchup_done(task: asyncio.Task) -> None:
    global _daily_catchup_task
    if _daily_catchup_task is task:
        _daily_catchup_task = None
    if not task.cancelled() and task.exception() is not None:
        logger.error("daily catch-up task failed: %s", task.exception())


async def _run_daily_catchup(ids: list[str]) -> None:
    entries = {entry.definition.id: entry for entry in get_all_loops()}
    for loop_id in ids:
        entry = entries.get(loop_id)
        if entry is None:
            logger.warning("daily catch-up: %s not found among registered loops", loop_id)
            continue
        await entry.loop_obj.coro()


def _check_daily_schedule_drift() -> None:
    try:
        from utils.failure_alert import record_failure, record_success

        drift = daily_schedule_drift(get_all_loops())
        if drift:
            detail = "; ".join(drift)
            logger.error("loop schedule drift: %s", detail)
            record_failure("Loop schedule drift", after_s=0, detail=detail)
        else:
            record_success("Loop schedule drift")
    except Exception as exc:
        logger.warning("loop schedule drift check failed: %s", exc)


async def _step_daily_catchup():
    global _daily_catchup_task
    from datetime import datetime

    from config import KST
    from utils.database import load_loop_last_runs

    _check_daily_schedule_drift()
    last_runs = await asyncio.to_thread(load_loop_last_runs)
    ids = missed_daily_loops(datetime.now(KST), last_runs)
    if not ids:
        return
    logger.info("daily catch-up: %s", ids)
    _daily_catchup_task = asyncio.create_task(_run_daily_catchup(ids))
    _daily_catchup_task.add_done_callback(_on_daily_catchup_done)


async def _step_missed_windows():
    from utils.ops_health import check_missed_windows

    await check_missed_windows()


async def _step_http_rest_warmup():
    await bot.application_info()
    logger.info("Discord HTTP connection warmed up")


_POST_LOOP_STARTUP_STEPS = [
    ("daily catch-up", _step_daily_catchup, logging.ERROR),
    ("missed window check", _step_missed_windows, logging.ERROR),
    ("HTTP warmup", _step_http_rest_warmup, logging.WARNING),
]


from collections import deque

_processed_dm_ids: deque = deque(maxlen=500)

_DM_LOG_WINDOW_SEC = 60
_DM_LOG_MAX_PER_WINDOW = 10
_DM_LOG_MAX_USERS = 1000
_dm_log_times: dict[int, deque] = defaultdict(lambda: deque(maxlen=_DM_LOG_MAX_PER_WINDOW))


def _prune_dm_log_times(now: float) -> None:
    stale = [
        uid
        for uid, stamps in _dm_log_times.items()
        if not stamps or now - stamps[-1] > _DM_LOG_WINDOW_SEC
    ]
    for uid in stale:
        del _dm_log_times[uid]

    excess = len(_dm_log_times) - _DM_LOG_MAX_USERS
    if excess <= 0:
        return
    oldest = sorted(_dm_log_times, key=lambda uid: _dm_log_times[uid][-1])[:excess]
    for uid in oldest:
        del _dm_log_times[uid]
    logger.warning("DM log window table over capacity: evicted %d active entries", len(oldest))


def _dm_log_allowed(uid: int) -> bool:
    import time as _time_mod

    now = _time_mod.monotonic()
    if len(_dm_log_times) > _DM_LOG_MAX_USERS:
        _prune_dm_log_times(now)
    stamps = _dm_log_times[uid]
    while stamps and now - stamps[0] > _DM_LOG_WINDOW_SEC:
        stamps.popleft()
    if len(stamps) >= _DM_LOG_MAX_PER_WINDOW:
        return False
    stamps.append(now)
    return True


@bot.event
async def on_message(message):
    if message.author.bot:
        return
    if message.guild is not None:
        return
    if message.id in _processed_dm_ids:
        return
    _processed_dm_ids.append(message.id)
    content = message.content.strip()
    if not content and message.attachments:
        content = f"[{len(message.attachments)} attachment(s)]"
    if not content:
        return
    if not _dm_log_allowed(message.author.id):
        logger.warning("DM log rate-limited for uid=%s", message.author.id)
        return
    try:
        from utils.database import get_db

        with get_db() as conn:
            conn.execute(
                "INSERT INTO user_dm (user_id, content) VALUES (?, ?)",
                (message.author.id, content[:2000]),
            )
    except Exception as e:
        logger.warning("DM log failed: %s %s", type(e).__name__, e)
    from utils.tasks import fire_and_forget
    from utils.tg_notify import notify_user_dm

    fire_and_forget(
        notify_user_dm(message.author.id, str(message.author), content), "user_dm_forward"
    )
    from datetime import datetime

    from config import KST
    from utils.db_storage import clear_notification_sent, mark_notification_sent
    from utils.i18n import t as _t

    help_key = f"{datetime.now(KST):%Y-%m-%d}:{message.author.id}"
    try:
        if mark_notification_sent("dm_help", help_key):
            try:
                await message.channel.send(_t("dm_help"))
            except Exception:
                clear_notification_sent("dm_help", help_key)
                raise
    except Exception as e:
        logger.warning("DM help reply failed: %s %s", type(e).__name__, e)


@bot.event
async def on_raw_reaction_add(payload):
    from utils.dm_mute import handle_mute_reaction

    await handle_mute_reaction(bot, payload)


_startup_done = False


@bot.event
async def on_ready():
    global _startup_done
    logger.info("logged in: %s", bot.user)
    if _startup_done:
        logger.info("on_ready: reconnect detected, skipping startup")
        # A fresh IDENTIFY carries no presence (change_presence never sets state._activity).
        await _run_step("presence reinit", _step_presence)
        return
    _startup_done = True
    try:
        await _startup()
    except Exception as e:
        logger.critical("startup failed (bot needs restart): %s %s", type(e).__name__, e)
        await asyncio.sleep(2)
        await bot.close()


def main() -> None:
    setup_logging()
    bot_commands.setup(bot)
    _single_instance.acquire_or_exit()
    # log_handler=None: the root handlers already receive discord.* records;
    # discord.py's default adds an unfiltered console handler of its own.
    try:
        bot.run(TOKEN, log_handler=None)
    except Exception:
        logger.critical("bot.run raised, process exiting", exc_info=True)
        raise


if __name__ == "__main__":
    main()
