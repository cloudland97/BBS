"""Reusable decorators for BBS Bot."""

import asyncio
import logging
import functools

logger = logging.getLogger(__name__)


def _alert_after_s(loop_name: str) -> float:
    """600 s only for plain loops ticking under 10 min; 0 for alert-window/daily/high-criticality or unknown loops."""
    try:
        from utils.loop_registry import get_definition

        d = get_definition(loop_name)
        if d.alert_windows or d.daily_at or d.criticality == "high":
            return 0.0
        return 600.0 if d.interval_sec < 600 else 0.0
    except Exception:
        return 0.0


def _alert(loop_name: str, outcome: str, after_s: float, detail: str = "") -> None:
    """Best-effort failure_alert hook; alerting errors never reach the loop body."""
    try:
        from utils import failure_alert

        source = f"Loop {loop_name}"
        if outcome == "failure":
            failure_alert.record_failure(source, after_s=after_s, detail=detail)
        else:
            failure_alert.record_success(source, recover_after_s=300.0 if after_s > 0 else 0.0)
    except Exception as e:
        logger.error(
            "%s failure_alert hook failed: %s %s",
            loop_name,
            type(e).__name__,
            e,
            exc_info=True,
        )


def loop_error_handler(loop_name: str):
    """Wrap a loop body (under @tasks.loop) with standardized error handling and throttled
    loop-run recording; the body needs no try/except or record_loop_run."""

    loop_logger = logging.getLogger(f"loops.{loop_name}")
    after_s = _alert_after_s(loop_name)

    def decorator(func):
        @functools.wraps(func)
        async def wrapper(*args, **kwargs):
            # Heartbeat recording is bookkeeping, so it gets its own try — a
            # locked or unwritable DB here must not abort the loop body over a cosmetic write.
            try:
                from utils.database import record_loop_run

                await asyncio.to_thread(record_loop_run, loop_name)
            except Exception as e:
                logger.warning("%s heartbeat record failed: %s %s", loop_name, type(e).__name__, e)
            try:
                result = await func(*args, **kwargs)
            except Exception as e:
                # WARNING keeps the generic ERROR forwarder quiet; failure_alert pages per loop.
                loop_logger.warning(
                    "%s error: %s %s", loop_name, type(e).__name__, e, exc_info=True
                )
                _alert(loop_name, "failure", after_s, f"{type(e).__name__}: {e}")
                return None
            _alert(loop_name, "success", after_s)
            return result

        return wrapper

    return decorator
