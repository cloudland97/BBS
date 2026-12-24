import asyncio
import logging
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

import utils.tg_notify as tg


class _Resp:
    def __init__(self, status):
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _Session:
    def __init__(self, statuses):
        self._statuses = list(statuses)
        self.posts = []

    def post(self, url, json=None, **_kw):
        self.posts.append(json)
        return _Resp(self._statuses.pop(0) if self._statuses else 200)


@pytest.fixture
def wired(monkeypatch):
    monkeypatch.setattr(tg, "_TG_TOKEN", "t0ken")
    monkeypatch.setattr(tg, "_TG_CHAT_ID", 1)

    def _install(statuses):
        session = _Session(statuses)
        import utils.http_session as hs

        monkeypatch.setattr(hs, "get_session", lambda: session)
        return session

    return _install


class TestSendMarkupFallback:
    def test_a_rejected_markup_is_resent_as_plain_text(self, wired):
        session = wired([400, 200])
        asyncio.run(tg._send("<b>ERROR</b>\n<pre>boom</pre>"))
        assert len(session.posts) == 2
        assert session.posts[0]["parse_mode"] == "HTML"
        assert "parse_mode" not in session.posts[1]
        assert session.posts[1]["text"] == "ERROR\nboom"


def test_alerts_raised_offline_survive_a_restart_and_arrive_in_order(wired, monkeypatch):
    import utils.http_session as hs

    def _offline():
        raise OSError("network unreachable")

    wired([])
    monkeypatch.setattr(hs, "get_session", _offline)
    assert asyncio.run(tg._send("first")) is True

    monkeypatch.setattr(tg, "_outbox", [])
    monkeypatch.setattr(tg, "_outbox_loaded", False)
    session = wired([200])
    assert asyncio.run(tg._send("second")) is True
    assert len(session.posts) == 1
    text = session.posts[0]["text"]
    assert 0 < text.index("first") < text.index("second")
    assert tg._outbox == []


def test_a_different_error_from_the_same_module_is_not_swallowed(monkeypatch):
    sent = []

    async def _send(text, **_kw):
        sent.append(text)
        return True

    monkeypatch.setattr(tg, "_send", _send)
    monkeypatch.setattr(tg, "_error_last_sent", {})
    monkeypatch.setattr(tg, "_error_suppressed", tg._error_suppressed.__class__(int))
    monkeypatch.setattr(tg, "_error_forwarded", [])
    for msg in ("db locked 1", "db locked 2", "token rejected"):
        record = logging.LogRecord("mod", logging.ERROR, __file__, 1, msg, (), None)
        asyncio.run(tg.TelegramLogHandler()._handle(record))
    assert len(sent) == 2
    assert "token rejected" in sent[1]


class TestErrorForwardEscaping:
    def _record(self, msg, exc_info=None):
        return logging.LogRecord(
            name="asyncio",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg=msg,
            args=(),
            exc_info=exc_info,
        )

    def _sent(self, wired, record):
        session = wired([200])
        handler = tg.TelegramLogHandler()
        asyncio.run(handler._handle(record))
        return session.posts[0]["text"]

    def test_angle_brackets_in_the_message_are_escaped(self, wired, monkeypatch):
        monkeypatch.setattr(tg, "_error_last_sent", {})
        monkeypatch.setattr(tg, "_error_suppressed", tg._error_suppressed.__class__(int))
        text = self._sent(
            wired,
            self._record("handle: <Handle _ProactorBasePipeTransport._call_connection_lost(None)>"),
        )
        assert "&lt;Handle" in text
        assert "<Handle" not in text

    def test_the_traceback_tail_is_escaped_inside_the_pre_block(self, wired, monkeypatch):
        monkeypatch.setattr(tg, "_error_last_sent", {})
        monkeypatch.setattr(tg, "_error_suppressed", tg._error_suppressed.__class__(int))
        try:
            raise ValueError("<lambda> blew up")
        except ValueError:
            exc_info = sys.exc_info()
        text = self._sent(wired, self._record("boom", exc_info=exc_info))
        body = text.split("<pre>", 1)[1].split("</pre>", 1)[0]
        assert "<" not in body
        assert "&lt;lambda&gt;" in body
