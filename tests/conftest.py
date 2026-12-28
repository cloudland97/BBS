import datetime as _datetime
import os
import pathlib
import sys
import types

discord_stub = types.ModuleType("discord")
discord_stub.Intents = type("Intents", (), {"default": classmethod(lambda cls: cls())})

_ui = types.ModuleType("discord.ui")


def _view_init(self, *_a, **_kw):
    self.children = []


_ui.View = type(
    "View",
    (),
    {
        "__init_subclass__": classmethod(lambda cls, **kw: None),
        "__init__": _view_init,
        "stop": lambda self: None,
        "add_item": lambda self, item: self.children.append(item),
        "clear_items": lambda self: self.children.clear(),
    },
)
_ui.LayoutView = type("LayoutView", (_ui.View,), {})
_ui.DynamicItem = type(
    "DynamicItem",
    (),
    {
        "__class_getitem__": classmethod(lambda cls, _item: cls),
        "__init_subclass__": classmethod(lambda cls, **kw: None),
        "__init__": lambda self, item, **kw: setattr(self, "item", item),
    },
)
_ui.ActionRow = type("ActionRow", (_ui.View,), {})
_ui.Container = type("Container", (_ui.View,), {})
_ui.TextDisplay = type("TextDisplay", (), {"__init__": lambda self, *a, **kw: None})
_ui.Separator = type("Separator", (), {"__init__": lambda self, *a, **kw: None})
_ui.button = lambda **kw: lambda f: f
_ui.Button = type(
    "Button",
    (),
    {"__init__": lambda self, *a, **kw: self.__dict__.update(kw), "callback": None},
)
_ui.Select = type("Select", (), {"__init__": lambda self, *a, **kw: None})
_ui.Modal = type("Modal", (), {"__init_subclass__": classmethod(lambda cls, **kw: None)})
_ui.TextInput = type("TextInput", (), {"__init__": lambda self, *a, **kw: None})
discord_stub.ui = _ui

discord_stub.ButtonStyle = type(
    "ButtonStyle", (), {"secondary": 0, "primary": 1, "success": 2, "danger": 3}
)
discord_stub.SeparatorSpacing = type("SeparatorSpacing", (), {"small": 0, "large": 1})
discord_stub.TextStyle = type("TextStyle", (), {"short": 0, "paragraph": 1})
discord_stub.SelectOption = type("SelectOption", (), {"__init__": lambda self, *a, **kw: None})
discord_stub.NotFound = Exception
discord_stub.HTTPException = Exception
discord_stub.Forbidden = Exception
discord_stub.AllowedMentions = type("AllowedMentions", (), {"none": staticmethod(lambda: object())})
discord_stub.Activity = type("Activity", (), {"__init__": lambda self, *a, **kw: None})
discord_stub.ActivityType = type("ActivityType", (), {"watching": 0})

discord_stub.app_commands = types.ModuleType("discord.app_commands")
discord_stub.app_commands.default_permissions = lambda **kw: lambda f: f
discord_stub.app_commands.guild_only = lambda: lambda f: f

_ext = types.ModuleType("discord.ext")
_commands = types.ModuleType("discord.ext.commands")


class _StubBot:
    def __init__(self, *args, **kwargs):
        pass

    def event(self, func):
        return func

    def run(self, *args, **kwargs):
        raise AssertionError("bot.run() must never be called from a test")


_commands.Bot = _StubBot
_tasks = types.ModuleType("discord.ext.tasks")


class _StubTaskLoop:
    def __init__(self, coro, *, time=None, **_kwargs):
        self.coro = coro
        self._running = False
        if time is None:
            self.time = None
        elif isinstance(time, _datetime.time):
            self.time = [time]
        else:
            self.time = list(time)

    def before_loop(self, func):
        return func

    def is_running(self):
        return self._running

    def start(self, *args, **kwargs):
        self._running = True

    def __call__(self, *args, **kwargs):
        return self.coro(*args, **kwargs)


_tasks.loop = lambda **kw: lambda f: _StubTaskLoop(f, **kw)
_ext.commands = _commands
_ext.tasks = _tasks

sys.modules["discord"] = discord_stub
sys.modules["discord.ui"] = _ui
sys.modules["discord.ext"] = _ext
sys.modules["discord.ext.commands"] = _commands
sys.modules["discord.ext.tasks"] = _tasks
sys.modules["discord.app_commands"] = discord_stub.app_commands

dotenv_stub = types.ModuleType("dotenv")
dotenv_stub.load_dotenv = lambda *a, **kw: None
sys.modules["dotenv"] = dotenv_stub

aiohttp_stub = types.ModuleType("aiohttp")
aiohttp_stub.ClientSession = type(
    "ClientSession", (), {"__init__": lambda self, *a, **kw: None, "closed": False}
)
aiohttp_stub.ClientTimeout = type("ClientTimeout", (), {"__init__": lambda self, *a, **kw: None})
aiohttp_stub.ClientResponseError = type("ClientResponseError", (Exception,), {})
aiohttp_stub.ClientConnectorError = type("ClientConnectorError", (OSError,), {})
sys.modules.setdefault("aiohttp", aiohttp_stub)

os.environ["TG_ENV_PATH"] = os.devnull
os.environ.setdefault("DISCORD_TOKEN", "test")
os.environ.setdefault("SPURS_ICS_URL", "http://test")
os.environ.setdefault("F1_ICS_URL", "http://test")
os.environ.setdefault("FOOTBALL_DATA_TOKEN", "test")

import pytest


@pytest.fixture(autouse=True)
def _refuse_the_live_database(monkeypatch):
    import sqlite3

    real_connect = sqlite3.connect
    live = str(pathlib.Path(__file__).resolve().parent.parent / "data" / "bbs.db")

    def _guarded(target, *args, **kwargs):
        if str(target) == live:
            raise AssertionError(f"test opened the live database: {target}")
        return real_connect(target, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", _guarded)


def _clear_result_caches():
    from loops import booth as loops_booth
    from loops import content as loops_content
    from utils import (
        ark_fetch,
        db_storage,
        delivery,
        exchange,
        f1_fetch,
        football_data,
        market_fetch,
        market_rates,
        market_views,
        morning_fetch,
        pubg_fetch,
        pubg_presenters,
        treasury_edgar_fetch,
    )
    from utils.rate_limit import WindowRateLimiter

    db_storage._subscribers_cache.clear()
    delivery._quiet_cache = None
    exchange._exrate_cache.clear()
    exchange._last_good = None
    market_fetch._market_cache.clear()
    market_fetch._coin_cache.clear()
    market_rates._rate_cache.clear()
    morning_fetch._kma_cache.clear()
    morning_fetch._kr_air_cache.clear()
    morning_fetch._openmeteo_stale.clear()
    loops_booth._sent_keys.clear()
    loops_content._morning_retry.clear()
    morning_fetch._special_date_cache.clear()
    morning_fetch._special_date_unclean.clear()
    morning_fetch._intl_wx_cache.clear()
    morning_fetch._intl_aq_cache.clear()
    ark_fetch._tp_cache.clear()
    ark_fetch._recent_tickers_cache.clear()
    ark_fetch._raw_cache.clear()
    ark_fetch._extended_cache.clear()
    ark_fetch._extended_last = None
    treasury_edgar_fetch._filings_cache.clear()
    market_views._history_cache.clear()
    pubg_presenters._result_cache.clear()
    f1_fetch._standings_cache.clear()
    f1_fetch._standings_last_good.clear()
    football_data._assists_cache.clear()
    pubg_fetch._blocked_until = 0.0
    pubg_fetch._first_429_at = None
    pubg_fetch._pubg_rate = WindowRateLimiter(rate=9, per=60.0)


@pytest.fixture(autouse=True)
def _isolate_failure_alert_state(tmp_path, monkeypatch):
    from utils import failure_alert, tg_notify, upstream_samples

    assert tg_notify._TG_TOKEN is None, "the real Telegram token was loaded into a test"
    monkeypatch.setattr(upstream_samples, "_DIR", tmp_path / "upstream_samples")
    upstream_samples._recent.clear()
    monkeypatch.setattr(tg_notify, "_OUTBOX_PATH", str(tmp_path / "telegram_outbox.json"))
    monkeypatch.setattr(tg_notify, "_outbox", [])
    monkeypatch.setattr(tg_notify, "_outbox_loaded", False)

    monkeypatch.setattr(failure_alert, "_STATE_PATH", str(tmp_path / "failure_alert_state.json"))
    monkeypatch.setattr(failure_alert, "_loaded", False)

    async def _no_telegram(_text):
        return True

    monkeypatch.setattr(failure_alert, "_notify", _no_telegram)
    failure_alert._streaks.clear()
    failure_alert._alerted.clear()
    failure_alert._successes.clear()
    failure_alert._send_failures.clear()
    failure_alert._last_failure_at.clear()
    failure_alert._undelivered.clear()
    failure_alert._undelivered_retry_at.clear()
    _clear_result_caches()
    yield
    failure_alert._streaks.clear()
    failure_alert._alerted.clear()
    failure_alert._successes.clear()


@pytest.fixture(autouse=True)
def _disarm_morning_catchup():
    from loops import content as loop_content

    loop_content._morning_catchup_armed = False
    yield
    loop_content._morning_catchup_armed = False


@pytest.fixture(scope="session")
def _template_db_path(tmp_path_factory):
    from utils import database

    template_path = tmp_path_factory.mktemp("db_template") / "template.db"
    database.close_db()
    original_path = database.DB_PATH
    database.DB_PATH = template_path
    try:
        database.init_db()
    finally:
        database.close_db()
        database.DB_PATH = original_path
    return template_path


@pytest.fixture(autouse=True)
def _use_temp_db(tmp_path, monkeypatch, _template_db_path):
    import shutil

    from utils.database import close_db

    close_db()
    db_path = tmp_path / "test.db"
    shutil.copyfile(_template_db_path, db_path)
    monkeypatch.setattr("utils.database.DB_PATH", db_path)
    yield
    close_db()
