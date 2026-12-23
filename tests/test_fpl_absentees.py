"""FPL bootstrap-static contract: parse, team pick by lineup overlap, absentee lines."""

from datetime import date

from utils.fpl_fetch import parse_fpl_bootstrap
from utils.fpl_format import format_absentee, team_absentees
from utils.i18n import t


def _el(team, first, second, status="a", chance=None, news="", added=None):
    return {
        "team": team,
        "first_name": first,
        "second_name": second,
        "web_name": second,
        "status": status,
        "chance_of_playing_next_round": chance,
        "news": news,
        "news_added": f"2026-{added}T09:00:00Z" if added else None,
    }


# Shape of GET /api/bootstrap-static/ as measured 2026-12-20.
BOOTSTRAP = {
    "teams": [{"id": 18, "name": "Spurs"}, {"id": 12, "name": "Liverpool"}],
    "elements": [
        *[_el(18, "Spurs", n) for n in ("Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot")],
        _el(18, "Ivan", "Injured", "i", 0, "Knee injury - Unknown return date", "07-23"),
        _el(18, "Dan", "Doubtful", "d", 25, "Calf injury - 25% chance of playing", "12-10"),
        _el(18, "Sam", "Suspended", "s", 0, "Suspended until 03 Jan", "12-15"),
        _el(18, "Fred", "Tired", "i", 0, "Fatigue - Expected back 26 Dec", "12-18"),
        _el(18, "Lou", "Loaned", "u", 0, "Joined Boca on loan", "08-30"),
        _el(18, "Ben", "Benched", "d", 75, "Ankle injury - 75% chance of playing", "12-17"),
        *[_el(12, "Pool", n) for n in ("Alpha", "Golf", "Hotel")],
        _el(12, "Kai", "Hurt", "i", 0, "Hamstring injury - Unknown return date", "11-01"),
    ],
}
SPURS_LINEUP = [f"X {n}" for n in ("Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot")]
SPURS_LINEUP.append("Ben Benched")


def _by_name(players):
    return {p["second_name"]: p for p in players}


def test_parse_rejects_bad_payload():
    assert parse_fpl_bootstrap(None) is None
    assert parse_fpl_bootstrap({"teams": []}) is None
    assert parse_fpl_bootstrap({"teams": {}, "elements": []}) is None


def test_team_pick_and_exclusions():
    fpl = parse_fpl_bootstrap(BOOTSTRAP)
    out = team_absentees(fpl, SPURS_LINEUP)
    assert [p["second_name"] for p in out] == ["Injured", "Suspended", "Tired", "Doubtful"]
    # Fewer than 5 overlapping names: no team picked.
    assert team_absentees(fpl, SPURS_LINEUP[:3]) == []


def test_format_representative_players():
    players = _by_name(parse_fpl_bootstrap(BOOTSTRAP)["players"])
    start = date(2026, 8, 1)
    assert format_absentee(players["Injured"], start) == (
        f"Injured ({t('inj_knee')} · {t('absent_preseason')})"
    )
    assert format_absentee(players["Doubtful"], start) == (
        f"Doubtful ({t('inj_calf')} · {t('absent_doubtful').format(pct=25)}"
        f" · {t('absent_since').format(date='12/10')})"
    )
    assert format_absentee(players["Tired"], start) == (
        f"Tired ({t('inj_fatigue')} · {t('absent_since').format(date='12/18')}"
        f" · {t('absent_back').format(date='12/26')})"
    )
