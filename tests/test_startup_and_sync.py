import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from config import KST
from tests.fakes import FakeInteraction
from utils.loop_registry import LOOP_REGISTRY, check_loop_health, missed_daily_loops


class _Tree:
    def __init__(self):
        self.commands = {}
        self.sync_calls = []

    def command(self, **kwargs):
        return lambda func: self.commands.setdefault(kwargs["name"], func)

    async def sync(self, guild=None):
        self.sync_calls.append(guild)
        return []


def _bbsync(*, guild, admin):
    import commands_admin

    tree = _Tree()
    commands_admin.setup_admin(SimpleNamespace(tree=tree))
    asyncio.run(tree.commands["bbsync"](FakeInteraction(guild=guild, admin=admin)))
    return tree.sync_calls


def test_bbsync_syncs_only_for_a_server_admin():
    assert _bbsync(guild=object(), admin=True) == [None]
    assert _bbsync(guild=object(), admin=False) == []
    assert _bbsync(guild=None, admin=True) == []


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


def test_startup_syncs_the_commands(monkeypatch):
    from alembic import command as alembic_command

    import bot as botmod
    from utils import http_session, loop_registry, ops_health, tg_notify

    async def _noop(*_args, **_kwargs):
        return []

    async def _refuse_send(_text):
        raise AssertionError("a test tried to send a real Telegram message")

    log: list[str] = []
    monkeypatch.setattr(ops_health, "check_restart_storm", _noop)
    monkeypatch.setattr(ops_health, "check_missed_windows", _noop)
    monkeypatch.setattr(tg_notify, "_send", _refuse_send)
    monkeypatch.setattr(http_session, "get_session", lambda: None)
    monkeypatch.setattr(alembic_command, "upgrade", lambda *_a, **_kw: None)
    monkeypatch.setattr(loop_registry, "_registered", [])
    monkeypatch.setattr(botmod, "update_presence", _noop)
    monkeypatch.setattr(botmod, "bot", _Recorder(log, "bot"))

    asyncio.run(botmod._startup())
    assert "bot.tree.sync" in log


def test_a_missed_loop_coro_is_awaited(monkeypatch):
    import bot as botmod
    from utils import database

    calls: list[str] = []

    def _entry(name):
        async def _coro():
            calls.append(name)

        return SimpleNamespace(
            loop_obj=SimpleNamespace(coro=_coro), definition=SimpleNamespace(id=name)
        )

    entries = [_entry("ark_loop"), _entry("morning_loop")]
    monkeypatch.setattr(botmod, "_daily_catchup_task", None)
    monkeypatch.setattr(botmod, "get_all_loops", lambda: entries)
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


def test_a_stale_last_run_is_reported_missed():
    last_runs = {"ark_loop": datetime(2026, 9, 8, 11, 0, tzinfo=timezone.utc)}
    now = datetime(2026, 9, 9, 20, 22, tzinfo=KST)
    assert missed_daily_loops(now, last_runs) == ["ark_loop"]


def test_time_spent_down_is_not_a_stalled_loop():
    now = datetime.now(timezone.utc)
    ids = {defn.id for defn in LOOP_REGISTRY}
    last_runs = {"notify_loop": now - timedelta(minutes=33)}

    def stale(**kw):
        return [i["id"] for i in check_loop_health(ids, last_runs, **kw)]

    assert stale() == ["notify_loop"]
    assert stale(started_at=now - timedelta(seconds=6)) == []
    assert stale(started_at=now - timedelta(minutes=20)) == ["notify_loop"]
