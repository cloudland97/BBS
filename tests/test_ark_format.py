class TestCombinedFromHoldings:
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

        assert combined["TSLA"] == {"rank": 1, "market_value": 700.0, "shares": 13}
        assert combined["HOOD"]["rank"] == 2
        assert combined["COIN"]["rank"] == 3
