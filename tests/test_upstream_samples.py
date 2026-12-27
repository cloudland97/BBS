import asyncio
from types import SimpleNamespace

from yarl import URL

import config
from utils import upstream_samples as us


def test_a_saved_sample_holds_no_credential(monkeypatch):
    ics = "https://cal.test/ical/me%40gmail.com/private-abc123/basic.ics"
    monkeypatch.setattr(config, "BOK_API_KEY", "SUPERSECRETKEY123", raising=False)
    monkeypatch.setattr(config, "SPURS_ICS_URL", ics)

    async def _request(url: str, body: bytes) -> None:
        ctx = SimpleNamespace()
        await us._on_start(None, ctx, SimpleNamespace(url=URL(url), method="GET"))
        await us._on_chunk(None, ctx, SimpleNamespace(chunk=body))

    async def _run():
        await _request("https://api.telegram.org/botTOKEN/sendMessage", b'{"chat": 1}')
        await _request("https://kis.test/oauth2/tokenP", b'{"access_token": "LEAKME"}')
        await _request("https://bok.test/rate?key=SUPERSECRETKEY123", b"echo SUPERSECRETKEY123")
        await _request(ics, b"BEGIN:VCALENDAR")

    asyncio.run(_run())
    us._write("Some source", "bad SUPERSECRETKEY123", us._snapshot())
    saved = next(us._DIR.glob("*.json")).read_text(encoding="utf-8")
    for secret in ("telegram", "LEAKME", "SUPERSECRETKEY123", "private-abc123"):
        assert secret not in saved, secret
    assert "kis.test/oauth2/tokenP" in saved and "bok.test/rate" in saved and "VCALENDAR" in saved
