"""List Premier League roster players missing from the Korean name tables.

Run after each registration deadline (docs/OPS.md "선수 한글 이름표"):
    .venv/Scripts/python.exe -X utf8 scripts/pl_roster_new_names.py < /dev/null
"""

import json
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from utils.fotmob import ko_player_name  # noqa: E402

BASE = "https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1"


def _get(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def main() -> None:
    teams = [x["team"] for x in _get(f"{BASE}/teams")["sports"][0]["leagues"][0]["teams"]]
    missing: dict[str, list[str]] = {}
    total = 0
    for t in teams:
        for a in _get(f"{BASE}/teams/{t['id']}/roster").get("athletes", []):
            name = a.get("displayName") or ""
            total += 1
            if name and ko_player_name(name) == name:
                missing.setdefault(t["displayName"], []).append(name)
    print(json.dumps(missing, ensure_ascii=False, indent=1))
    print(f"roster players {total}, missing {sum(map(len, missing.values()))}", file=sys.stderr)


if __name__ == "__main__":
    main()
