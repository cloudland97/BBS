"""Escalate persistent upstream-source failures to Telegram (they log below ERROR, so never page).
One alert per streak lasting after_s (wall-clock), recovery after recover_after_s; state in data/."""

import html
import logging
import os
import time
from datetime import datetime

from utils.tasks import fire_and_forget

logger = logging.getLogger(__name__)

_streaks: dict[str, dict] = {}
_alerted: set[str] = set()
_successes: dict[str, float] = {}
# Alerted sources whose alert never reached Telegram: their recovery stays silent.
_undelivered: set[str] = set()
_UNDELIVERED_RETRY_S = 600.0
_undelivered_retry_at: dict[str, float] = {}
_REMIND_AFTER_S = 24 * 3600.0
_now = time.time


def window_reached(elapsed: float, after_s: float) -> bool:
    """True once *elapsed* covers *after_s*, with slack for loop ticks that land a little early."""
    return elapsed + min(after_s / 4, 300.0) >= after_s


# Failures of one source closer than this are one burst (concurrent callers), not consecutive attempts.
_BURST_WINDOW_S = 2.0
_last_failure_at: dict[str, float] = {}
_monotonic = time.monotonic

# A streak idle longer than max(2 * after_s, this) restarts, so a leftover failure
# from a stopped poller cannot combine with one new failure days later.
_STREAK_STALE_FLOOR_S = 6 * 3600.0

# Module-level so tests can point it at a temporary directory.
_STATE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(__file__)), "data", "failure_alert_state.json"
)
_loaded = False


def _load_state() -> None:
    """Restore counters from disk once per process."""
    global _loaded
    if _loaded:
        return
    _loaded = True
    try:
        from utils.storage import load_json

        data = load_json(_STATE_PATH, {})
        streaks = data.get("streaks")
        loaded_at = _now()
        if isinstance(streaks, dict):
            for source, entry in streaks.items():
                if isinstance(entry, bool):
                    continue
                if isinstance(entry, int) and entry > 0:
                    _streaks[str(source)] = {"count": entry, "first_at": loaded_at}
                elif isinstance(entry, dict):
                    count, first_at = entry.get("count"), entry.get("first_at")
                    if (
                        isinstance(count, int)
                        and count > 0
                        and isinstance(first_at, (int, float))
                        and not isinstance(first_at, bool)
                    ):
                        last_at = entry.get("last_at")
                        if not isinstance(last_at, (int, float)) or isinstance(last_at, bool):
                            last_at = first_at
                        _streaks[str(source)] = {
                            "count": count,
                            "first_at": float(first_at),
                            "last_at": float(last_at),
                        }
                        for clock in ("alerted_at", "since"):
                            value = entry.get(clock)
                            if isinstance(value, (int, float)) and not isinstance(value, bool):
                                _streaks[str(source)][clock] = float(value)
        alerted = data.get("alerted")
        if isinstance(alerted, list):
            _alerted.update(str(source) for source in alerted)
        successes = data.get("successes")
        if isinstance(successes, dict):
            for source, first_ok in successes.items():
                if isinstance(first_ok, bool) or str(source) not in _alerted:
                    continue
                if isinstance(first_ok, int):
                    _successes[str(source)] = loaded_at
                elif isinstance(first_ok, float):
                    _successes[str(source)] = first_ok
        undelivered = data.get("undelivered")
        if isinstance(undelivered, list):
            _undelivered.update(str(s) for s in undelivered if str(s) in _alerted)
    except Exception as e:
        logger.warning("failure_alert state load failed: %s %s", type(e).__name__, e)


def _save_state() -> None:
    """Write counters to disk; a failure here must never break the caller."""
    try:
        from utils.storage import save_json

        save_json(
            _STATE_PATH,
            {
                "streaks": _streaks,
                "alerted": sorted(_alerted),
                "successes": _successes,
                "undelivered": sorted(_undelivered),
            },
        )
    except Exception as e:
        logger.debug("failure_alert state save failed: %s %s", type(e).__name__, e)


async def _notify(text: str) -> bool:
    from utils.tg_notify import _send

    return await _send(text)


# A failing alert whose send fails is re-armed this many times, so a Telegram
# outage (or no Telegram config) cannot turn every failing tick into a retry.
_ALERT_SEND_ATTEMPTS = 3
_send_failures: dict[str, int] = {}


async def _deliver(source: str, text: str, *, alerted: bool, quiet: bool = False) -> None:
    if await _notify(text):
        _send_failures.pop(source, None)
        if alerted and source in _undelivered:
            _undelivered.discard(source)
            _save_state()
        return
    if quiet:
        # Retry of a given-up alert: it stays undelivered until it lands or the source recovers.
        logger.debug("upstream '%s' alert retry not delivered", source)
        return
    if not alerted:
        # A lost recovery notice is cheap; re-arming it would retry on every healthy fetch.
        logger.warning("upstream '%s' recovery notice not delivered", source)
        return
    tries = _send_failures.get(source, 0) + 1
    _send_failures[source] = tries
    if tries >= _ALERT_SEND_ATTEMPTS:
        logger.warning("upstream '%s' alert not delivered after %d tries; giving up", source, tries)
        _undelivered.add(source)
        _save_state()
        return
    _alerted.discard(source)
    _successes.pop(source, None)
    _save_state()
    logger.warning("upstream '%s' alert not delivered - will retry on next failure", source)


def record_failure(source: str, *, after_s: float, detail: str = "") -> None:
    """Count a consecutive failure for *source*; alert once the streak has lasted *after_s*."""
    _load_state()
    now = _monotonic()
    last = _last_failure_at.get(source)
    if last is not None and now - last < _BURST_WINDOW_S:
        return
    _last_failure_at[source] = now
    wall = _now()
    streak = _streaks.get(source)
    carried = None
    if streak is not None and wall - streak.get("last_at", streak["first_at"]) > max(
        2 * after_s, _STREAK_STALE_FLOOR_S
    ):
        carried = streak
        streak = None
    if streak is None:
        streak = _streaks[source] = {"count": 0, "first_at": wall}
        if carried is not None and source in _alerted:
            # A once-a-day source resets daily; keep the alert clock so the reminder still comes.
            streak["alerted_at"] = carried.get("alerted_at", carried["first_at"])
            streak["since"] = carried.get("since", carried["first_at"])
    streak["count"] += 1
    streak["last_at"] = wall
    n = streak["count"]
    elapsed = wall - streak["first_at"]
    _successes.pop(source, None)
    crossed = (
        source not in _alerted
        and window_reached(elapsed, after_s)
        and n >= (2 if after_s > 0 else 1)
    )
    if crossed:
        _alerted.add(source)
        streak["alerted_at"] = wall
    # One write per call: the streak count changed, which is the value a restart
    # has to see. Nothing below this line mutates state (only _deliver, on a failed send).
    _save_state()
    if crossed:
        logger.warning("upstream '%s' failing (%d consecutive) - telegram alert queued", source, n)
        text = _alert_text("tg_upstream_failing", source, n, detail, minutes=int(elapsed // 60))
        fire_and_forget(_deliver(source, text, alerted=True), f"upstream_alert:{source}")
        return
    if (
        source in _alerted
        and source not in _undelivered
        and window_reached(wall - streak.get("alerted_at", streak["first_at"]), _REMIND_AFTER_S)
    ):
        streak["alerted_at"] = wall
        _save_state()
        logger.warning(
            "upstream '%s' still failing (%d consecutive) - telegram reminder queued", source, n
        )
        since = wall - streak.get("since", streak["first_at"])
        text = _alert_text("tg_upstream_still_failing", source, n, detail, hours=int(since // 3600))
        fire_and_forget(
            _deliver(source, text, alerted=True, quiet=True), f"upstream_remind:{source}"
        )
        return
    if source not in _undelivered:
        return
    retry_at = _undelivered_retry_at.get(source)
    if retry_at is not None and now - retry_at < _UNDELIVERED_RETRY_S:
        return
    _undelivered_retry_at[source] = now
    logger.debug("upstream '%s' failing - retrying undelivered alert", source)
    text = _alert_text("tg_upstream_failing", source, n, detail, minutes=int(elapsed // 60))
    fire_and_forget(_deliver(source, text, alerted=True, quiet=True), f"upstream_alert:{source}")


def _time_text() -> str:
    from config import KST

    return datetime.now(KST).strftime("%m-%d %H:%M")


def _detail_line(detail: str) -> str:
    from utils.i18n import t as _t
    from utils.log_redact import redact

    detail = redact(detail)
    return _t("tg_upstream_detail").format(detail=html.escape(detail)) if detail else ""


def _alert_text(key: str, source: str, n: int, detail: str, **span: int) -> str:
    from utils.i18n import t as _t

    return _t(key).format(
        source=html.escape(source), n=n, detail=_detail_line(detail), time=_time_text(), **span
    )


def record_success(source: str, *, recover_after_s: float = 0.0) -> None:
    """Reset the streak; send a recovery notice if this source had alerted (after recover_after_s)."""
    _load_state()
    _last_failure_at.pop(source, None)
    # Only write when something actually changed: this runs after every healthy
    # fetch, and rewriting an unchanged file on each one is pure disk churn.
    changed = _streaks.pop(source, None) is not None
    if source in _undelivered:
        # The operator never saw the alert, so a recovery notice would be noise.
        for state in (_successes, _send_failures, _undelivered_retry_at):
            state.pop(source, None)
        _alerted.discard(source)
        _undelivered.discard(source)
        _save_state()
        logger.info("upstream '%s' recovered - alert was never delivered, no notice sent", source)
        return
    was_alerted = source in _alerted
    if was_alerted:
        first_ok = _successes.setdefault(source, _now())
        if recover_after_s > 0 and not window_reached(_now() - first_ok, recover_after_s):
            _save_state()
            return
        _successes.pop(source, None)
    _alerted.discard(source)
    if changed or was_alerted:
        _save_state()
    if not was_alerted:
        return
    from utils.i18n import t as _t

    text = _t("tg_upstream_recovered").format(source=html.escape(source), time=_time_text())
    _send_failures.pop(source, None)
    logger.info("upstream '%s' recovered - telegram notice queued", source)
    fire_and_forget(_deliver(source, text, alerted=False), f"upstream_recovery:{source}")
