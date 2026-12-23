"""turn_off_subscription keeps the other side of a shared spurs/f1 row (mode "all")."""

from commands_subscribe import turn_off_subscription
from utils.db_storage import add_subscriber, get_subscriber_mode


def test_shared_mode_turn_off_keeps_the_other_side():
    add_subscriber(1, "all")
    assert turn_off_subscription(1, "spurs") is True
    assert get_subscriber_mode(1) == "f1"
    assert turn_off_subscription(1, "spurs") is False
    assert turn_off_subscription(1, "f1") is True
    assert get_subscriber_mode(1) is None
