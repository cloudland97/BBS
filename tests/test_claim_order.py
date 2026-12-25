import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from config import KST
from tests.fakes import LoopCtx


def _fails_once(value):
    calls = []

    def _lookup(*_a, **_kw):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database is locked")
        return value

    return _lookup


def _frozen(moment):
    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz) if tz else moment

    return _Frozen


async def _none(*_a, **_kw):
    return None


def _returns(value):
    async def _fetch(*_a, **_kw):
        return value

    return _fetch


def _epic(monkeypatch, start, end):
    import loops.epic as epic
    from utils.db_storage import mark_notification_sent

    game = {"id": "g1", "title": "Game", "start": start, "end": end}
    mark_notification_sent("epic", epic._SEED_KEY)
    monkeypatch.setattr(epic, "_recheck", True)
    monkeypatch.setattr(epic, "_POLL_MINUTES", 60)
    monkeypatch.setattr(epic, "fetch_epic_free_games", _returns(([game], [])))
    monkeypatch.setattr(epic, "get_epic_subscribers", _fails_once([1]))
    monkeypatch.setattr(epic, "format_epic_free", lambda *_a: "free")
    monkeypatch.setattr(epic, "format_epic_reminder", lambda *_a: "reminder")
    return epic, epic.epic_free_loop, game


def _epic_free(monkeypatch):
    now = datetime.now(timezone.utc)
    epic, loop, _game = _epic(monkeypatch, now - timedelta(hours=1), now + timedelta(days=6))
    return epic, loop


def _epic_reminder(monkeypatch):
    from utils.db_storage import mark_notification_sent

    now = datetime.now(timezone.utc)
    epic, loop, game = _epic(monkeypatch, now - timedelta(days=6), now + timedelta(hours=5))
    mark_notification_sent("epic", epic._game_key(game))
    return epic, loop


def _us_holiday(monkeypatch):
    import loops.market as market

    moment = datetime(2026, 11, 26, 9, 0, 10, tzinfo=KST)
    monkeypatch.setattr(market, "datetime", _frozen(moment))
    monkeypatch.setattr(market, "refresh_krx_holidays", _none)
    monkeypatch.setattr(market, "is_krx_trading_day", lambda _d: False)
    monkeypatch.setattr(market, "is_nasdaq_trading_day", lambda _d: False)
    monkeypatch.setattr(market, "get_us_holiday_name", lambda _d: "Thanksgiving")
    monkeypatch.setattr(market, "get_market_subscribers_for_time", _fails_once([1]))
    return market, market.market_loop


def _rate_change(monkeypatch):
    import loops.market as market
    import utils.market_rates as rates
    from utils.db_storage import mark_notification_sent

    today = datetime.now(KST).date()
    mark_notification_sent("market", "rate_bok_2.75_2.50_25.05.29")
    monkeypatch.setattr(
        rates, "_fetch_bok_rate_from_web", _returns((2.25, 2.50, today.strftime("%y.%m.%d")))
    )
    monkeypatch.setattr(rates, "_fetch_fed_rate_from_fomc", _none)
    # A negative interval makes every tick poll.
    monkeypatch.setattr(market, "_next_rate_poll", {})
    monkeypatch.setattr(market, "_RATE_POLL_FAST_SEC", -1)
    monkeypatch.setattr(market, "_RATE_POLL_SLOW_SEC", -1)
    monkeypatch.setattr(market, "get_market_subscribers_for_time", _fails_once([1]))
    return market, market.rate_alert_loop


def _match_notice(monkeypatch):
    import loops.sports as sports

    kickoff = datetime.now(KST) + timedelta(minutes=9)
    event = {"uid": "m1", "start_kst": kickoff, "summary": "Tottenham v Arsenal"}
    monkeypatch.setattr(sports, "fetch_ics_bytes_cached", _returns(b""))
    monkeypatch.setattr(sports, "parse_events", lambda _b: [event])
    monkeypatch.setattr(sports, "f1_skipped", lambda _e: True)
    monkeypatch.setattr(sports, "find_next_event", lambda events: events[0] if events else None)
    monkeypatch.setattr(sports, "_ics_snapshot", None)
    monkeypatch.setattr(sports, "get_subscribers_for_source", lambda _s: [1])
    monkeypatch.setattr(sports, "get_kor_nt_subscribers", lambda: [])
    monkeypatch.setattr(sports, "notify_card", _fails_once("notice"))
    return sports, sports.notify_loop


def _morning(monkeypatch, hour, armed):
    import loops.content as content

    moment = datetime(2026, 9, 10, hour, 30, 10, tzinfo=KST)
    monkeypatch.setattr(content, "datetime", _frozen(moment))
    monkeypatch.setattr(content, "_morning_catchup_armed", armed)
    monkeypatch.setattr(
        content,
        "get_all_morning_subscribers",
        _fails_once({"1": {"cities": ["Seoul"], "intl": []}}),
    )
    monkeypatch.setattr(content, "fetch_morning_briefing", _returns((None, [{"aq": 1}], [], None)))
    monkeypatch.setattr(content, "format_morning_message", lambda *_a, **_kw: "briefing")
    monkeypatch.setattr(content.today_schedule, "load_schedule", _returns({}))
    return content, content.morning_loop


def _morning_on_time(monkeypatch):
    return _morning(monkeypatch, 8, False)


def _morning_catchup(monkeypatch):
    return _morning(monkeypatch, 9, True)


def _pubg(monkeypatch):
    import loops.pubg as pubg

    moment = datetime(2026, 9, 10, pubg.PUBG_ALERT_HOUR, pubg.PUBG_ALERT_MINUTE, 10, tzinfo=KST)
    played = {"createdAt": (moment - timedelta(hours=12)).astimezone(timezone.utc).isoformat()}
    sub = {"user_id": "1", "account_id": "a", "nickname": "n"}
    monkeypatch.setattr(pubg, "datetime", _frozen(moment))
    monkeypatch.setattr(pubg, "PUBG_API_KEY", "k")
    monkeypatch.setattr(pubg, "get_pubg_subscribers", _fails_once([sub]))
    monkeypatch.setattr(pubg, "pubg_wait_seconds", lambda _n: 0)
    monkeypatch.setattr(pubg, "fetch_pubg_unreported_matches", _returns(([played], "09/09")))
    monkeypatch.setattr(pubg, "fetch_pubg_season_stats", _returns({"normal": {}, "ranked": {}}))
    monkeypatch.setattr(pubg, "format_pubg_recent_summary", lambda *_a, **_kw: "")
    monkeypatch.setattr(pubg, "format_pubg_stats", lambda *_a: "pubg")
    monkeypatch.setattr(pubg, "update_pubg_snapshot", lambda *_a: None)
    return pubg, pubg.pubg_daily_loop


def _f1_standings(monkeypatch):
    import loops.sports_f1 as f1

    driver = {"Driver": {"driverId": "ver", "code": "VER"}, "points": "50"}
    monkeypatch.setattr(f1, "_check_ics_stale", _none)
    monkeypatch.setattr(f1, "_f1_active_window", _returns(True))
    monkeypatch.setattr(f1, "_next_race_start", _none)
    monkeypatch.setattr(f1, "refresh_f1db_cards", _none)
    monkeypatch.setattr(f1, "_get_session", lambda: None)
    monkeypatch.setattr(f1, "fetch_f1_standings", _returns(([driver], [], "3", None)))
    monkeypatch.setattr(f1, "_f1_standings_hash", "ver:25")
    monkeypatch.setattr(f1, "f1_standings_card", lambda *_a, **_kw: "standings")
    monkeypatch.setattr(f1, "get_subscribers_for_source", _fails_once([1]))
    return f1, f1.f1_standings_loop


@pytest.mark.parametrize(
    "arrange",
    [
        _epic_free,
        _epic_reminder,
        _us_holiday,
        _rate_change,
        _match_notice,
        _morning_on_time,
        _morning_catchup,
        _pubg,
        _f1_standings,
    ],
)
def test_an_error_before_the_send_does_not_lose_the_alert(arrange, monkeypatch):
    module, loop = arrange(monkeypatch)
    ctx = LoopCtx(with_presence=True)
    monkeypatch.setattr(module, "_ctx", ctx)

    async def _tick():
        await loop()

    asyncio.run(_tick())
    assert ctx.sent == []
    asyncio.run(_tick())
    assert len(ctx.sent) == 1
    asyncio.run(_tick())
    assert len(ctx.sent) == 1
