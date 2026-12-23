"""Strip API keys out of log records before they are written anywhere.
Some providers take the key in the URL (data.go.kr serviceKey, ECOS path); aiohttp errors print it."""

import logging
from urllib.parse import quote

_MIN_SECRET_LEN = 8  # ignore short/blank config values so we never mask "1" or ""


def _variants(value: str) -> list[str]:
    """Forms a secret takes in a log line: aiohttp percent-encodes "+", "/" and "=" in URLs."""
    out = [value]
    encoded = quote(value, safe="")
    if encoded != value:
        out.append(encoded)
    return out


def _known_secrets() -> list[str]:
    """Collect the secret-ish config values that are worth masking."""
    import config

    names = (
        "TOKEN",
        "FOOTBALL_DATA_TOKEN",
        "BOK_API_KEY",
        "KIS_APP_KEY",
        "KIS_APP_SECRET",
        "AQICN_TOKEN",
        "KMA_KEY",
        "ASTRO_KEY",
        "PUBG_API_KEY",
        "SPURS_ICS_URL",
        "F1_ICS_URL",
    )
    out: list[str] = []
    for name in names:
        value = getattr(config, name, "") or ""
        if isinstance(value, str) and len(value) >= _MIN_SECRET_LEN:
            out.extend(_variants(value))
    # Longest first so a key that contains another as a prefix still masks fully.
    return sorted(set(out), key=len, reverse=True)


class SecretRedactingFilter(logging.Filter):
    """Replace known secret values in the rendered message with a marker."""

    def __init__(self) -> None:
        super().__init__()
        self._secrets = _known_secrets()

    def filter(self, record: logging.LogRecord) -> bool:
        if not self._secrets:
            return True
        # Formatters reuse a preset exc_text, so rendering the traceback here and
        # scrubbing it keeps the secret out of every handler's output.
        if record.exc_info and not record.exc_text:
            try:
                record.exc_text = _EXC_FORMATTER.formatException(record.exc_info)
            except Exception:  # noqa: S110 - logging from inside a log filter would recurse
                pass
        if record.exc_text:
            record.exc_text = _scrub(record.exc_text, self._secrets)
        if record.stack_info:
            record.stack_info = _scrub(record.stack_info, self._secrets)
        try:
            message = record.getMessage()
        except Exception:
            return True
        if not any(secret in message for secret in self._secrets):
            return True
        # Render once here; args are consumed so downstream formatting is a no-op.
        record.msg = _scrub(message, self._secrets)
        record.args = ()
        return True


_EXC_FORMATTER = logging.Formatter()


def _scrub(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        text = text.replace(secret, "<redacted>")
    return text


_installed_filters: list[SecretRedactingFilter] = []
# Extra secrets registered before install(), seeded into every filter at install so import order
# does not matter (tg_notify registers its token before install()).
_pending_secrets: list[str] = []


def install(*handlers: logging.Handler) -> None:
    """Attach the filter to the given handlers (call once, at startup)."""
    redactor = SecretRedactingFilter()
    for value in _pending_secrets:
        if value not in redactor._secrets:
            redactor._secrets.append(value)
    redactor._secrets.sort(key=len, reverse=True)
    _installed_filters.append(redactor)
    for handler in handlers:
        handler.addFilter(redactor)


def redact(text: str) -> str:
    """Mask known secrets in text that bypasses logging (e.g. a Telegram message)."""
    if not text:
        return text
    if _installed_filters:
        secrets = _installed_filters[0]._secrets
    else:
        try:
            secrets = _known_secrets()
        except Exception:
            secrets = []
        secrets = sorted(set(secrets) | set(_pending_secrets), key=len, reverse=True)
    return _scrub(text, secrets)


def register_secret(value: str | None) -> None:
    """Register an extra secret (e.g. one loaded outside config.py) to be masked like config secrets.

    Reaches installed filters and later ones via _pending_secrets; None/short values are ignored."""
    if not value or not isinstance(value, str) or len(value) < _MIN_SECRET_LEN:
        return
    for form in _variants(value):
        if form not in _pending_secrets:
            _pending_secrets.append(form)
        for redactor in _installed_filters:
            if form not in redactor._secrets:
                redactor._secrets.append(form)
                # Longest first so a value that contains another as a prefix still masks fully.
                redactor._secrets.sort(key=len, reverse=True)
