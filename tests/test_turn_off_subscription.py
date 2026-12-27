import dataclasses

from utils import subscriptions
from utils.db_storage import add_subscriber, get_subscriber_mode
from utils.epic_fetch import add_epic_subscriber, is_epic_subscriber
from utils.subscriptions import turn_off_subscription


def test_shared_mode_turn_off_keeps_the_other_side():
    add_subscriber(1, "all")
    assert turn_off_subscription(1, "spurs") is True
    assert get_subscriber_mode(1) == "f1"
    assert turn_off_subscription(1, "spurs") is False
    assert turn_off_subscription(1, "f1") is True
    assert get_subscriber_mode(1) is None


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
