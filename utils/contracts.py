from typing import NotRequired, TypedDict


class MarketQuote(TypedDict):
    price: float
    change_pct: float | None
    time: NotRequired[int]
    prior_close: NotRequired[bool]


class CoinQuote(MarketQuote, total=False):
    price: float | None
    rank: int | None
    marketcap: float | None


class ExrateData(TypedDict):
    date: str | None
    rates: dict[str, float]
    diffs: dict[str, float]
    updowns: dict[str, str]


class MorningWeather(TypedDict, total=False):
    tmp: int | None
    tmn: float | None
    tmx: float | None
    pop: int | None
    sky: int | None
    pty: int | None
    day_pop: int
    day_pty: int


class MorningAir(TypedDict, total=False):
    aqi: float | None
    pm25: float | None
    pm10: float | None
    time: str
