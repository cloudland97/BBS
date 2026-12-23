"""Typed contracts for fetch-layer payloads (declarations only; not enforced at runtime)."""

from typing import NotRequired, TypedDict


class MarketQuote(TypedDict):
    """Price + daily change % — utils.market_fetch._fetch_yf."""

    price: float
    change_pct: float | None
    time: NotRequired[int]  # Yahoo meta.regularMarketTime (unix seconds)
    prior_close: NotRequired[bool]  # pre-open: price and move are the last session's


class CoinQuote(MarketQuote, total=False):
    """MarketQuote plus the CoinGecko-only fields — utils.market_fetch.fetch_coin_data.
    price is redeclared: CoinGecko can omit current_price, unlike _fetch_yf's price (never None).
    """

    price: float | None
    rank: int | None
    marketcap: float | None


class ExrateData(TypedDict):
    """utils.exchange.fetch_exrate return shape."""

    date: str | None
    rates: dict[str, float]
    diffs: dict[str, float]
    updowns: dict[str, str]


class MorningWeather(TypedDict, total=False):
    """utils.morning_fetch.fetch_kma_forecast return shape; keys are only what KMA included.
    tmn/tmx can be explicitly None when the 02:00 fallback lacks them too.
    """

    tmp: int | None
    tmn: float | None
    tmx: float | None
    pop: int | None
    sky: int | None
    pty: int | None


class MorningAir(TypedDict, total=False):
    """utils.morning_fetch.fetch_kr_air / fetch_aqicn return shape (only aqicn sets aqi)."""

    aqi: float | None
    pm25: float | None
    pm10: float | None
    time: str
