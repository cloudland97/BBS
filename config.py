import os
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

import discord
from dotenv import load_dotenv

load_dotenv("bss.env")

TOKEN = os.getenv("DISCORD_TOKEN")
SPURS_ICS_URL = os.getenv("SPURS_ICS_URL")
F1_ICS_URL = os.getenv("F1_ICS_URL")
KOR_NT_FOTMOB_ID = 7804
KOR_NT_ESPN_ID = 451
KOR_NT_ICS_URL = os.getenv(
    "KOR_NT_ICS_URL", f"https://pub.fotmob.com/prod/pub/api/v2/calendar/team/{KOR_NT_FOTMOB_ID}.ics"
)
F1_SKIP_GPS: set[str] = {s.strip() for s in os.getenv("F1_SKIP_GPS", "").split(",") if s.strip()}
GUILD_ID = os.getenv("GUILD_ID")
FOOTBALL_DATA_TOKEN = os.getenv("FOOTBALL_DATA_TOKEN")
BOK_API_KEY = os.getenv("BOK_API_KEY", "")
KIS_APP_KEY = os.getenv("KIS_APP_KEY", "")
KIS_APP_SECRET = os.getenv("KIS_APP_SECRET", "")
AQICN_TOKEN = os.getenv("AQICN_TOKEN", "")
KMA_KEY = os.getenv("KMA_KEY", "")
ASTRO_KEY = os.getenv("ASTRO_KEY", "")
PUBG_API_KEY = os.getenv("PUBG_API_KEY", "")

GUILD = discord.Object(id=int(GUILD_ID)) if GUILD_ID else None
KST = ZoneInfo("Asia/Seoul")
ET = ZoneInfo("America/New_York")

if not TOKEN:
    raise RuntimeError("DISCORD_TOKEN is empty. Check bss.env!")
if not SPURS_ICS_URL:
    raise RuntimeError("SPURS_ICS_URL is empty. Check bss.env!")
if not F1_ICS_URL:
    raise RuntimeError("F1_ICS_URL is empty. Check bss.env!")
if not FOOTBALL_DATA_TOKEN:
    raise RuntimeError("FOOTBALL_DATA_TOKEN is empty. Check bss.env!")

FOOTBALL_DATA_TEAM_ID = 73
FOOTBALL_DATA_BASE = "https://api.football-data.org/v4"

LEAGUE_COMPETITION_CODES = ("PL", "BL1", "SA", "PD", "FL1")

ICS_CACHE_TTL = 240
FD_MATCH_CACHE_TTL = 240

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36"
)
YF_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/json",
}

DISCORD_BLURPLE = 0x5865F2

ARK_ETFS = ["ARKK", "ARKW", "ARKG", "ARKQ", "ARKF", "ARKX"]
ARK_TOP_ROWS = 40
ARK_PANEL_ROWS = 25

# BOK Monetary Policy Board rate decisions. 2026 verified 2026-09-07 against
# https://www.bok.or.kr/eng/main/contents.do?menuNo=400020; 2027 from the BOK release of
# 2026-10-29 as carried by the press (verified 2026-12-20; the English page still ended at 2026).
# BOK publishes the next year in late October. rate_alert_loop alerts when no future date is left.
BOK_MEETINGS = [
    date(2026, 1, 15),
    date(2026, 2, 26),
    date(2026, 4, 10),
    date(2026, 5, 28),
    date(2026, 7, 16),
    date(2026, 8, 27),
    date(2026, 10, 22),
    date(2026, 11, 26),
    date(2027, 1, 14),
    date(2027, 2, 25),
    date(2027, 4, 9),
    date(2027, 5, 27),
    date(2027, 7, 15),
    date(2027, 8, 26),
    date(2027, 10, 15),
    date(2027, 11, 25),
]

# FOMC rate-decision days (second day of each meeting), verified 2026-12-24 against
# https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm. The 2027-10-27 meeting is left
# out: per .../newsevents/pressreleases/monetary20261112a.htm it announces no policy decision.
FED_MEETINGS = [
    date(2026, 1, 28),
    date(2026, 3, 18),
    date(2026, 4, 29),
    date(2026, 6, 17),
    date(2026, 7, 29),
    date(2026, 9, 16),
    date(2026, 10, 28),
    date(2026, 12, 9),
    date(2027, 1, 27),
    date(2027, 3, 17),
    date(2027, 4, 28),
    date(2027, 6, 9),
    date(2027, 7, 28),
    date(2027, 9, 15),
    date(2027, 11, 17),
]

_BASE = Path(__file__).parent

BONGNEWS_LATEST_PATH = _BASE / "data" / "bongnews_latest.txt"
FEED_ALERT_TIME = "09:10"
MORNING_ALERT_HOUR = 8
MORNING_ALERT_MINUTE = 30
MORNING_CATCHUP_UNTIL_HM = "11:30"
PUBG_ALERT_HOUR = 10
PUBG_ALERT_MINUTE = 0
KOSPI_OPEN_HM = "09:00"
KRX_SESSION_END_HM = "15:30"
# Not 15:30: KIS still served the pre-auction index then (2026-11-06: 5,050 vs final 5,059.69).
KOSPI_CLOSE_HM = "15:35"
KOSPI_CLOSE_CATCHUP_UNTIL_HM = "18:00"
# College entrance exam days: KRX runs 10:00-16:30. Add the next date every year.
KRX_CSAT_DAYS = {date(2026, 11, 19), date(2027, 11, 18)}

RATE_WINDOW = 30
RATE_LIMIT = 8
MARKET_YF_SYMBOLS = [
    "^IXIC",
    "^KS11",
    "^KQ11",
    "GC=F",
    "SI=F",
    "CL=F",
]
COINGECKO_IDS = {
    "BTC-USD": "bitcoin",
}
REER_COUNTRIES = ["KR", "US", "JP", "CN", "XM"]

YINZCAM_DEVICE_ID = os.getenv("YINZCAM_DEVICE_ID", "25398e67-4f18-4fba-ac85-ce0a83e1e743")
