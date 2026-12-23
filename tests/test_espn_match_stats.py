from utils.espn_match_stats import parse_espn_match_stats

# Trimmed ESPN eng.1 summary, event 401879205 (probed 2026-12-17).
_SUMMARY = {
    "boxscore": {
        "teams": [
            {
                "team": {"displayName": "Hull City"},
                "statistics": [
                    {"name": "possessionPct", "displayValue": "20.4"},
                    {"name": "totalShots", "displayValue": "11"},
                    {"name": "shotsOnTarget", "displayValue": "5"},
                ],
            },
            {
                "team": {"displayName": "Tottenham Hotspur"},
                "statistics": [
                    {"name": "possessionPct", "displayValue": "79.6"},
                    {"name": "totalShots", "displayValue": "21"},
                    {"name": "shotsOnTarget", "displayValue": "6"},
                ],
            },
        ]
    },
    "rosters": [
        {
            "team": {"displayName": "Hull City"},
            "roster": [
                {
                    "athlete": {"displayName": "Hull Guy"},
                    "stats": [
                        {"name": "appearances", "value": 1.0},
                        {"name": "totalGoals", "value": 1.0},
                    ],
                }
            ],
        },
        {
            "team": {"displayName": "Tottenham Hotspur"},
            "roster": [
                {
                    "athlete": {"displayName": "Scorer"},
                    "stats": [
                        {"name": "appearances", "value": 1.0},
                        {"name": "totalGoals", "value": 1.0},
                        {"name": "goalAssists", "value": 1.0},
                        {"name": "yellowCards", "value": 1.0},
                    ],
                },
                {
                    "athlete": {"displayName": "Bench"},
                    "stats": [
                        {"name": "appearances", "value": 0.0},
                        {"name": "totalGoals", "value": 0.0},
                    ],
                },
                {
                    "athlete": {"displayName": "Quiet"},
                    "stats": [{"name": "appearances", "value": 1.0}],
                },
            ],
        },
    ],
}


def test_parse_spurs_first_and_appeared_only():
    spurs, opp = parse_espn_match_stats(_SUMMARY)["sides"]
    assert spurs["name"] == "Tottenham Hotspur" and opp["name"] == "Hull City"
    assert spurs["team"] == {"poss": 79.6, "shots": 21.0, "sot": 6.0}
    assert opp["team"] == {"poss": 20.4, "shots": 11.0, "sot": 5.0}
    assert [p["name"] for p in spurs["players"]] == ["Scorer", "Quiet"]
    assert spurs["players"][0]["goals"] == 1 and spurs["players"][0]["yellow"] == 1
    assert [p["name"] for p in opp["players"]] == ["Hull Guy"]


def test_parse_empty_is_none():
    assert parse_espn_match_stats({}) is None
