import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from utils.market_format import _commodity_rows  # noqa: E402


class TestKrwMetalRow:
    def _gold_price(self, pct):
        rows = _commodity_rows({"GC=F": {"price": 2500.0, "change_pct": pct}}, {}, 1340.5)
        return next(row[2] for asset, row in rows if asset["symbol"] == "GC=F")

    def test_usd_per_ounce_becomes_krw_per_don(self):
        assert self._gold_price(1.23) == "₩404,044"
