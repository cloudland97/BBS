import asyncio
import dataclasses
import threading
import time

from commands_subscribe import turn_off_subscription
from tests.fakes import FakeInteraction
from utils import add_morning_city, get_morning_cities, subscriptions
from utils.db_storage import add_subscriber, get_subscriber_mode
from utils.epic_fetch import add_epic_subscriber, is_epic_subscriber


def test_shared_mode_turn_off_keeps_the_other_side():
    add_subscriber(1, "all")
    assert turn_off_subscription(1, "spurs") is True
    assert get_subscriber_mode(1) == "f1"
    assert turn_off_subscription(1, "spurs") is False
    assert turn_off_subscription(1, "f1") is True
    assert get_subscriber_mode(1) is None


def test_both_sides_turned_on_together_are_both_kept():
    row: dict[int, str] = {}

    def _get(uid):
        mode = row.get(uid)
        time.sleep(0.02)
        return mode

    fns = (_get, row.__setitem__, lambda uid: row.pop(uid, None))
    a = subscriptions._pair("a", "a", "b", "a", fns, None, None)
    b = subscriptions._pair("b", "b", "a", "b", fns, None, None)
    threads = [threading.Thread(target=s.turn_on, args=(1,)) for s in (a, b)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert row == {1: "all"}


def test_unsubscribe_all_continues_past_a_failed_removal(monkeypatch):
    uid = 2
    add_subscriber(uid, "all")
    add_epic_subscriber(uid)

    def _locked(_uid):
        raise RuntimeError("database is locked")

    for key in ("f1", "spurs"):
        broken = dataclasses.replace(subscriptions.get(key), remove_all=_locked)
        monkeypatch.setitem(subscriptions._BY_KEY, key, broken)
    off, left = subscriptions.unsubscribe_all(uid)
    assert off == ["epic"]
    assert sorted(left) == ["f1", "spurs"]
    assert is_epic_subscriber(uid) is False


def test_a_stale_city_picker_saves_exactly_what_was_picked():
    from commands_morning import _apply_city_selection

    uid = 3
    # Seoul was added after the picker opened, so the picker never showed it as selected.
    add_morning_city(uid, "Seoul")
    asyncio.run(_apply_city_selection(FakeInteraction(uid=uid), uid, {"Busan"}))
    assert set(get_morning_cities(uid)) == {"Busan"}
