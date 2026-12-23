"""Missed daily-loop detection behind the boot catch-up.

On 2026-09-09 the bot was down 21:52-22:22 and the 22:00 daily loop never ran (3c1144c).
"""

import os
import sys
from datetime import datetime, timezone


sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from config import KST
from utils.loop_registry import missed_daily_loops


class TestMissedDailyLoops:
    def test_a_stale_last_run_is_reported_missed(self):
        last_runs = {"ark_loop": datetime(2026, 9, 8, 11, 0, tzinfo=timezone.utc)}
        now = datetime(2026, 9, 9, 20, 22, tzinfo=KST)
        assert missed_daily_loops(now, last_runs) == ["ark_loop"]
