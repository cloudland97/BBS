"""Telegram notification utilities — temp ban alerts and error log forwarding."""

import asyncio
import html
import time
import re
import logging
import os
import traceback
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from utils.log_redact import redact
from utils.tasks import fire_and_forget

logger = logging.getLogger(__name__)

_TG_ENV = Path(
    os.getenv("TG_ENV_PATH", str(Path(__file__).parent.parent.parent / "BBS-SCV" / "tg.env"))
)
_TG_TOKEN: str | None = None
_TG_CHAT_ID: int | None = None


def _load_tg_env() -> None:
    global _TG_TOKEN, _TG_CHAT_ID
    if not _TG_ENV.exists():
        # Warn only for an explicit TG_ENV_PATH: the default sibling admin-bridge repo is optional.
        level = logging.WARNING if os.getenv("TG_ENV_PATH") else logging.DEBUG
        logger.log(level, "tg_notify: tg.env not found at %s (telegram alerts off)", _TG_ENV)
        return
    for line in _TG_ENV.read_text(encoding="utf-8").splitlines():
        if line.startswith("BOT_TOKEN="):
            _TG_TOKEN = line.split("=", 1)[1].strip()
        elif line.startswith("CHAT_ID="):
            _TG_CHAT_ID = int(line.split("=", 1)[1].strip())


_load_tg_env()

if _TG_TOKEN:
    # tg.env is outside config.py, so log_redact's config scan misses this token: register it.
    from utils.log_redact import register_secret

    register_secret(_TG_TOKEN)


# Alerts Telegram could not take, oldest first: {"at": epoch, "text": redacted HTML, "log": bool}.
# Kept on disk too, so a restart during the outage does not lose them.
_OUTBOX_PATH = str(Path(__file__).parent.parent / "data" / "telegram_outbox.json")
_OUTBOX_MAX = 50
_OUTBOX_RETRY_S = 60
_OUTBOX_BATCH_CHARS = 3500  # Telegram's limit is 4096 per message
_outbox: list[dict] = []
_outbox_dropped = 0
_outbox_loaded = False
_outbox_flushing = False
_outbox_task: asyncio.Task | None = None


async def _send(text: str, preview: bool = True, log: bool = False) -> bool:
    """Send to Telegram, never raises; True when delivered or queued for when the network is back.
    log marks a forwarded log line: the file still has it, so a full outbox drops those first."""
    if not _TG_TOKEN or not _TG_CHAT_ID:
        return False
    at = time.time()
    _load_outbox()
    if _outbox:
        # Behind the older ones, so a recovery notice never overtakes its alert.
        _enqueue(text, at, log)
        await _flush_outbox()
        return True
    result = await _post(text, preview)
    if result is None:
        _enqueue(text, at, log)
        return True
    return result


def resume_outbox() -> None:
    """Deliver alerts a previous process left queued; call once at startup."""
    if not _TG_TOKEN or not _TG_CHAT_ID:
        return
    _load_outbox()
    if _outbox:
        _start_drain()


def _load_outbox() -> None:
    global _outbox_loaded, _outbox_dropped
    if _outbox_loaded:
        return
    _outbox_loaded = True
    try:
        from utils.storage import load_json

        data = load_json(_OUTBOX_PATH, {})
        _outbox.extend(
            {"at": float(i["at"]), "text": str(i["text"]), "log": bool(i.get("log"))}
            for i in data.get("items", [])
        )
        _outbox_dropped = int(data.get("dropped", 0))
    except Exception as e:
        logger.warning("tg_notify: outbox load failed: %s", type(e).__name__)


def _save_outbox() -> None:
    try:
        from utils.storage import save_json

        save_json(_OUTBOX_PATH, {"items": _outbox, "dropped": _outbox_dropped})
    except Exception as e:
        logger.warning("tg_notify: outbox save failed: %s", type(e).__name__)


def _enqueue(text: str, at: float, log: bool) -> None:
    global _outbox_dropped
    _outbox.append({"at": at, "text": redact(text), "log": log})
    # Concurrent sends can fail out of order.
    _outbox.sort(key=lambda item: item["at"])
    # Not while a batch is in flight: it may be delivering the very item dropped here.
    while len(_outbox) > _OUTBOX_MAX and not _outbox_flushing:
        _outbox.pop(next((i for i, item in enumerate(_outbox) if item["log"]), 0))
        _outbox_dropped += 1
    _save_outbox()
    _start_drain()


def _start_drain() -> None:
    global _outbox_task
    if _outbox_task is None or _outbox_task.done():
        _outbox_task = fire_and_forget(_drain_outbox(), "tg_outbox_drain")


async def _drain_outbox() -> None:
    while _outbox:
        await asyncio.sleep(_OUTBOX_RETRY_S)
        await _flush_outbox()


async def _flush_outbox() -> None:
    """Post queued alerts in order, several per message; stop when Telegram cannot take one now."""
    global _outbox_flushing, _outbox_dropped
    from utils.i18n import t as _t

    if _outbox_flushing:
        return
    _outbox_flushing = True
    alone = False
    try:
        while _outbox:
            dropped = _outbox_dropped
            batch, text = _next_batch(dropped, alone)
            result = await _post(text, preview=False)
            if result is None:
                return
            if result:
                logger.info("tg_notify: %d queued alerts delivered", len(batch))
                _outbox_dropped -= dropped
            elif len(batch) > 1:
                # Refused for the content of one of them: go one by one to find it.
                alone = True
                continue
            else:
                logger.warning("tg_notify: a queued alert was refused, discarded")
                note = _t("tg_outbox_refused")
                if batch[0]["text"] != note:
                    batch[0]["text"] = note
                    _save_outbox()
                    continue
            # By identity: a concurrent sender may have queued more meanwhile.
            done = {id(item) for item in batch}
            _outbox[:] = [item for item in _outbox if id(item) not in done]
            _save_outbox()
    finally:
        _outbox_flushing = False


def _next_batch(dropped: int, alone: bool) -> tuple[list[dict], str]:
    """The oldest alerts that fit one message (only the first if alone), and that message."""
    from config import KST
    from utils.i18n import t as _t

    batch: list[dict] = []
    parts: list[str] = []
    size = 0
    for item in _outbox:
        when = datetime.fromtimestamp(item["at"], KST).strftime("%m-%d %H:%M")
        part = f"🕒 {when}\n{item['text']}"
        if batch and (alone or size + len(part) > _OUTBOX_BATCH_CHARS):
            break
        batch.append(item)
        parts.append(part)
        size += len(part) + 2
    head = _t("tg_outbox_header").format(n=len(batch))
    if dropped:
        head += "\n" + _t("tg_outbox_dropped").format(n=dropped)
    return batch, "\n\n".join([head, *parts])


async def _post(text: str, preview: bool) -> bool | None:
    """POST one message; True delivered, False refused for its content, None when a later try may work."""
    # Escaped marker: a raw "<redacted>" tag makes Telegram reject the HTML message.
    text = redact(text).replace("<redacted>", "&lt;redacted&gt;")
    try:
        from utils.http_session import get_session

        url = f"https://api.telegram.org/bot{_TG_TOKEN}/sendMessage"
        payload = {"chat_id": _TG_CHAT_ID, "text": text[:4000], "parse_mode": "HTML"}
        if not preview:
            payload["link_preview_options"] = {"is_disabled": True}
        async with get_session().post(url, json=payload) as resp:
            if resp.status == 200:
                return True
            status = resp.status
        if status != 400:
            logger.warning("tg_notify: send failed status=%s", status)
            return None
        # 400 means Telegram rejected the markup, not the message. An operator
        # alert is worth more unformatted than not at all, so retry as plain text.
        plain = html.unescape(re.sub(r"<[^>]+>", "", text))[:4000]
        plain_payload = {"chat_id": _TG_CHAT_ID, "text": plain}
        if not preview:
            plain_payload["link_preview_options"] = {"is_disabled": True}
        async with get_session().post(url, json=plain_payload) as resp2:
            if resp2.status == 200:
                return True
            logger.warning("tg_notify: send failed status=400, plain retry status=%s", resp2.status)
            return False if resp2.status == 400 else None
    except Exception as e:
        # Log the exception type only, not str(e): the request URL embeds the
        # bot token, and some exception types stringify the full URL.
        logger.warning("tg_notify: send error: %s", type(e).__name__)
        return None


async def notify_lockdown(reason: str, duration_min: int) -> None:
    """Alert when the bot enters automatic lockdown mode."""
    from config import KST

    now_kst = datetime.now(KST)
    text = (
        f"🔒 <b>LOCKDOWN ACTIVATED</b>\n"
        f"Reason: <code>{html.escape(reason)}</code>\n"
        f"Duration: {duration_min} min (auto-unlock)\n"
        f"Whitelist: guild bypass active\n"
        f"Time: {now_kst.strftime('%H:%M:%S KST')}"
    )
    await _send(text)


async def notify_missing_ko_names(items: list[tuple[str, str]]) -> bool:
    """Ask the operator to add Korean names for Korea NT players shown in English; True if sent."""
    lines = "\n".join(f"<code>{html.escape(pid)}</code> {html.escape(name)}" for pid, name in items)
    return await _send(f"🇰🇷 <b>Korean name missing (utils/kor_nt_names_espn.json)</b>\n{lines}")


async def notify_missing_ark_names(tickers: list[str]) -> bool:
    """Ask the operator to add Korean names for ARK tickers shown as tickers; True if sent."""
    from utils.i18n import t as _t

    lines = "\n".join(f"<code>{html.escape(t)}</code>" for t in tickers)
    return await _send(f"🌳 <b>{_t('tg_ark_name_missing')}</b>\n{lines}")


async def notify_f1_ics_stale(first_session: str) -> bool:
    """Ask the operator to point F1_ICS_URL at the new season; True if sent."""
    return await _send(
        "🏎 <b>F1 ICS has no upcoming sessions</b>\n"
        f"OpenF1 lists one at <code>{html.escape(first_session)}</code>.\n"
        "Update <code>F1_ICS_URL</code> in bss.env and restart the bot."
    )


# Forwards share the operator chat with ban/lockdown alerts and Telegram throttles a chat at
# ~20 msg/min, so a DM raid must not crowd those out: 5/min overall, 2/min per user.
_DM_FWD_WINDOW_SEC = 60
_DM_FWD_MAX_TOTAL = 5
_DM_FWD_MAX_PER_USER = 2
_dm_fwd_times: list[tuple[float, int]] = []
_dm_fwd_dropped = 0


async def notify_user_dm(user_id: int, user_name: str, content: str) -> None:
    """Forward a user's DM to the operator, capped overall and per user; drops are counted."""
    global _dm_fwd_dropped
    from config import KST

    now = time.monotonic()
    _dm_fwd_times[:] = [(t, u) for t, u in _dm_fwd_times if now - t <= _DM_FWD_WINDOW_SEC]
    per_user = sum(1 for _, u in _dm_fwd_times if u == user_id)
    if len(_dm_fwd_times) >= _DM_FWD_MAX_TOTAL or per_user >= _DM_FWD_MAX_PER_USER:
        _dm_fwd_dropped += 1
        return
    _dm_fwd_times.append((now, user_id))
    dropped, _dm_fwd_dropped = _dm_fwd_dropped, 0

    now_kst = datetime.now(KST)
    # Cut before escaping: escaping can grow text 6x, and a cut entity breaks the HTML.
    body = html.escape(content[:600]) + ("…" if len(content) > 600 else "")
    text = (
        f"💬 <b>User DM</b>\n"
        f"From: {html.escape(user_name)} (<code>{user_id}</code>)\n"
        f"Time: {now_kst.strftime('%m-%d %H:%M KST')}\n"
        f"<blockquote>{body}</blockquote>"
    )
    if dropped:
        text += f"\n(+{dropped} more DMs not forwarded; see the user_dm table)"
    await _send(text, preview=False)


async def notify_temp_ban(user_id: int, duration_sec: int = 300, strike: int = 1) -> None:
    """Send an immediate alert when a temp ban is applied."""
    from config import KST

    now_kst = datetime.now(KST)
    dur = f"{duration_sec // 3600} h" if duration_sec >= 3600 else f"{duration_sec // 60} min"
    text = (
        f"🚨 <b>Temp Ban</b>\n"
        f"User: <code>{user_id}</code>\n"
        f"Reason: Rate limit exceeded (strike {strike} in 48h)\n"
        f"Duration: {dur}\n"
        f"Time: {now_kst.strftime('%H:%M:%S KST')}"
    )
    await _send(text)


_COOLDOWN_SEC = 300  # 5 minutes per (logger_name, exc_class) key

_error_last_sent: dict[str, datetime] = {}
_error_suppressed: dict[str, int] = defaultdict(int)


# Discord reconnect ERRORs come in bursts during host network outages and would fill the outbox;
# only a reconnect run that keeps going this long is forwarded, once per run.
_RECONNECT_FORWARD_AFTER_S = 30 * 60
_RECONNECT_RUN_GAP_S = 10 * 60
_reconnect_run: dict[str, float] = {}


def _reconnect_persistent() -> bool:
    """Track the current reconnect run; True once when it has lasted _RECONNECT_FORWARD_AFTER_S."""
    now = time.monotonic()
    if now - _reconnect_run.get("last", -1e18) > _RECONNECT_RUN_GAP_S:
        _reconnect_run.clear()
        _reconnect_run["first"] = now
    _reconnect_run["last"] = now
    if (
        "forwarded" not in _reconnect_run
        and now - _reconnect_run["first"] >= _RECONNECT_FORWARD_AFTER_S
    ):
        _reconnect_run["forwarded"] = now
        return True
    return False


class TelegramLogHandler(logging.Handler):
    """Forwards ERROR records to Telegram; repeats of a (logger_name, exception_class) within 5 min
    are suppressed and counted into the next sent message."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return  # No event loop yet (startup / import time)
        try:
            if (
                record.name.startswith("discord.")
                and "reconnect" in record.getMessage()
                and not _reconnect_persistent()
            ):
                return
        except Exception:  # noqa: S110 - logging from inside a log handler would recurse
            pass
        fire_and_forget(self._handle(record), "tg_error_forward")

    async def _handle(self, record: logging.LogRecord) -> None:
        exc_class = (
            type(record.exc_info[1]).__name__ if record.exc_info and record.exc_info[1] else "Error"
        )
        key = f"{record.name}:{exc_class}"
        now = datetime.now(timezone.utc)

        # Purge stale entries (older than 1 hour) to prevent unbounded growth
        stale = [k for k, v in _error_last_sent.items() if (now - v).total_seconds() > 3600]
        for k in stale:
            _error_last_sent.pop(k, None)
            _error_suppressed.pop(k, None)

        last = _error_last_sent.get(key)
        if last and (now - last).total_seconds() < _COOLDOWN_SEC:
            _error_suppressed[key] += 1
            return

        suppressed = _error_suppressed.pop(key, 0)
        _error_last_sent[key] = now

        tb_text = ""
        if record.exc_info:
            # exc_text is the copy log_redact already scrubbed.
            tb = record.exc_text or redact("".join(traceback.format_exception(*record.exc_info)))
            tail = [l for l in tb.splitlines() if l.strip()]
            tb_text = "\n<pre>" + html.escape("\n".join(tail[-3:])) + "</pre>"

        msg = record.getMessage()
        if len(msg) > 300:
            msg = msg[:300] + "..."
        # A traceback carries <module>, <lambda>, <Handle ...>; unescaped they
        # read as markup and Telegram answers 400.
        msg = html.escape(msg)

        from config import KST

        now_kst = datetime.now(KST)
        suppressed_note = f"\n<i>(+{suppressed} suppressed in last 5min)</i>" if suppressed else ""

        text = (
            f"⚠️ <b>ERROR</b> [{html.escape(record.name)}]\n"
            f"<code>{html.escape(exc_class)}</code>: {msg}"
            f"{tb_text}"
            f"{suppressed_note}\n"
            f"{now_kst.strftime('%H:%M:%S KST')}"
        )
        await _send(text, log=True)
