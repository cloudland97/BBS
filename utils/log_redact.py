import logging
from urllib.parse import quote

from yarl import URL

import config

_MIN_SECRET_LEN = 8


def _variants(value: str) -> list[str]:
    # aiohttp leaves "/", ":" and "@" among others unescaped, so ask its own URL class.
    in_query = URL.build(query={"k": value}).raw_query_string.removeprefix("k=")
    forms = [value, quote(value, safe=""), in_query]
    if "://" in value:
        # A secret that is a whole URL is logged the way yarl rewrites it ("%40" becomes "@").
        try:
            forms.append(str(URL(value)))
        except ValueError:
            pass
    return list(dict.fromkeys(forms))


def _known_secrets() -> list[str]:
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
    return sorted(set(out), key=len, reverse=True)


class SecretRedactingFilter(logging.Filter):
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
    redactor = SecretRedactingFilter()
    for value in _pending_secrets:
        if value not in redactor._secrets:
            redactor._secrets.append(value)
    redactor._secrets.sort(key=len, reverse=True)
    _installed_filters.append(redactor)
    for handler in handlers:
        handler.addFilter(redactor)


def redact(text: str) -> str:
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
    if not value or not isinstance(value, str) or len(value) < _MIN_SECRET_LEN:
        return
    for form in _variants(value):
        if form not in _pending_secrets:
            _pending_secrets.append(form)
        for redactor in _installed_filters:
            if form not in redactor._secrets:
                redactor._secrets.append(form)
                redactor._secrets.sort(key=len, reverse=True)
