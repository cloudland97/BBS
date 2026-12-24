from utils.formatters import format_h2h_message, format_result_message


def _shootout(**score):
    return {
        "homeTeam": {"id": 73, "name": "Tottenham Hotspur FC"},
        "awayTeam": {"id": 1, "name": "Fulham FC"},
        "utcDate": "2026-12-03T20:00:00Z",
        "score": {
            "winner": "HOME_TEAM",
            "duration": "PENALTY_SHOOTOUT",
            "fullTime": {"home": 6, "away": 5},
            "penalties": {"home": 5, "away": 4},
            **score,
        },
    }


def test_shootout_kicks_are_not_added_to_the_score():
    regular = {"regularTime": {"home": 1, "away": 1}, "extraTime": {"home": 0, "away": 0}}
    for match in (_shootout(**regular), _shootout()):
        line = format_h2h_message({"matches": [match]}).splitlines()[1]
        assert "1-1" in line and "5-4" in line and "6-5" not in line
        assert "1 - 1" in format_result_message(match, True, ([], None), []).summary
