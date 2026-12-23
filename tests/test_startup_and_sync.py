"""Slash-command sync: a place it has silently broken before.

Removing the startup sync once left /bbbit and /bbmstr unregistered in Discord
with green tests. That is an ordering fact no unit test covered, so it is
pinned here.
"""

import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tests.fakes import FakeCommand as _Command  # noqa: E402
from tests.fakes import FakeInteraction  # noqa: E402


# ---------------------------------------------------------------------------
# /bbsync
# ---------------------------------------------------------------------------

_DEFAULT_GUILD = object()


def _Interaction(*, guild=_DEFAULT_GUILD, admin=True):
    return FakeInteraction(guild=guild, admin=admin)


class _Tree:
    def __init__(self, synced=None, raises=None):
        self.sync_calls = []
        self.copy_calls = []
        self._synced = synced if synced is not None else [_Command("bbmk")]
        self._raises = raises

    def command(self, **_kwargs):
        def decorator(func):
            return func

        return decorator

    def copy_global_to(self, guild=None):
        self.copy_calls.append(guild)

    async def sync(self, guild=None):
        self.sync_calls.append(guild)
        if self._raises is not None:
            raise self._raises
        return self._synced


class _Bot:
    def __init__(self, tree):
        self.tree = tree


def _bbsync_handler(bot):
    """Register the admin commands against *bot* and hand back the bbsync body."""
    import commands_admin

    captured = {}
    real_command = bot.tree.command

    def _command(**kwargs):
        def decorator(func):
            captured[kwargs.get("name")] = func
            return func

        return decorator

    bot.tree.command = _command
    try:
        commands_admin.setup_admin(bot)
    finally:
        bot.tree.command = real_command
    return captured["bbsync"]


class TestBbsync:
    """Regression: the startup sync was once removed on the assumption /bbsync
    covered it, and /bbsync itself was never registered - so nothing synced."""

    @pytest.fixture(autouse=True)
    def _no_guild(self, monkeypatch):
        import commands_admin

        monkeypatch.setattr(commands_admin, "GUILD", None)
        yield

    def test_it_calls_tree_sync(self):
        tree = _Tree()
        handler = _bbsync_handler(_Bot(tree))
        asyncio.run(handler(_Interaction()))
        assert tree.sync_calls == [None]

    def test_a_non_admin_never_reaches_the_sync(self):
        tree = _Tree()
        handler = _bbsync_handler(_Bot(tree))
        asyncio.run(handler(_Interaction(admin=False)))
        assert tree.sync_calls == []

    def test_a_dm_never_reaches_the_sync(self):
        tree = _Tree()
        handler = _bbsync_handler(_Bot(tree))
        asyncio.run(handler(_Interaction(guild=None)))
        assert tree.sync_calls == []


# ---------------------------------------------------------------------------
# _startup ordering
# ---------------------------------------------------------------------------


class _Recorder:
    """Stands in for every name _startup touches, remembering the calls that matter."""

    def __init__(self, log, name="root"):
        self._log = log
        self._name = name

    def __getattr__(self, attr):
        if attr.startswith("__"):
            raise AttributeError(attr)
        return _Recorder(self._log, f"{self._name}.{attr}")

    def __call__(self, *args, **kwargs):
        self._log.append(self._name)
        return _Recorder(self._log, f"{self._name}()")

    def __await__(self):
        async def _noop():
            return _Recorder(self._log, self._name)

        return _noop().__await__()

    def __iter__(self):
        return iter(())

    def __bool__(self):
        return False


def _run_startup(monkeypatch):
    """Import bot.py for real and run its actual _startup() coroutine, returning
    the call order recorded against a stand-in `bot`.

    bot.py no longer runs the bot at import (main() is guarded); command
    registration (bot_commands.setup) also lives in main() now, not at module
    scope, so a real `import bot` under the test discord/tasks stubs (see
    conftest.py) registers nothing and touches no network or disk state by
    itself. That makes it safe to import directly and call the real _startup()
    coroutine, exercising the shipped code path end to end instead of a
    description of it — replacing the previous AST-extraction harness this
    module used before bot.py was safely importable under test.

    _startup runs real `from utils... import` statements, which nothing here
    intercepts, so the steps that reach outside the process are stubbed on
    their own modules: the startup self-checks read a log file and talk to
    Telegram, alembic's own config falls back to the real data/bbs.db path
    (it does not read utils.database.DB_PATH) so its upgrade call is stubbed
    out rather than left to trip the live-DB guard, and every other DB call
    must land on the temp database via the _use_temp_db fixture.

    `bot` itself is replaced with a _Recorder so the loop-setup step's real
    LoopContext(bot=..., send_dms=..., ...) still gets built (send_dms wraps
    the real bot), while what the loop modules' setup(ctx) calls capture off
    of `bot` (tree.sync, add_view, change_presence, ...) is recorded instead
    of hitting a real Discord connection.
    """
    import utils.loop_registry as loop_registry
    import utils.ops_health as ops_health
    import utils.tg_notify as tg_notify
    from alembic import command as alembic_command

    async def _noop_check(*_args, **_kwargs):
        return []

    async def _refuse_send(_text):
        raise AssertionError("a test tried to send a real Telegram message")

    monkeypatch.setattr(ops_health, "check_restart_storm", _noop_check)
    monkeypatch.setattr(ops_health, "check_missed_windows", _noop_check)
    monkeypatch.setattr(tg_notify, "_send", _refuse_send)
    monkeypatch.setattr(alembic_command, "upgrade", lambda *_a, **_kw: None)
    # utils.loop_registry._registered is a module-level list that otherwise
    # persists for the whole test session: without resetting it, every test
    # that drives _startup() would append another ~20 duplicate entries on
    # top of the last run's.
    monkeypatch.setattr(loop_registry, "_registered", [])

    import bot as botmod

    log: list[str] = []
    recorder = _Recorder(log, "bot")
    monkeypatch.setattr(botmod, "bot", recorder)

    asyncio.run(botmod._startup())
    return log


@pytest.fixture
def calls(monkeypatch, _use_temp_db):
    """Function-scoped and explicitly after _use_temp_db.

    As a module-scoped fixture this ran before the autouse temp-database
    redirect, so _startup's real DB calls went to data/bbs.db.
    """
    return _run_startup(monkeypatch)


class TestStartupOrdering:
    def test_the_sync_still_runs(self, calls):
        """The startup sync was removed once and left commands unregistered."""
        assert "bot.tree.sync" in calls

    def test_startup_never_touches_the_live_database(self, calls):
        """The regression this fixture ordering exists to prevent. _startup wraps
        every step in a broad except, so a refused connection would otherwise be
        swallowed and the test would still pass."""
        from tests.conftest import live_db_opens

        assert live_db_opens == []


# ---------------------------------------------------------------------------
# import bot — must be side-effect-free on its own
# ---------------------------------------------------------------------------


class TestDailyCatchup:
    """_step_daily_catchup spawns a background task that re-runs missed daily loops."""

    class _FakeCoro:
        def __init__(self, name, calls):
            self.__name__ = name
            self._calls = calls

        async def __call__(self):
            self._calls.append(self.__name__)

    class _FakeLoopObj:
        def __init__(self, name, calls):
            self.coro = TestDailyCatchup._FakeCoro(name, calls)

    class _FakeDefinition:
        def __init__(self, id):
            self.id = id

    class _FakeEntry:
        def __init__(self, name, calls):
            self.loop_obj = TestDailyCatchup._FakeLoopObj(name, calls)
            self.definition = TestDailyCatchup._FakeDefinition(name)

    def test_a_missed_loop_coro_is_awaited(self, monkeypatch):
        import bot as botmod
        import utils.database as database

        calls: list[str] = []
        fake_entries = [
            self._FakeEntry("ark_loop", calls),
            self._FakeEntry("morning_loop", calls),
        ]
        monkeypatch.setattr(botmod, "_daily_catchup_task", None)
        monkeypatch.setattr(botmod, "get_all_loops", lambda: fake_entries)
        monkeypatch.setattr(database, "load_loop_last_runs", dict)
        monkeypatch.setattr(botmod, "missed_daily_loops", lambda now, last_runs: ["ark_loop"])

        async def _invoke():
            await botmod._step_daily_catchup()
            task = botmod._daily_catchup_task
            assert task is not None
            await task
            await asyncio.sleep(0)  # let the done-callback clear _daily_catchup_task

        asyncio.run(_invoke())
        assert calls == ["ark_loop"]
        assert botmod._daily_catchup_task is None

        # bot.run() raises via the discord.ext.commands.Bot stub the moment it
        # is called (see tests/conftest.py's _StubBot.run) — reaching this
        # point without that exception is itself proof main() never ran.
