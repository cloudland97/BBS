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
    monkeypatch.setattr(delivery, "_dm_cache", None)
    monkeypatch.setattr(delivery, "_forbidden_cache", None)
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

    monkeypatch.setattr(delivery, "_resolve_dm_channel", _resolve)
    return channel


def _send(msg, uids=(7,)):
    return asyncio.run(delivery.send_dms(object(), list(uids), msg, "t"))


def _deliver(key, msg, uids=(7,)):
    async def _send_dms(uids, text, label, source=None):
        return await delivery.send_dms(object(), uids, text, label, source)

    ctx = types.SimpleNamespace(send_dms=_send_dms)
    return asyncio.run(
        deliver_or_release(
            ctx, category="t_nonce", key=key, uids=list(uids), builder=lambda: msg, label="t"
        )
    )


def test_an_alert_nobody_subscribed_to_is_not_sent_to_a_later_subscriber(discord_dm):
    assert _deliver("old news", "hi", uids=()).status == "skipped"
    assert _deliver("old news", "hi").status == "duplicate"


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


def test_five_refusals_stop_the_dms_for_a_week_and_one_delivery_clears_them(
    discord_dm, monkeypatch
):
    discord_dm.outcomes = [_Forbidden(403)] * delivery._DM_FORBIDDEN_LIMIT
    for _ in range(delivery._DM_FORBIDDEN_LIMIT + 1):
        assert _send("hi") == 0
    monkeypatch.setattr(delivery, "_forbidden_cache", None)
    assert _send("after a restart") == 0
    assert len(discord_dm.nonces) == delivery._DM_FORBIDDEN_LIMIT

    monkeypatch.setattr(delivery, "_DM_RETRY_AFTER_SEC", 0)
    assert _send("a week later") == 1
    monkeypatch.setattr(delivery, "_forbidden_cache", None)
    assert delivery._ensure_forbidden_cache() == {}


def test_a_discord_outage_never_counts_as_a_refusal(discord_dm):
    failed_sends = delivery._DM_FORBIDDEN_LIMIT
    discord_dm.outcomes = [_HTTPException(503)] * failed_sends * delivery._DM_MAX_ATTEMPTS
    assert [_send("hi") for _ in range(failed_sends + 1)] == [0] * failed_sends + [1]


def test_different_alerts_never_share_a_nonce(discord_dm):
    _deliver("a", "hi")
    _deliver("b", "hi")
    _deliver("c", "hi there")
    _send("hi", uids=(7, 8))
    # The same text sent twice on purpose, as for two goals cancelled in one tick.
    _send("hi")
    assert len(discord_dm.nonces) == len(set(discord_dm.nonces)) == 6
