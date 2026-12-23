"""Storage layer: state functions delegate to SQLite via utils.db_storage. load_json/save_json stay
concrete for JSON state files (matchcentre_fetch, market_kis, failure_alert) and test patching."""

import json
import logging
import os
import tempfile

logger = logging.getLogger(__name__)


def load_json(path: str, default=None):
    """Read a JSON file; default when it is missing, default plus a WARNING when it is unreadable."""
    if default is None:
        default = {}
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except Exception as e:
        # Type only: the file may hold a token and some decode errors quote the raw bytes.
        logger.warning("%s unreadable (%s); using default", path, type(e).__name__)
        return default


def save_json(path: str, data):
    """Atomically write data to a JSON file (tmp file + os.replace)."""
    dir_name = os.path.dirname(os.path.abspath(path))
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".tmp", dir=dir_name, delete=False, encoding="utf-8"
    ) as tmp:
        json.dump(data, tmp, ensure_ascii=False, indent=2)
        tmp_path = tmp.name
    for attempt in range(5):
        try:
            os.replace(tmp_path, path)  # noqa: TID251 - this is the shared writer
            break
        except PermissionError:
            if attempt == 4:
                raise
            import time

            time.sleep(0.1)


from utils.db_storage import (
    ensure_db,
    prune_dated_notification_keys,
    make_key,
    add_subscriber,
    remove_subscriber,
    get_subscribers_for_source,
    get_subscriber_mode,
    load_guild_settings,
    set_guild_channel,
    get_guild_channel_id,
    set_guild_feed_message,
    get_guild_feed_message,
)
