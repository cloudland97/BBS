"""Storage layer: state functions delegate to SQLite via utils.db_storage. load_json/save_json stay
concrete for JSON state files (matchcentre_fetch, market_kis, failure_alert) and test patching."""

import json
import os
import tempfile


def load_json(path: str, default=None):
    """Read a JSON file and return its contents. Returns default on any error."""
    if default is None:
        default = {}
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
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
            os.replace(tmp_path, path)
            break
        except PermissionError:
            if attempt == 4:
                raise
            import time

            time.sleep(0.1)


from utils.db_storage import (
    ensure_db,
    load_state,
    save_state,
    load_lineup_state,
    save_lineup_state,
    load_result_state,
    save_result_state,
    load_market_notified,
    save_market_notified,
    cleanup_market_notified,
    cleanup_old_state,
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


def ensure_json_files():
    """Initialize the SQLite database (the name predates the move off JSON files)."""
    ensure_db()
