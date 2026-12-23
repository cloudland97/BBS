"""Tests for utils/ark_fetch.py — the cathiesark.com outage fallback (combined Top-40 rebuild)."""

import sys
import os
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

discord_stub = types.ModuleType("discord")
discord_stub.Object = object
sys.modules.setdefault("discord", discord_stub)

dotenv_stub = types.ModuleType("dotenv")
dotenv_stub.load_dotenv = lambda *a, **kw: None
sys.modules.setdefault("dotenv", dotenv_stub)

os.environ.setdefault("DISCORD_TOKEN", "test")
os.environ.setdefault("SPURS_ICS_URL", "http://test")
os.environ.setdefault("F1_ICS_URL", "http://test")
os.environ.setdefault("FOOTBALL_DATA_TOKEN", "test")


class TestCombinedFromHoldings:
    """Fallback ranking when the cathiesark combined table is unreachable."""

    def test_sums_across_funds_and_ranks_by_market_value(self):
        from utils.ark_fetch import _combined_from_holdings

        holdings = {
            "ARKK": {
                "TSLA": {"shares": 10, "market_value": 500.0},
                "COIN": {"shares": 5, "market_value": 300.0},
            },
            "ARKW": {
                "TSLA": {"shares": 3, "market_value": 200.0},
                "HOOD": {"shares": 8, "market_value": 400.0},
            },
        }
        combined = _combined_from_holdings(holdings)

        assert combined["TSLA"] == {"rank": 1, "market_value": 700.0}
        assert combined["HOOD"]["rank"] == 2
        assert combined["COIN"]["rank"] == 3
