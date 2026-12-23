"""Tests for utils/market_kis.py token handling — audit F-28 and B-08."""

import asyncio
import json
from datetime import datetime, timedelta
from unittest.mock import patch

import utils.market_kis as mk
from config import KST
from tests.fakes import JsonSession


def _Session(payload=None, raise_exc=None):
    return JsonSession(payload, raise_exc=raise_exc, method="post")


def _reset():
    mk._kis_token = None
    mk._kis_token_expires = None
    mk._kis_token_lock = None


class TestTokenRedaction:
    def setup_method(self):
        _reset()

    def teardown_method(self):
        _reset()

    def test_a_freshly_issued_token_is_registered_for_masking(self):
        import tempfile
        import os

        path = os.path.join(tempfile.mkdtemp(), "kis_token.json")
        payload = {"access_token": "tok-abcdefghijkl", "expires_in": 86400}
        registered = []

        async def _run():
            with (
                patch.object(mk, "KIS_APP_KEY", "k"),
                patch.object(mk, "KIS_APP_SECRET", "s"),
                patch.object(mk, "_KIS_TOKEN_PATH", path),
                patch.object(mk, "get_session", lambda: _Session(payload)),
                patch.object(mk, "register_secret", lambda v: registered.append(v)),
            ):
                return await mk._fetch_kis_token()

        asyncio.run(_run())
        assert "tok-abcdefghijkl" in registered

    def test_a_token_restored_from_disk_is_registered_too(self):
        import tempfile
        import os

        path = os.path.join(tempfile.mkdtemp(), "kis_token.json")
        expires = (datetime.now(KST) + timedelta(hours=5)).isoformat()
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"token": "cached-token-xyz", "expires": expires}, f)
        registered = []

        async def _run():
            with (
                patch.object(mk, "KIS_APP_KEY", "k"),
                patch.object(mk, "KIS_APP_SECRET", "s"),
                patch.object(mk, "_KIS_TOKEN_PATH", path),
                patch.object(mk, "register_secret", lambda v: registered.append(v)),
            ):
                return await mk._fetch_kis_token()

        asyncio.run(_run())
        assert "cached-token-xyz" in registered


class TestIndexChangePctParsing:
    """A missing or unreadable move must not become a confirmed 0.00%."""

    def _indices(self, output: dict):
        async def _token():
            return "tok"

        session = JsonSession({"output": output})
        with (
            patch.object(mk, "_fetch_kis_token", _token),
            patch.object(mk, "get_session", lambda: session),
        ):
            return asyncio.run(mk._fetch_live_indices())

    def test_a_present_change_field_is_parsed(self):
        result = self._indices({"bstp_nmix_prpr": "2,500.10", "bstp_nmix_prdy_ctrt": "-1.25"})
        assert result["^KS11"]["change_pct"] == -1.25

    def test_a_missing_change_field_reads_as_none(self):
        result = self._indices({"bstp_nmix_prpr": "2,500.10"})
        assert result["^KS11"] == {"price": 2500.10, "change_pct": None}
