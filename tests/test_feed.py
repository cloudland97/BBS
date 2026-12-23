"""utils/feed.py: a missing value must not be filled with a wrong one."""


class TestSeoulWeatherCells:
    def test_missing_min_is_not_filled_from_the_current_temperature(self):
        from utils.feed import _fmt_morning

        result = _fmt_morning({"wx": {"sky": 1, "tmx": 25, "tmp": 21}})
        assert "25\u00b0/-" in result
        assert "21" not in result
