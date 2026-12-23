"""Shared test fixtures — stubs out discord and other heavy deps before collection."""

import sys
import os
import pathlib
import types
import datetime as _datetime

# Ensure project root is on path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# ── Discord stub (must happen before any utils import) ──────────────
discord_stub = types.ModuleType("discord")
discord_stub.Object = object
discord_stub.Embed = type(
    "Embed",
    (),
    {
        "__init__": lambda self, *a, **kw: None,
        "add_field": lambda self, *a, **kw: self,
        "set_footer": lambda self, *a, **kw: self,
    },
)
discord_stub.Client = type("Client", (), {"__init__": lambda self, *a, **kw: None})
discord_stub.User = type("User", (), {})
discord_stub.Member = type("Member", (), {})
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
        # Item bookkeeping only: enough for a test to read back what a view built.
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
discord_stub.DMChannel = type("DMChannel", (), {"__init__": lambda self, *a, **kw: None})
discord_stub.Interaction = object
discord_stub.RawReactionActionEvent = object
discord_stub.AllowedMentions = type("AllowedMentions", (), {"none": staticmethod(lambda: object())})
discord_stub.Activity = type("Activity", (), {"__init__": lambda self, *a, **kw: None})
discord_stub.ActivityType = type("ActivityType", (), {"watching": 0})

discord_stub.app_commands = types.ModuleType("discord.app_commands")
discord_stub.app_commands.default_permissions = lambda **kw: lambda f: f
discord_stub.app_commands.guild_only = lambda: lambda f: f

_ext = types.ModuleType("discord.ext")
_commands = types.ModuleType("discord.ext.commands")


class _SyncedCommand:
    """Minimal discord.app_commands.AppCommand stand-in.

    Real discord.py's tree.sync() returns AppCommand objects, not the plain
    registered callables — the only attribute bot.py's post-sync logging reads
    off of them is .name (`[c.name for c in synced]`), so that is all this
    carries.
    """

    def __init__(self, name):
        self.name = name


class _StubCommandTree:
    """Minimal discord.app_commands.CommandTree stand-in for discord.ext.commands.Bot.tree."""

    def __init__(self):
        self._commands = {}

    def command(self, **kwargs):
        def decorator(func):
            self._commands[kwargs.get("name", func.__name__)] = func
            return func

        return decorator

    def get_commands(self):
        return list(self._commands.values())

    def copy_global_to(self, guild=None):
        return None

    async def sync(self, guild=None):
        return [_SyncedCommand(name) for name in self._commands]

    def error(self, func):
        return func


class _StubBot:
    """Minimal discord.ext.commands.Bot stand-in.

    Exists so `import bot` succeeds under the test stubs: bot.py subclasses
    this, instantiates it at module scope, and registers @bot.event handlers
    plus reads bot.tree at import time. `run` raises if ever actually called —
    a test that reaches it made a mistake, not a real launch.
    """

    def __init__(self, *args, **kwargs):
        self.tree = _StubCommandTree()
        self.user = None

    def event(self, func):
        return func

    def add_view(self, view, *args, **kwargs):
        return None

    def add_dynamic_items(self, *items):
        return None

    async def wait_until_ready(self):
        return None

    async def change_presence(self, **kwargs):
        return None

    async def application_info(self):
        return None

    def get_channel(self, channel_id):
        return None

    async def close(self):
        return None

    def run(self, *args, **kwargs):
        raise AssertionError("bot.run() must never be called from a test")


_commands.Bot = _StubBot
_tasks = types.ModuleType("discord.ext.tasks")


class _StubTaskLoop:
    """Minimal discord.ext.tasks.Loop stand-in.

    Calling the decorated name still calls straight through to the wrapped
    coroutine function, so every existing `asyncio.run(some_loop())`-style
    test keeps working unchanged. before_loop/is_running/start/coro exist
    because bot.py's dynamic loop-registration startup step (utils.loop_registry)
    drives every registered loop through those and would otherwise crash the
    moment _startup() is actually run end to end (rather than AST-extracted).

    .time mirrors the real Loop's normalization of the `time=` kwarg (a single
    datetime.time becomes a one-item list) so tests can assert against it.
    """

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

    def stop(self):
        self._running = False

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

# ── dotenv stub ─────────────────────────────────────────────────────
dotenv_stub = types.ModuleType("dotenv")
dotenv_stub.load_dotenv = lambda *a, **kw: None
sys.modules["dotenv"] = dotenv_stub

# ── aiohttp stub ────────────────────────────────────────────────────
aiohttp_stub = types.ModuleType("aiohttp")
aiohttp_stub.ClientSession = type("ClientSession", (), {"__init__": lambda self, *a, **kw: None})
aiohttp_stub.ClientTimeout = type("ClientTimeout", (), {"__init__": lambda self, *a, **kw: None})
sys.modules.setdefault("aiohttp", aiohttp_stub)

# ── Minimum env vars for config.py ──────────────────────────────────
os.environ.setdefault("DISCORD_TOKEN", "test")
os.environ.setdefault("SPURS_ICS_URL", "http://test")
os.environ.setdefault("F1_ICS_URL", "http://test")
os.environ.setdefault("FOOTBALL_DATA_TOKEN", "test")

# ── SQLite temp DB fixture ────────────────────────────────────────────
import pytest

# Live-database open attempts seen during the current test. Exposed so a test
# driving code with a broad except can assert nothing reached the real file.
live_db_opens: list[str] = []


@pytest.fixture(autouse=True)
def _refuse_the_live_database(monkeypatch):
    """Fail loudly if a test opens data/bbs.db.

    _use_temp_db redirects DB_PATH, but only for the test that requests it: a
    higher-scoped fixture runs first and sees the real path. A startup-ordering
    test did exactly that and read the live database three times while still
    reporting green.

    Attempts are recorded as well as refused, because code under test often
    wraps its startup steps in a broad except that would swallow the refusal.
    """
    import sqlite3

    real_connect = sqlite3.connect
    live = str(pathlib.Path(__file__).resolve().parent.parent / "data" / "bbs.db")
    live_db_opens.clear()

    def _guarded(target, *args, **kwargs):
        if str(target) == live:
            live_db_opens.append(str(target))
            raise AssertionError(f"test opened the live database: {target}")
        return real_connect(target, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", _guarded)
    yield
    live_db_opens.clear()


def _clear_result_caches():
    from utils import ark_fetch, market_fetch, morning_fetch

    market_fetch._market_cache.clear()
    morning_fetch._kma_cache.clear()
    morning_fetch._kr_air_cache.clear()
    from loops import content as loops_content

    loops_content._morning_retry.clear()
    morning_fetch._special_date_cache.clear()
    morning_fetch._special_date_unclean.clear()
    morning_fetch._intl_wx_cache.clear()
    morning_fetch._intl_aq_cache.clear()
    ark_fetch._recent_tickers_cache.clear()
    ark_fetch._raw_cache.clear()
    ark_fetch._extended_cache.clear()
    ark_fetch._extended_last = None
    from utils import market_views, treasury_edgar_fetch

    treasury_edgar_fetch._filings_cache.clear()
    market_views._history_cache.clear()
    from utils import pubg_fetch, pubg_format
    from utils.rate_limit import WindowRateLimiter

    pubg_format._result_cache.clear()
    from utils import football_data, ics

    ics._standings_cache.clear()
    ics._standings_last_good.clear()
    football_data._assists_cache.clear()
    pubg_fetch._blocked_until = 0.0
    pubg_fetch._first_429_at = None
    pubg_fetch._pubg_rate = WindowRateLimiter(rate=9, per=60.0)


@pytest.fixture(autouse=True)
def _isolate_failure_alert_state(tmp_path, monkeypatch):
    """Keep the upstream-failure counters out of the repo's data/ directory.

    Any test that drives a loop reaches record_failure, which persists to
    data/failure_alert_state.json - a real file the bot reads on startup.
    """
    from utils import failure_alert

    monkeypatch.setattr(failure_alert, "_STATE_PATH", str(tmp_path / "failure_alert_state.json"))
    monkeypatch.setattr(failure_alert, "_loaded", False)

    # tg.env exists on the operator's PC, so a crossed threshold would page for real.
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
    """Keep morning_loop's one-shot catch-up permit from leaking between tests.

    Running _startup() arms it via loops.content.setup(), so without this a
    later test with a frozen clock past the window inherits an armed permit.
    """
    from loops import content as loop_content

    loop_content._morning_catchup_armed = False
    yield
    loop_content._morning_catchup_armed = False


@pytest.fixture(scope="session")
def _template_db_path(tmp_path_factory):
    """Build the schema once per session; tests copy this file instead of re-running init_db().

    init_db()'s executescript() was 41ms and ran once per test (1,261 times).
    Building it once and copying the resulting file (~1.7ms) is the same
    schema with a fraction of the runtime.
    """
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
    """Redirect all DB operations to a per-test copy of the session template DB."""
    import shutil

    from utils.database import close_db

    close_db()  # Clear any cached connection from previous test
    db_path = tmp_path / "test.db"
    shutil.copyfile(_template_db_path, db_path)
    monkeypatch.setattr("utils.database.DB_PATH", db_path)
    yield
    close_db()  # Clean up after test
