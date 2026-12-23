"""Single-instance guard: run.bat's kill filter misses a `python bot.py` started from the
project dir, so a second process fails an exclusive lock in data/ and exits (OS frees it on death)."""

import logging
import os
import sys

logger = logging.getLogger(__name__)

# Kept alive for the process lifetime: closing the handle releases the lock.
_lock_file = None

DEFAULT_LOCK_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "bot.lock")


def _try_lock(handle) -> bool:
    """Take an exclusive non-blocking lock. False means another process holds it."""
    try:
        if sys.platform == "win32":
            import msvcrt

            # msvcrt locks a byte range at the current file position (append
            # mode); if content is ever written, seek to 0 first so both processes contend for the same byte.
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def acquire(lock_path: str = DEFAULT_LOCK_PATH) -> bool:
    """True when the lock was taken, False when another instance holds it.
    An unwritable lock path returns True: a filesystem problem must never keep the bot down.
    """
    global _lock_file

    try:
        os.makedirs(os.path.dirname(lock_path), exist_ok=True)
        handle = open(lock_path, "a+b")
    except OSError as e:
        logger.warning("single-instance lock unavailable (%s): starting anyway", e)
        return True

    if not _try_lock(handle):
        handle.close()
        return False

    # The file stays empty on purpose: msvcrt locks a byte range from the current
    # file position, and truncating the file drops that range along with the lock.
    _lock_file = handle
    return True


def acquire_or_exit(lock_path: str = DEFAULT_LOCK_PATH) -> None:
    """Exit with a clear message when another instance is already running."""
    if acquire(lock_path):
        return
    logger.critical(
        "another bot instance already holds %s — refusing to start a duplicate "
        "(it would double-send every DM and scheduled post)",
        lock_path,
    )
    print(f"[ERROR] Bot already running (lock held: {lock_path}). Exiting.", file=sys.stderr)
    raise SystemExit(1)
