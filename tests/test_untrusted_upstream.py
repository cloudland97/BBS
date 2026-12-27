"""Text and links that an upstream (or whoever can post to it) controls, on their way to every
subscriber, and one user's lookups holding back everyone's PUBG alert."""

import asyncio
from types import SimpleNamespace

from loops import pubg as pubg_loop
from utils import booth_fetch, disaster_fetch, tarkov_fetch
from utils.booth_format import format_booth_alert
from utils.rate_limit import WindowRateLimiter


def _booth(url: str, title: str = "t") -> dict | None:
    return booth_fetch._normalize_event({"eventId": "e1", "productUrl": url, "title": title})


def test_a_booth_alert_links_only_to_booth_items():
    item = "https://booth.pm/ko/items/9408592"
    assert _booth(item)["url"] == item
    assert _booth(item + "?utm=x https://evil.example/x")["url"] == item
    assert _booth("https://shop.booth.pm/items/1") is not None
    for url in (
        "https://evil.example/login",
        "https://booth.pm.evil.example/items/1",
        "http://booth.pm/ko/items/1",
        "https://booth.pm/ko/users/1",
        "https://booth.pm/items/1 https://evil.example/x",
        "https://booth.pm/items/1\nhttps://evil.example/x",
        "https://booth.pm/items/1 [free](https://evil.example/x)",
        "https://evil.example\n.booth.pm/items/1",
        "https://evil.example\\x.booth.pm/items/1",
        "https://evil.example\\@booth.pm/items/1",
        "javascript:alert(1)",
    ):
        assert _booth(url) is None, url

    hostile = "[Free](https://evil.example/x)&#10;# BIG https://evil.example/y discord.gg/evil"
    title = _booth(item, hostile)["title"]
    assert "](" not in title and "evil" not in title and "\n" not in title
    assert _booth("https://booth.pm/items/" + "9" * 5000) is None
    assert _booth(item, "[부스] 12.27 오늘의 무료")["title"] == "[부스] 12.27 오늘의 무료"

    events = [_booth(f"https://booth.pm/ko/items/{n}") for n in range(1, 3001)]
    assert len(format_booth_alert(events).links) == 100


def test_an_official_link_stays_on_the_official_site():
    site = "https://www.escapefromtarkov.com"

    def tarkov(link: str) -> str:
        raw = {"id": 1, "name": "n", "date": "2026-12-28T00:00:00Z", "link": link}
        return tarkov_fetch._site_item(raw)["url"]

    assert tarkov("/news/id/1?lang=en") == site + "/news/id/1?lang=en"
    for link in (
        ".evil.example/a",
        "//evil.example/a",
        "@evil.example/a",
        "/x) [claim](https://evil.example/b",
    ):
        assert tarkov(link) == site, link

    own = disaster_fetch._own_link
    report = "https://www.gdacs.org/report.aspx?eventid=1&episodeid=2"
    assert own(report, "gdacs.org", "F") == report
    for url in (
        "https://evil.example/gdacs.org",
        "https://gdacs.org.evil.example/",
        "https://www.gdacs.org/a) [claim](https://evil.example/b",
        "https://evil.example\\x.gdacs.org/",
    ):
        assert own(url, "gdacs.org", "F") == "F", url


def test_the_limiter_counts_the_callers_already_in_line():
    async def _run() -> float:
        limiter = WindowRateLimiter(rate=2, per=60.0)
        await limiter.acquire()
        await limiter.acquire()
        waiting = [asyncio.create_task(limiter.acquire()) for _ in range(3)]
        await asyncio.sleep(0)
        try:
            return limiter.delay(1)
        finally:
            for task in waiting:
                task.cancel()
            await asyncio.gather(*waiting, return_exceptions=True)

    # Two started, three in line: the next caller is fourth, two full minutes out. Counting
    # started calls alone said "under a minute" however long the line was.
    assert asyncio.run(_run()) > 100


def test_a_nickname_submission_is_refused_instead_of_joining_a_long_line(monkeypatch):
    import commands_pubg

    answered: list[str] = []

    async def _no_fetch(*_a, **_kw):
        raise AssertionError("a refused submission must not reach the API")

    async def _error(_interaction, error_type):
        answered.append(error_type)

    async def _defer(**_kw):
        return None

    monkeypatch.setattr(commands_pubg, "pubg_wait_seconds", lambda _n=0: 21)
    monkeypatch.setattr(commands_pubg, "fetch_pubg_player", _no_fetch)
    monkeypatch.setattr(commands_pubg, "handle_pubg_error", _error)
    modal = SimpleNamespace(nickname=SimpleNamespace(value="Player_1"), _manage_view=None)
    interaction = SimpleNamespace(
        user=SimpleNamespace(id=1), response=SimpleNamespace(defer=_defer)
    )
    asyncio.run(commands_pubg._PubgSubModal.on_submit(modal, interaction))
    assert answered == ["rate_limited"]


def test_the_pubg_daily_dm_stops_waiting_for_a_busy_limiter(monkeypatch):
    slept: list[float] = []

    async def _sleep(seconds):
        slept.append(seconds)
        assert len(slept) < 100, "the gate never gives up"

    monkeypatch.setattr(pubg_loop, "pubg_wait_seconds", lambda _n=0: 20)
    monkeypatch.setattr(pubg_loop.asyncio, "sleep", _sleep)
    asyncio.run(pubg_loop._wait_for_room())
    assert sum(slept) == pubg_loop._GATE_MAX_WAIT_S
