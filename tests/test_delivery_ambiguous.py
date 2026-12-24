import asyncio
import types

import pytest

import utils.delivery as delivery
from loops.context import deliver_or_release
from utils.db_storage import mark_notification_sent


class _HTTPException(Exception):
    def __init__(self, status):
        super().__init__(status)
        self.status = status


class _NotFound(_HTTPException):
    pass


class _Forbidden(_HTTPException):
    pass


class _ClientError(Exception):
    pass


@pytest.fixture
def discord_dm(tmp_path, monkeypatch):
    # conftest collapses every library error into Exception; the policy needs the real shape.
    monkeypatch.setattr(delivery.discord, "HTTPException", _HTTPException)
    monkeypatch.setattr(delivery.discord, "NotFound", _NotFound)
    monkeypatch.setattr(delivery.discord, "Forbidden", _Forbidden)
    monkeypatch.setattr(delivery, "aiohttp", types.SimpleNamespace(ClientError=_ClientError))
    monkeypatch.setattr(delivery, "_FANOUT_DIR", tmp_path)
    monkeypatch.setattr(delivery, "_ensure_dm_cache", lambda: {})
    monkeypatch.setattr(delivery, "_ensure_forbidden_cache", lambda: {})
    real_sleep = asyncio.sleep
    monkeypatch.setattr(delivery.asyncio, "sleep", lambda _s: real_sleep(0))

    class _Channel:
        def __init__(self):
            self.outcomes = []
            self.nonces = []

        async def send(self, *_a, nonce, **_kw):
            self.nonces.append(nonce)
            outcome = self.outcomes.pop(0) if self.outcomes else None
            if outcome is not None:
                raise outcome
            return types.SimpleNamespace(id=len(self.nonces))

    channel = _Channel()

    async def _resolve(*_a):
        return channel

    async def _noop(*_a):
        return None

    monkeypatch.setattr(delivery, "_resolve_dm_channel", _resolve)
    monkeypatch.setattr(delivery, "_note_dm_success", _noop)
    return channel


def _send(msg, uids=(7,)):
    return asyncio.run(delivery.send_dms(object(), list(uids), msg, "t"))


def _deliver(key, msg):
    async def _send_dms(uids, text, label, source=None):
        return await delivery.send_dms(object(), uids, text, label, source)

    ctx = types.SimpleNamespace(send_dms=_send_dms)
    return asyncio.run(
        deliver_or_release(
            ctx, category="t_nonce", key=key, uids=[7], builder=lambda: msg, label="t"
        )
    )


def test_a_later_part_failing_still_counts_as_delivered(discord_dm):
    discord_dm.outcomes = [None] + [_HTTPException(503)] * delivery._DM_MAX_ATTEMPTS
    result = _deliver("partial", "a" * 1500 + "\n" + "b" * 1500)
    assert (result.status, result.delivered) == ("sent", 1)
    first, *rest = discord_dm.nonces
    assert first not in rest and len(set(rest)) == 1
    assert mark_notification_sent("t_nonce", "partial") is False


@pytest.mark.parametrize(
    "error", [TimeoutError(), _ClientError("disconnected"), _HTTPException(503)], ids=repr
)
def test_a_retry_repeats_the_nonce_so_discord_can_drop_the_duplicate(discord_dm, error):
    discord_dm.outcomes = [error]
    assert _send("hi") == 1
    first, second = discord_dm.nonces
    assert first == second
    assert 0 < len(first) <= 25


def test_a_later_part_gets_its_own_tries(discord_dm):
    outage = _HTTPException(503)
    discord_dm.outcomes = [outage, outage, None, outage, outage, None]
    assert _send("a" * 1500 + "\n" + "b" * 1500) == 1
    assert discord_dm.outcomes == []
    assert len(set(discord_dm.nonces[:3])) == len(set(discord_dm.nonces[3:])) == 1


def test_a_slow_failure_gets_no_second_round(discord_dm, monkeypatch):
    monkeypatch.setattr(delivery, "_NONCE_SAFE_S", 0)
    discord_dm.outcomes = [TimeoutError()]
    assert _send("hi") == 0
    assert len(discord_dm.nonces) == 1


def test_an_outage_releases_the_key_and_the_next_tick_reuses_the_nonce(discord_dm):
    discord_dm.outcomes = [OSError("network unreachable")] * delivery._DM_MAX_ATTEMPTS
    assert _deliver("outage", "hi").status == "released"
    assert _deliver("outage", "hi").status == "sent"
    assert len(set(discord_dm.nonces)) == 1


def test_different_alerts_never_share_a_nonce(discord_dm):
    _deliver("a", "hi")
    _deliver("b", "hi")
    _deliver("c", "hi there")
    _send("hi", uids=(7, 8))
    # The same text sent twice on purpose, as for two goals cancelled in one tick.
    _send("hi")
    assert len(discord_dm.nonces) == len(set(discord_dm.nonces)) == 6


def test_the_content_alone_changes_the_nonce():
    token = delivery.resend_id.set("market:x")
    try:
        digests = {delivery._alert_digest("t", text) for text in (b"1", b"2", b"1")}
    finally:
        delivery.resend_id.reset(token)
    assert len(digests) == 2
