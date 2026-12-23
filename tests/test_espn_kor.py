"""ESPN Korea summary contract: lineup and key-event parsing (fixture: KSA v KOR, 2026-11-13)."""

import copy
import json
from pathlib import Path

from utils.espn_kor import parse_espn_events, parse_espn_lineup

_FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "espn_kor_ksa.json").read_text(encoding="utf-8")
)


def test_lineup_needs_eleven_starters_per_side():
    lineup = parse_espn_lineup(copy.deepcopy(_FIXTURE))
    assert lineup is not None
    kor = next(s for s in lineup["sides"] if s["is_kor"])
    assert kor["formation"] == "4-2-3-1" and len(kor["starters"]) == 11
    opp = next(s for s in lineup["sides"] if not s["is_kor"])
    assert opp["bench"] == []

    short = copy.deepcopy(_FIXTURE)
    starter = next(p for p in short["rosters"][1]["roster"] if p["starter"])
    starter["starter"] = False
    assert parse_espn_lineup(short) is None


def test_events_normalized_and_noise_dropped():
    events = parse_espn_events(copy.deepcopy(_FIXTURE))
    assert [e["kind"] for e in events] == ["yellow", "goal", "sub"]
    yellow, goal, sub = events
    assert (sub["side"], sub["player_raw"], sub["off"]) == ("kor", "Lee Myung-Jae", "Cho Hyun-taek")
    assert (yellow["side"], yellow["minute"]) == ("kor", "25")
    assert (goal["side"], goal["minute"]) == ("opp", "45+1")
    assert goal["player"] == "Marwan Al-Sahafi" and goal["assist"] == "Abdullah Al-Hamdan"


def test_refined_goal_types_are_goals():
    # 2026-11-14 KSA-KOR 59': "goal---header" was skipped as an unknown type.
    header = copy.deepcopy(_FIXTURE)
    row = next(k for k in header["keyEvents"] if k["type"]["type"] == "goal")
    row["type"]["type"] = "goal---header"
    goals = [e for e in parse_espn_events(header) if e["kind"] == "goal"]
    assert [g["player"] for g in goals] == ["Marwan Al-Sahafi"]
