import asyncio

import pytest

import utils.tg_notify as tg
from tests.fakes import HttpResponse, HttpSession


def _posts(session):
    return [kwargs["json"] for _url, kwargs in session.calls]


@pytest.fixture
def wired(monkeypatch):
    monkeypatch.setattr(tg, "_TG_TOKEN", "t0ken")
    monkeypatch.setattr(tg, "_TG_CHAT_ID", 1)

    def _install(statuses):
        session = HttpSession(
            lambda _url, **_kw: HttpResponse(status=statuses.pop(0) if statuses else 200),
            method="post",
        )
        import utils.http_session as hs

        monkeypatch.setattr(hs, "get_session", lambda: session)
        return session

    return _install


class TestSendMarkupFallback:
    def test_a_rejected_markup_is_resent_as_plain_text(self, wired):
        session = wired([400, 200])
        asyncio.run(tg._send("<b>ERROR</b>\n<pre>boom</pre>"))
        marked_up, plain = _posts(session)
        assert marked_up["parse_mode"] == "HTML"
        assert "parse_mode" not in plain
        assert plain["text"] == "ERROR\nboom"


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
    [post] = _posts(session)
    text = post["text"]
    assert 0 < text.index("first") < text.index("second")
    assert tg._outbox == []
