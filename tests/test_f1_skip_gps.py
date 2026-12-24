from datetime import datetime

from config import KST


def _race(gp: str, year: int, month: int) -> dict:
    return {
        "uid": f"{gp}{year}",
        "summary": f"F1 {gp} Grand Prix - Race",
        "start_kst": datetime(year, month, 15, tzinfo=KST),
    }


def test_skip_applies_to_its_own_season_only(monkeypatch, caplog):
    from utils import ics

    monkeypatch.setattr(ics, "F1_SKIP_GPS", {"2026:Bahrain", "Saudi Arabian"})
    ics._parse_f1_skips.cache_clear()

    assert ics.f1_skipped(_race("Bahrain", 2026, 4))
    assert not ics.f1_skipped(_race("Bahrain", 2027, 3))
    assert not ics.f1_skipped(_race("Australian", 2026, 3))
    assert not ics.f1_skipped(_race("Saudi Arabian", 2026, 4))
    errors = [r for r in caplog.records if "F1_SKIP_GPS" in r.getMessage()]
    assert [r.levelname for r in errors] == ["ERROR"]
    assert "Saudi" not in errors[0].getMessage()
