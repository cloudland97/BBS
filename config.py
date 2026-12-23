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
# FotMob public calendar of the South Korea national team (team id 7804)
KOR_NT_FOTMOB_ID = 7804
KOR_NT_ESPN_ID = 451
KOR_NT_ICS_URL = os.getenv(
    "KOR_NT_ICS_URL", f"https://pub.fotmob.com/prod/pub/api/v2/calendar/team/{KOR_NT_FOTMOB_ID}.ics"
)
# Comma-separated GP name substrings to skip (e.g. "Bahrain,Saudi Arabian")
F1_SKIP_GPS: set[str] = {s.strip() for s in os.getenv("F1_SKIP_GPS", "").split(",") if s.strip()}
GUILD_ID = os.getenv("GUILD_ID")
FOOTBALL_DATA_TOKEN = os.getenv("FOOTBALL_DATA_TOKEN")
BOK_API_KEY = os.getenv("BOK_API_KEY", "")  # ecos.bok.or.kr API key (optional)
KIS_APP_KEY = os.getenv("KIS_APP_KEY", "")  # Korea Investment Securities OpenAPI
KIS_APP_SECRET = os.getenv("KIS_APP_SECRET", "")  # Korea Investment Securities OpenAPI
AQICN_TOKEN = os.getenv("AQICN_TOKEN", "")  # AQICN/WAQI token
KMA_KEY = os.getenv("KMA_KEY", "")  # KMA short-term forecast serviceKey (data.go.kr)
ASTRO_KEY = os.getenv("ASTRO_KEY", "")  # KASI special date serviceKey (data.go.kr)
PUBG_API_KEY = os.getenv("PUBG_API_KEY", "")  # PUBG Developer Portal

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

FOOTBALL_DATA_TEAM_ID = 73  # Tottenham Hotspur (football-data.org)
FOOTBALL_DATA_BASE = "https://api.football-data.org/v4"

# League competition codes (standings-eligible competitions only)
LEAGUE_COMPETITION_CODES = ("PL", "BL1", "SA", "PD", "FL1")

ICS_CACHE_TTL = 240  # ICS cache TTL (seconds)
FD_MATCH_CACHE_TTL = 240  # football-data match cache TTL (seconds)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36"
)
YF_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/json",
}

DISCORD_BLURPLE = 0x5865F2  # Discord blurple — used for embed colors and charts

ARK_ETFS = ["ARKK", "ARKW", "ARKG", "ARKQ", "ARKF", "ARKX"]

# Rates below are fallbacks (the API fetches the live value); meeting lists need a yearly update.
BOK_RATE = 3.00  # BOK base rate (%, 2026-08-27 hike) — fallback when API fails
FED_RATE = 4.00  # Fed upper target (%, 2026-09-16 hike) — fallback when scrape fails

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

# FOMC scheduled meetings 2026-2027 (8 per year). Verified 2026-09-07 against
# https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm
# 2027 dates are the second (decision) day of each meeting and are "tentative
# until confirmed at the meeting immediately preceding it" per the Fed's page.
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
    date(2027, 10, 27),
    date(2027, 12, 8),
]

_BASE = Path(__file__).parent

BONGNEWS_LATEST_PATH = _BASE / "data" / "bongnews_latest.txt"
FEED_ALERT_TIME = "09:10"
# Daily notification times (KST), also read by utils/ops_health.py's missed-window check.
MORNING_ALERT_HOUR = 8
MORNING_ALERT_MINUTE = 30
# The briefing is fetched live at send time, so a late send is still accurate;
# past this KST time of day it stops being a "morning" briefing.
MORNING_CATCHUP_UNTIL_HM = "11:30"
PUBG_ALERT_HOUR = 10
PUBG_ALERT_MINUTE = 0
KOSPI_OPEN_HM = "09:00"
KRX_SESSION_END_HM = "15:30"
# Not 15:30: KIS still served the pre-auction index then (2026-11-06: 5,050 vs final 5,059.69).
KOSPI_CLOSE_HM = "15:35"
# The close card is fetched live at send time, so a late send is still accurate;
# past this KST time it is no longer worth a DM.
KOSPI_CLOSE_CATCHUP_UNTIL_HM = "18:00"

RATE_WINDOW = 30  # seconds — sliding window size
RATE_LIMIT = 8  # max commands per window before ban
MARKET_YF_SYMBOLS = [
    "^IXIC",
    "^N225",
    "^KS11",
    "^KQ11",
    "GC=F",
    "SI=F",
    "CL=F",
]
COINGECKO_IDS = {
    "BTC-USD": "bitcoin",
    "ETH-USD": "ethereum",
}
REER_COUNTRIES = ["KR", "US", "JP", "CN", "XM"]

# Arbitrary device id sent with YinzCam API calls.
YINZCAM_DEVICE_ID = os.getenv("YINZCAM_DEVICE_ID", "25398e67-4f18-4fba-ac85-ce0a83e1e743")
