import asyncio
import html
import logging
import os
import re
import time
import traceback
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from config import KST
from utils import http_session
from utils.i18n import t as _t
from utils.log_redact import redact, register_secret
from utils.storage import load_json, save_json
from utils.tasks import fire_and_forget

logger = logging.getLogger(__name__)

_TG_ENV = Path(
    os.getenv("TG_ENV_PATH", str(Path(__file__).parent.parent.parent / "BBS-SCV" / "tg.env"))
)
_TG_TOKEN: str | None = None
_TG_CHAT_ID: int | None = None
# Set at import, logged by bot.setup_logging: no log handler exists yet when this module loads.
ENV_PROBLEM: str | None = None


# Must not raise: every loop module imports this one, so an exception here is a restart loop.
def _load_tg_env() -> None:
    global _TG_TOKEN, _TG_CHAT_ID, ENV_PROBLEM
    if not _TG_ENV.exists():
        if os.getenv("TG_ENV_PATH"):
            ENV_PROBLEM = f"tg.env not found at {_TG_ENV}"
        return
    try:
        for line in _TG_ENV.read_text(encoding="utf-8-sig").splitlines():
            if line.startswith("BOT_TOKEN="):
                _TG_TOKEN = line.split("=", 1)[1].strip()
            elif line.startswith("CHAT_ID="):
                _TG_CHAT_ID = int(line.split("=", 1)[1].strip())
    except (OSError, ValueError) as e:
        _TG_TOKEN = _TG_CHAT_ID = None
        ENV_PROBLEM = f"tg.env unreadable ({type(e).__name__})"
        return
    if not _TG_TOKEN or not _TG_CHAT_ID:
        ENV_PROBLEM = "tg.env has no BOT_TOKEN or CHAT_ID"


_load_tg_env()

if _TG_TOKEN:
    register_secret(_TG_TOKEN)


_OUTBOX_PATH = str(Path(__file__).parent.parent / "data" / "telegram_outbox.json")
_OUTBOX_MAX = 50
_OUTBOX_RETRY_S = 60
_OUTBOX_BATCH_CHARS = 3500
_outbox: list[dict] = []
_outbox_dropped = 0
_outbox_loaded = False
_outbox_flushing = False
_outbox_task: asyncio.Task | None = None


async def _send(text: str, preview: bool = True, log: bool = False, dm: bool = False) -> bool:
    if not _TG_TOKEN or not _TG_CHAT_ID:
        return False
    at = time.time()
    _load_outbox()
    if _outbox:
        _enqueue(text, at, log, dm)
        await _flush_outbox()
        return True
    result = await _post(text, preview)
    if result is None:
        _enqueue(text, at, log, dm)
        return True
    return result


def resume_outbox() -> None:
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
        data = load_json(_OUTBOX_PATH, {})
        _outbox.extend(
            {
                "at": float(i["at"]),
                "text": str(i["text"]),
                "log": bool(i.get("log")),
                "dm": bool(i.get("dm")),
            }
            for i in data.get("items", [])
        )
        _outbox_dropped = int(data.get("dropped", 0))
    except Exception as e:
        logger.warning("tg_notify: outbox load failed: %s", type(e).__name__)


def _save_outbox() -> None:
    try:
        save_json(_OUTBOX_PATH, {"items": _outbox, "dropped": _outbox_dropped})
    except Exception as e:
        logger.warning("tg_notify: outbox save failed: %s", type(e).__name__)


def _evict_index() -> int:
    # Error logs go first, then forwarded user DMs (they stay in user_dm), alerts last: during
    # a Telegram outage a few accounts sending DMs must not push a real alert out.
    for kind in ("log", "dm"):
        for i, item in enumerate(_outbox):
            if item.get(kind):
                return i
    return 0


def _enqueue(text: str, at: float, log: bool, dm: bool = False) -> None:
    global _outbox_dropped
    _outbox.append({"at": at, "text": redact(text), "log": log, "dm": dm})
    _outbox.sort(key=lambda item: item["at"])
    while len(_outbox) > _OUTBOX_MAX and not _outbox_flushing:
        _outbox.pop(_evict_index())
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
    global _outbox_flushing, _outbox_dropped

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
                alone = True
                continue
            else:
                logger.warning("tg_notify: a queued alert was refused, discarded")
                note = _t("tg_outbox_refused")
                if batch[0]["text"] != note:
                    batch[0]["text"] = note
                    _save_outbox()
                    continue
            done = {id(item) for item in batch}
            _outbox[:] = [item for item in _outbox if id(item) not in done]
            _save_outbox()
    finally:
        _outbox_flushing = False


def _next_batch(dropped: int, alone: bool) -> tuple[list[dict], str]:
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
    # Escaped marker: a raw "<redacted>" tag makes Telegram reject the HTML message.
    text = redact(text).replace("<redacted>", "&lt;redacted&gt;")
    try:
        url = f"https://api.telegram.org/bot{_TG_TOKEN}/sendMessage"
        payload = {"chat_id": _TG_CHAT_ID, "text": text[:4000], "parse_mode": "HTML"}
        if not preview:
            payload["link_preview_options"] = {"is_disabled": True}
        async with http_session.get_session().post(url, json=payload) as resp:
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
        async with http_session.get_session().post(url, json=plain_payload) as resp2:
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
    await _send(
        _t("tg_lockdown").format(
            reason=html.escape(reason),
            minutes=duration_min,
            time=datetime.now(KST).strftime("%H:%M:%S KST"),
        )
    )


async def notify_missing_ko_names(items: list[tuple[str, str]]) -> bool:
    lines = "\n".join(f"<code>{html.escape(pid)}</code> {html.escape(name)}" for pid, name in items)
    return await _send(f"🇰🇷 <b>{_t('tg_ko_name_missing')}</b>\n{lines}")


async def notify_missing_ark_names(tickers: list[str]) -> bool:
    lines = "\n".join(f"<code>{html.escape(t)}</code>" for t in tickers)
    return await _send(f"🌳 <b>{_t('tg_ark_name_missing')}</b>\n{lines}")


async def notify_f1_ics_stale(first_session: str) -> bool:
    return await _send(_t("tg_f1_ics_stale").format(first=html.escape(first_session)))


_DM_FWD_WINDOW_SEC = 60
_DM_FWD_MAX_TOTAL = 5
_DM_FWD_MAX_PER_USER = 2
_dm_fwd_times: list[tuple[float, int]] = []
_dm_fwd_dropped = 0


async def notify_user_dm(user_id: int, user_name: str, content: str) -> None:
    global _dm_fwd_dropped

    now = time.monotonic()
    _dm_fwd_times[:] = [(t, u) for t, u in _dm_fwd_times if now - t <= _DM_FWD_WINDOW_SEC]
    per_user = sum(1 for _, u in _dm_fwd_times if u == user_id)
    if len(_dm_fwd_times) >= _DM_FWD_MAX_TOTAL or per_user >= _DM_FWD_MAX_PER_USER:
        _dm_fwd_dropped += 1
        return
    _dm_fwd_times.append((now, user_id))
    dropped, _dm_fwd_dropped = _dm_fwd_dropped, 0

    # Cut before escaping: escaping can grow text 6x, and a cut entity breaks the HTML.
    body = html.escape(content[:600]) + ("…" if len(content) > 600 else "")
    text = _t("tg_user_dm").format(
        name=html.escape(user_name),
        uid=user_id,
        time=datetime.now(KST).strftime("%m-%d %H:%M KST"),
        body=body,
    )
    if dropped:
        text += _t("tg_user_dm_dropped").format(n=dropped)
    await _send(text, preview=False, dm=True)


async def notify_temp_ban(user_id: int, duration_sec: int, strike: int) -> None:
    if duration_sec >= 3600:
        duration = _t("tg_duration_hours").format(n=duration_sec // 3600)
    else:
        duration = _t("tg_duration_minutes").format(n=duration_sec // 60)
    await _send(
        _t("tg_temp_ban").format(
            uid=user_id,
            strike=strike,
            duration=duration,
            time=datetime.now(KST).strftime("%H:%M:%S KST"),
        )
    )


_COOLDOWN_SEC = 300

_error_last_sent: dict[str, datetime] = {}
_error_suppressed: dict[str, int] = defaultdict(int)
_ERROR_KEYS_MAX = 200
_ERROR_WINDOW_MAX = 8
_error_forwarded: list[datetime] = []
_error_held: dict[str, int] = {}


def _error_window_full(now: datetime) -> bool:
    _error_forwarded[:] = [t for t in _error_forwarded if (now - t).total_seconds() < _COOLDOWN_SEC]
    return len(_error_forwarded) >= _ERROR_WINDOW_MAX


def _hold_error(logger_name: str) -> None:
    if not _error_held:
        fire_and_forget(_report_held_errors(), "tg_error_held")
    _error_held[logger_name] = _error_held.get(logger_name, 0) + 1


async def _report_held_errors() -> None:
    await asyncio.sleep(_COOLDOWN_SEC)
    held = sorted(_error_held.items(), key=lambda kv: -kv[1])
    _error_held.clear()
    names = ", ".join(f"{html.escape(name)} {n}" for name, n in held[:5])
    await _send(_t("tg_errors_held").format(n=sum(n for _, n in held), names=names), log=True)


_RECONNECT_FORWARD_AFTER_S = 30 * 60
_RECONNECT_RUN_GAP_S = 10 * 60
_reconnect_run: dict[str, float] = {}


def _reconnect_persistent() -> bool:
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
    def emit(self, record: logging.LogRecord) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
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
        msg = record.getMessage()
        # Numbers and addresses vary per occurrence of the same error.
        shape = re.sub(r"0x[0-9a-fA-F]+|\d+", "#", msg)[:200]
        key = f"{record.name}:{exc_class}:{shape}"
        now = datetime.now(timezone.utc)

        stale = [k for k, v in _error_last_sent.items() if (now - v).total_seconds() > 3600]
        for k in stale:
            _error_last_sent.pop(k, None)
            _error_suppressed.pop(k, None)

        last = _error_last_sent.get(key)
        if last and (now - last).total_seconds() < _COOLDOWN_SEC:
            _error_suppressed[key] += 1
            return

        if _error_window_full(now):
            _hold_error(record.name)
            return
        _error_forwarded.append(now)

        suppressed = _error_suppressed.pop(key, 0)
        _error_last_sent[key] = now
        while len(_error_last_sent) > _ERROR_KEYS_MAX:
            oldest = min(_error_last_sent, key=_error_last_sent.__getitem__)
            _error_last_sent.pop(oldest)
            _error_suppressed.pop(oldest, None)

        tb_text = ""
        if record.exc_info:
            tb = record.exc_text or redact("".join(traceback.format_exception(*record.exc_info)))
            tail = [l for l in tb.splitlines() if l.strip()]
            tb_text = "\n<pre>" + html.escape("\n".join(tail[-3:])) + "</pre>"

        if len(msg) > 300:
            msg = msg[:300] + "..."
        # A traceback carries <module>, <lambda>, <Handle ...>; unescaped they
        # read as markup and Telegram answers 400.
        msg = html.escape(msg)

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
