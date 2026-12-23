import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tests.fakes import FakeCommand as _Command  # noqa: E402
from tests.fakes import FakeInteraction  # noqa: E402


_DEFAULT_GUILD = object()


def _Interaction(*, guild=_DEFAULT_GUILD, admin=True):
    return FakeInteraction(guild=guild, admin=admin)


class _Tree:
    def __init__(self):
        self.sync_calls = []

    def command(self, **_kwargs):
        def decorator(func):
            return func

        return decorator

    async def sync(self, guild=None):
        self.sync_calls.append(guild)
        return [_Command("bbmk")]


class _Bot:
    def __init__(self, tree):
        self.tree = tree


def _bbsync_handler(bot):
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


class _Recorder:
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
    monkeypatch.setattr(loop_registry, "_registered", [])

    import bot as botmod

    log: list[str] = []
    recorder = _Recorder(log, "bot")
    monkeypatch.setattr(botmod, "bot", recorder)

    asyncio.run(botmod._startup())
    return log


@pytest.fixture
def calls(monkeypatch, _use_temp_db):
    return _run_startup(monkeypatch)


class TestStartupOrdering:
    def test_the_sync_still_runs(self, calls):
        assert "bot.tree.sync" in calls


class TestDailyCatchup:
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
            await asyncio.sleep(0)

        asyncio.run(_invoke())
        assert calls == ["ark_loop"]
        assert botmod._daily_catchup_task is None
