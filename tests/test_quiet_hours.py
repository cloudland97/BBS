from datetime import datetime

from config import KST
from utils.delivery import is_quiet

WEEKDAYS_2300_0730 = (23 * 60, 7 * 60 + 30, "01234")


def _at(day: int, hour: int, minute: int) -> datetime:
    return datetime(2026, 11, 9 + day, hour, minute, tzinfo=KST)


def test_is_quiet_window_belongs_to_start_day():
    s = WEEKDAYS_2300_0730
    assert is_quiet(s, _at(0, 23, 30))
    assert is_quiet(s, _at(1, 7, 29))
    assert not is_quiet(s, _at(1, 7, 30))
    assert is_quiet(s, _at(5, 1, 0))
    assert not is_quiet(s, _at(6, 23, 30))
    assert not is_quiet(s, _at(0, 3, 0))
    assert not is_quiet(None, _at(0, 23, 30))
