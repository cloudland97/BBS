"""Tests for utils/log_redact.py — audit B-05 (URL-encoded secrets slipped past)."""

import logging

import utils.log_redact as lr


def _record(message: str) -> logging.LogRecord:
    return logging.LogRecord("t", logging.WARNING, __file__, 1, message, None, None)


def _fresh_filter(secrets):
    f = lr.SecretRedactingFilter()
    f._secrets = sorted(secrets, key=len, reverse=True)
    return f


class TestFilterMasksEncodedForm:
    def test_raw_secret_in_a_message_is_masked(self):
        f = _fresh_filter(lr._variants("s3cret+key/value="))
        record = _record("fetch failed: https://x/?key=s3cret+key/value=")
        f.filter(record)
        assert "s3cret+key" not in record.msg
        assert "<redacted>" in record.msg

    def test_url_encoded_secret_is_masked_too(self):
        """aiohttp stringifies request URLs percent-encoded, so the raw
        substring match walked straight past the key."""
        f = _fresh_filter(lr._variants("s3cret+key/value="))
        record = _record("fetch failed: https://x/?key=s3cret%2Bkey%2Fvalue%3D")
        f.filter(record)
        assert "s3cret%2Bkey" not in record.msg
        assert "<redacted>" in record.msg


class TestTracebackIsRedacted:
    """The filter rewrote only msg/args, so logger.exception wrote the secret
    inside the traceback (exc_text) and tg_notify formatted exc_info itself."""

    SECRET = "fake-secret-0123456789"

    def test_no_secret_in_any_handler_output(self, monkeypatch):
        import asyncio
        import io

        import utils.tg_notify as tg

        sent = []

        async def _capture(text, **_kw):
            sent.append(text)
            return True

        monkeypatch.setattr(tg, "_send", _capture)
        f = _fresh_filter(lr._variants(self.SECRET))
        stream = io.StringIO()
        stream_handler = logging.StreamHandler(stream)
        stream_handler.setFormatter(logging.Formatter("%(message)s"))
        tg_records = []
        tg_handler = logging.Handler()
        tg_handler.emit = tg_records.append
        logger = logging.getLogger("test_log_redact.traceback")
        logger.propagate = False
        for handler in (stream_handler, tg_handler):
            handler.addFilter(f)
            logger.addHandler(handler)
        try:
            try:
                raise RuntimeError(f"GET https://x/?key={self.SECRET} failed")
            except RuntimeError:
                logger.exception("fetch failed", stack_info=True)
        finally:
            logger.handlers.clear()
        asyncio.run(tg.TelegramLogHandler()._handle(tg_records[0]))

        output = stream.getvalue()
        assert "RuntimeError" in output and "<redacted>" in output
        assert self.SECRET not in output
        assert sent and self.SECRET not in sent[0]


class TestRegisterSecret:
    def setup_method(self):
        self._saved_pending = list(lr._pending_secrets)
        self._saved_filters = list(lr._installed_filters)
        lr._pending_secrets.clear()
        lr._installed_filters.clear()

    def teardown_method(self):
        lr._pending_secrets[:] = self._saved_pending
        lr._installed_filters[:] = self._saved_filters

    def test_a_secret_registered_before_install_is_masked(self):
        """bot.py's order: tg_notify registers the Telegram token, then install() runs."""
        lr.register_secret("token+with/chars=")
        handler = logging.NullHandler()
        lr.install(handler)
        record = _record("raw token+with/chars= url token%2Bwith%2Fchars%3D")
        handler.filter(record)
        assert record.getMessage() == "raw <redacted> url <redacted>"

    def test_an_installed_filter_picks_up_both_forms(self):
        f = _fresh_filter([])
        lr._installed_filters.append(f)
        lr.register_secret("token+with/chars=")
        assert "token+with/chars=" in f._secrets
        assert "token%2Bwith%2Fchars%3D" in f._secrets
