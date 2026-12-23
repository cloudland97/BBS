"""Morning briefing message formatting."""

import math
from datetime import datetime

from config import KST
from utils.cards import ACCENT_MORNING, Card, heading
from utils.contracts import MorningAir, MorningWeather
from utils.formatters import as_number as _as_number
from utils.i18n import t as _t, weekday_ko


def _pm25_grade(v: float | None) -> str:
    """Grade emoji for PM2.5 µg/m³ (Korean standard: ≤15 good, ≤35 moderate, ≤75 bad)."""
    if v is None:
        return "⚪"
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "⚪"
    if v <= 15:
        return "🟢"
    if v <= 35:
        return "🟡"
    if v <= 75:
        return "🟠"
    return "🔴"


def _half_up(x: float) -> int:
    # round() is half-to-even (8.5 -> 8); displayed values round half up.
    return math.floor(x + 0.5)


def _aqi_grade(aqi) -> str:
    """Grade emoji for AQICN AQI value."""
    try:
        v = int(aqi)
    except (TypeError, ValueError):
        return "⚪"
    if v <= 50:
        return "🟢"
    if v <= 100:
        return "🟡"
    if v <= 150:
        return "🟠"
    return "🔴"


# WMO weather interpretation codes → icon
def _wmo_icon(code: int | None) -> str:
    if code is None:
        return "🌤️"
    if code == 0:
        return "☀️"
    if code <= 3:
        return "⛅"
    if code <= 48:
        return "🌫️"
    if code <= 67:
        return "🌧️"
    if code <= 77:
        return "❄️"
    if code <= 82:
        return "🌦️"
    if code <= 86:  # snow showers
        return "🌨️"
    return "⛈️"


# KMA SKY/PTY codes → icon
_SKY_ICON = {1: "☀️", 3: "⛅", 4: "☁️"}
_PTY_ICON = {1: "🌧️", 2: "🌨️", 3: "❄️", 4: "🌦️"}


def _kma_icon(sky: int | None, pty: int | None) -> str:
    if pty and pty != 0:
        return _PTY_ICON.get(pty, "🌧️")
    return _SKY_ICON.get(sky, "🌤️")


_COUNTRY_FLAGS = {"JP": "\U0001f1ef\U0001f1f5", "US": "\U0001f1fa\U0001f1f8"}


def _kr_row(row: dict) -> tuple[str, str]:
    """(display line, push-preview text) for a Korean city row."""
    name = row["name"]
    aq: MorningAir = row.get("aq") or {}
    wx: MorningWeather = row.get("wx") or {}
    pm25 = aq.get("pm25")
    tmp = wx.get("tmp")
    tmn = wx.get("tmn")
    tmx = wx.get("tmx")
    pop = wx.get("pop")

    icon = _kma_icon(wx.get("sky"), wx.get("pty"))
    if tmx is not None or tmn is not None:
        tmx_s = f"{_half_up(tmx)}\u00b0" if tmx is not None else "-"
        tmn_s = f"{_half_up(tmn)}\u00b0" if tmn is not None else "-"
        temp = f"{tmx_s}/{tmn_s}"
    elif tmp is not None:
        temp = f"{_half_up(tmp)}\u00b0"
    else:
        temp = ""

    # Unit is spelled out because the world rows carry an AQI index with identical dot styling.
    pm25_val = f"{_half_up(pm25)}\u338d/\u33a5" if pm25 is not None else "-"
    aq_str = f"{_pm25_grade(pm25)} {pm25_val}"

    rain_str = f"☔{int(pop)}%" if pop and int(pop) > 0 else ""

    parts = [name]
    if temp:
        parts.append(f"{icon} **{temp}**")
    if rain_str:
        parts.append(rain_str)
    parts.append(aq_str)
    return "  ".join(parts), " ".join(p for p in (name, temp, rain_str) if p)


def format_morning_message(
    special_date: str | None,
    intl_results: list[dict],  # [{city_cfg, "aq": dict|None, "wx": dict|None}, ...]
    city_rows: list[dict],  # [{"name": display_name, "aq": dict|None, "wx": dict|None}, ...]
    foreign_holidays: list | None = None,
    title_key: str = "card_morning_title",
) -> Card:
    """Build the morning briefing card; the summary previews the first city's weather."""
    now = datetime.now(KST)
    title = _t(title_key).format(m=now.month, d=now.day, w=weekday_ko(now))
    sections: list[str] = []
    previews: list[str] = []

    lines = []
    if special_date:
        lines.append(_t("morning_special").format(name=special_date))
    # Foreign holidays (JP / US) from Nager.Date
    if foreign_holidays:
        parts = []
        for h in foreign_holidays:
            flag = _COUNTRY_FLAGS.get(h["country_code"], "")
            if h["country_code"] == "JP":
                name = h.get("local_name") or h.get("name", "")
            else:
                name = h.get("name") or h.get("local_name", "")
            parts.append(f"{flag} {name}")
        lines.append(" / ".join(parts))
    if lines:
        sections.append("\n".join(lines))

    my = [r for r in city_rows if not r.get("major")]
    major = [r for r in city_rows if r.get("major")]
    for heading_key, rows in (("morning_my_city", my), ("morning_kr_major", major)):
        if not rows:
            continue
        lines = [heading(_t(heading_key))]
        for row in rows:
            line, preview = _kr_row(row)
            lines.append(line)
            previews.append(preview)
        sections.append("\n".join(lines))

    # International section in INTL_CITIES order.
    if intl_results:
        lines = [heading(_t("morning_intl"))]
        for entry in intl_results:
            label = entry.get("label_ko") or entry.get("label") or "?"
            aq: MorningAir = entry.get("aq") or {}
            wx = entry.get("wx") or {}  # Open-Meteo shape (tmax/tmin/wcode), not MorningWeather

            tmax = wx.get("tmax")
            tmin = wx.get("tmin")
            wcode = wx.get("wcode")
            temp = ""
            if tmax is not None or tmin is not None:
                tmax_s = f"{_half_up(tmax)}\u00b0" if tmax is not None else "-"
                tmin_s = f"{_half_up(tmin)}\u00b0" if tmin is not None else "-"
                temp = f"{tmax_s}/{tmin_s}"

            # Air quality: AQI index, labelled so it is not read as the PM2.5
            # concentration shown above. A station with no data reports "-", so coerce first.
            aqi = _as_number(aq.get("aqi"))
            if aqi is not None:
                grade = _aqi_grade(aqi)
                aq_str = f"{grade} AQI {int(aqi)}"
            elif "aqicn" in entry and entry["aqicn"] is None:
                aq_str = ""  # city has no AQI station at all (INTL_CITIES)
            else:
                aq_str = "⚪ AQI -"

            parts = [label]
            if temp:
                parts.append(f"{_wmo_icon(wcode)} **{temp}**")
            if aq_str:
                parts.append(aq_str)
            lines.append("  ".join(parts))
            previews.append(" ".join(p for p in (label, temp) if p))
        sections.append("\n".join(lines))

    # Push preview: date, then the first city's name, temperatures and rain chance.
    return Card(
        ACCENT_MORNING,
        title,
        sections=sections,
        summary=f"🌅 {now.month}.{now.day} {previews[0]}" if previews else title,
    )
