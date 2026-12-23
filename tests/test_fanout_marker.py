"""DM fan-out marker: present while sending, gone after, and a leftover one pages once at boot."""

import asyncio
import json

import utils.delivery as delivery
import utils.tg_notify as tg


class _Channel:
    def __init__(self, seen):
        self.seen = seen

    async def send(self, *_a, **_kw):
        self.seen.append(sorted(p.name for p in delivery._FANOUT_DIR.glob("*.json")))


def test_marker_lives_only_during_fanout(tmp_path, monkeypatch):
    monkeypatch.setattr(delivery, "_FANOUT_DIR", tmp_path)
    seen: list = []

    async def _resolve(_bot, _uid, _cache):
        return _Channel(seen)

    async def _noop(_uid):
        return None

    monkeypatch.setattr(delivery, "_resolve_dm_channel", _resolve)
    monkeypatch.setattr(delivery, "_ensure_dm_cache", lambda: {})
    monkeypatch.setattr(delivery, "_ensure_forbidden_cache", lambda: {})
    monkeypatch.setattr(delivery, "_note_dm_success", _noop)

    assert asyncio.run(delivery.send_dms(object(), [1, 2], "hi", "t")) == 2
    assert seen and all(len(names) == 1 for names in seen)
    assert list(tmp_path.glob("*.json")) == []


def test_leftover_marker_pages_once_and_is_deleted(tmp_path, monkeypatch):
    monkeypatch.setattr(delivery, "_FANOUT_DIR", tmp_path)
    marker = tmp_path / "1-abc.json"
    state = {"label": "f1_result", "total": 40, "done": 12, "pid": -1}
    marker.write_text(json.dumps({**state, "started_at": "2026-11-08T01:00:00+00:00"}))
    pages: list[str] = []

    async def _send(text):
        pages.append(text)
        return True

    monkeypatch.setattr(tg, "_send", _send)
    assert asyncio.run(delivery.report_interrupted_fanouts()) == 1
    assert pages == [
        "DM fan-out interrupted: f1_result 12/40 recipients reached (started 2026-11-08 10:00 KST)"
    ]
    assert not marker.exists()
    assert asyncio.run(delivery.report_interrupted_fanouts()) == 0
