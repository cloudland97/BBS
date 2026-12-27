MARKET_INDEX_ASSETS = [
    {"label": "NASDAQ", "symbol": "^IXIC", "price_fmt": ",.0f"},
    {"label": "KOSPI", "symbol": "^KS11", "price_fmt": ",.0f"},
]

MARKET_COMMODITY_ASSETS = [
    {"label": "WTI", "symbol": "CL=F", "price_fmt": ",.2f", "source": "yf"},
    {"label": "Gold", "symbol": "GC=F", "source": "metal_krw"},
    {"label": "Silver", "symbol": "SI=F", "source": "metal_krw"},
    {"label": "BTC", "symbol": "BTC-USD", "source": "coin"},
]

MARKET_CHART_ASSETS = [
    {"label": "KOSPI", "symbol": "^KS11", "row": 0},
    {"label": "NASDAQ", "symbol": "^IXIC", "row": 0},
    {"label": "BTC", "symbol": "BTC-USD", "row": 1},
    {"label": "Gold", "symbol": "GC=F", "row": 1},
    {"label": "Silver", "symbol": "SI=F", "row": 1},
    {"label": "WTI", "symbol": "CL=F", "row": 1},
]

PERIOD_KEYS = {
    "5d": "mkt_period_1w",
    "1mo": "mkt_period_1m",
    "3mo": "mkt_period_3m",
    "6mo": "mkt_period_6m",
    "1y": "mkt_period_1y",
}

# The four tracked currencies: fetch (exchange.py), card + DM (market_format.py)
# and the feed line all read this. Order = smbs conId positions (USD 1, JPY 2, EUR 3, CNH 9).
EXRATE_SPEC = (
    {
        "symbol": "USD",
        "updown_key": "updown1",
        "diff_key": "diff1",
        "card_label": "USD",
        "card_fmt": ",.2f",
        "diff_fmt": ".1f",
    },
    {
        "symbol": "JPY",
        "updown_key": "updown2",
        "diff_key": "diff2",
        # smbs quotes JPY per 100 yen; without the marker the rate reads 100x low.
        "card_label": "JPY100",
        "card_fmt": ",.2f",
        "diff_fmt": ".1f",
    },
    {
        "symbol": "EUR",
        "updown_key": "updown3",
        "diff_key": "diff3",
        "card_label": "EUR",
        "card_fmt": ",.2f",
        "diff_fmt": ".1f",
    },
    {
        "symbol": "CNH",
        "updown_key": "updown9",
        "diff_key": "diff9",
        "card_label": "CNH",
        "card_fmt": ",.2f",
        "diff_fmt": ".2f",
    },
)

EXRATE_CARD_ORDER = ("USD", "EUR", "JPY", "CNH")

EXRATE_ARROW = {"0": "▲", "1": "▼", "3": "─", "2": "▲"}
EXRATE_DOT = {
    "0": "\U0001f534",
    "1": "\U0001f535",
    "3": "⚪",
    "2": "\U0001f534",
}
