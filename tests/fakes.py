"""Shared fake objects used across multiple test files.

Each class here replaces near-identical per-file copies (aiohttp session/response
stand-ins, loop-context stand-ins, Discord interaction stand-ins). Keep these
minimal: add a parameter only when an existing call site actually needs it,
rather than anticipating future needs.
"""


# ── aiohttp-style JSON session/response ─────────────────────────────────────


class JsonResponse:
    """Async-context-manager stand-in for an aiohttp response returning JSON."""

    def __init__(self, payload, *, status=200, raise_exc=None):
        self.status = status
        self._payload = payload
        self._raise_exc = raise_exc

    async def __aenter__(self):
        if self._raise_exc:
            raise self._raise_exc
        return self

    async def __aexit__(self, *exc):
        return False

    def raise_for_status(self):
        return None

    async def json(self, content_type=None):
        return self._payload


class JsonSession:
    """aiohttp ClientSession stand-in serving one scripted JSON payload.

    Only the requested HTTP verb is defined on the instance (matching what
    the per-file copies this replaces did), so a call through the wrong verb
    still fails loudly with AttributeError instead of silently succeeding.
    """

    def __init__(self, payload=None, *, raise_exc=None, method="get"):
        self._payload = payload
        self._raise_exc = raise_exc
        setattr(self, method, self._request)

    def _request(self, *a, **kw):
        return JsonResponse(self._payload, raise_exc=self._raise_exc)


# ── aiohttp-style text session/response ─────────────────────────────────────


class TextResponse:
    """Async-context-manager stand-in for an aiohttp response returning text."""

    def __init__(self, text, *, raise_exc=None):
        self._text = text
        self._raise_exc = raise_exc

    async def __aenter__(self):
        if self._raise_exc:
            raise self._raise_exc
        return self

    async def __aexit__(self, *exc):
        return False

    def raise_for_status(self):
        return None

    async def text(self):
        return self._text


class TextSession:
    """aiohttp ClientSession stand-in serving a scripted text body.

    Routes by the request's `tr_date` param when *by_date* is given (falling
    back to *default*); with no *by_date*, every call gets *default*.
    """

    def __init__(self, by_date=None, *, default=None, raise_exc=None):
        self.by_date = by_date or {}
        self.default = default
        self.raise_exc = raise_exc
        self.requested = []

    def get(self, url, params=None, **kwargs):
        date_str = (params or {}).get("tr_date")
        self.requested.append(date_str)
        if self.raise_exc:
            return TextResponse(None, raise_exc=self.raise_exc)
        return TextResponse(self.by_date.get(date_str, self.default))


# ── loops.context.LoopContext stand-in ───────────────────────────────────────


class LoopCtx:
    """Minimal stand-in for loops.context.LoopContext.

    with_presence: adds a no-op async update_presence(), for loops that call it.
    """

    def __init__(self, *, with_presence=False):
        self.sent = []
        self.bot = None
        if with_presence:
            self.update_presence = self._noop

    async def _noop(self):
        return None

    async def send_dms(self, uids, msg, label, source=None):
        self.sent.append((list(uids), msg, label))
        return len(uids)


# ── Discord interaction stand-ins ────────────────────────────────────────────


class FakeCommand:
    """Minimal discord.app_commands.AppCommand stand-in (just .name)."""

    def __init__(self, name):
        self.name = name


class FakeFollowup:
    def __init__(self):
        self.messages = []

    async def send(self, content=None, **kwargs):
        self.messages.append(content)


class FakeResponse:
    def __init__(self, *, with_defer=True):
        self.messages = []
        self.deferred = False
        self.defer_calls = 0
        if with_defer:
            self.defer = self._defer

    def is_done(self):
        return self.deferred

    async def send_message(self, content=None, **kwargs):
        self.messages.append(content)

    async def _defer(self, **kwargs):
        self.deferred = True
        self.defer_calls += 1


class FakeInteraction:
    """Minimal discord.Interaction stand-in with .response/.followup."""

    def __init__(self, *, uid=1, guild=None, admin=False, with_defer=True):
        self.guild = guild
        self.response = FakeResponse(with_defer=with_defer)
        self.followup = FakeFollowup()
        perms = type("_Perms", (), {"administrator": admin})()
        self.user = type("_User", (), {"id": uid, "guild_permissions": perms})()

    @property
    def messages(self):
        return self.response.messages + self.followup.messages
