import asyncio
from datetime import date, datetime, timedelta, timezone

from tests.fakes import LoopCtx
from utils.tarkov_fetch import parse_promo_codes

_SOURCE = """
const ALL_MODES: Mode[] = ['pvp', 'pvps', 'pve'];
export const codes: PromoCode[] = [
  // ---- Working ----
  { code: 'READ80LV', status: 'working', modes: ALL_MODES, added: '2026-11-17', reward: read80lv },
  // { code: 'HIDDEN', status: 'working', modes: ALL_MODES, added: '2026-11-17' },
  {
    code: "W2TX-6NU9",
    // status: 'working' until the wipe
    status: "expired", // code: gone
    modes: ['pvps', 'pve'],
    added: 'soon',
    noteKey: 'keyToolKit',
  },
  /* { code: 'DRAFT', status: 'working', modes: ALL_MODES, added: '2026-11-17' }, */
  { code: 'BAD `code`', status: 'working', modes: ALL_MODES, added: '2026-11-17' },
];
export const gifts = [
  { code: 'OUTSIDE', status: 'working', modes: ALL_MODES, added: '2026-11-17' },
];
"""


def test_codes_section_is_parsed_and_unreadable_entries_are_counted():
    assert parse_promo_codes(_SOURCE) == (
        [
            {
                "code": "READ80LV",
                "status": "working",
                "modes": ("pvp", "pvps", "pve"),
                "added": date(2026, 11, 17),
                "note_key": None,
            },
            {
                "code": "W2TX-6NU9",
                "status": "expired",
                "modes": ("pvps", "pve"),
                "added": None,
                "note_key": "keyToolKit",
            },
        ],
        1,
    )


def _entry(code, status, added):
    return {"code": code, "status": status, "modes": ("pve",), "added": added, "note_key": None}


def test_only_a_new_recent_working_code_goes_out_and_only_once(monkeypatch):
    import loops.tarkov as mod

    today = datetime.now(timezone.utc).date()
    codes = [_entry("KNOWN", "working", today)]

    async def _codes():
        return list(codes)

    async def _no_posts():
        return None

    monkeypatch.setattr(mod, "fetch_tarkov_codes", _codes)
    monkeypatch.setattr(mod, "fetch_tarkov_telegram", _no_posts)
    monkeypatch.setattr(mod, "get_tarkov_subscribers", lambda: [1])
    monkeypatch.setattr(mod, "_ctx", LoopCtx())

    asyncio.run(mod.tarkov_promo_loop())
    assert mod._ctx.sent == []

    codes += [
        _entry("NEWCODE", "working", today),
        _entry("DEADCODE", "expired", today),
        _entry("OLDCODE", "working", today - timedelta(days=5)),
    ]
    asyncio.run(mod.tarkov_promo_loop())
    asyncio.run(mod.tarkov_promo_loop())
    assert [label for _uids, _card, label in mod._ctx.sent] == ["tarkov code:NEWCODE"]
