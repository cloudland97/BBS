from config import KST
from utils.cards import Card
from utils.i18n import t as _t

_ACCENT_DISASTER = 0xD32F2F


def format_disaster(ev: dict) -> Card:
    title = _t("disaster_title").format(kind=_t(f"disaster_kind_{ev['hazard'].lower()}"))
    source, level = ev["source"], ev["level"]
    if source == "gdacs":
        info = [_t("disaster_upgraded" if ev["upgraded"] else f"disaster_gdacs_{level.lower()}")]
    elif source == "usgs":
        info = [_t("disaster_pager_upgraded" if ev["upgraded"] else f"disaster_pager_{level}")]
    elif source == "jma":
        maxi = level.replace("-", _t("disaster_shindo_lower")).replace(
            "+", _t("disaster_shindo_upper")
        )
        info = [_t("disaster_shindo").format(maxi=maxi)]
    elif ev["upgraded"]:
        info = [_t("disaster_tsunami_upgraded")]
    else:
        info = [
            _t("disaster_tsunami_major" if "大津波警報" in level else "disaster_tsunami_warning")
        ]
    if ev["mag"]:
        info.append(_t("disaster_mag").format(mag=f"{ev['mag']:.1f}"))
    if ev["wind"]:
        info.append(_t("disaster_wind").format(kmh=round(ev["wind"])))
    # JMA's first intensity bulletin has no epicentre yet.
    place = ev["place"] or _t("disaster_place_pending" if source == "jma" else "disaster_no_place")
    section = f"**{place}**\n" + " · ".join(info)
    section += f"\n-# \U0001f517 [{_t('disaster_link')}]({ev['url']})"
    return Card(
        _ACCENT_DISASTER,
        title,
        ev["ts"].astimezone(KST).strftime("%m/%d %H:%M KST"),
        [section],
        summary=f"{title} · {place}",
    )
