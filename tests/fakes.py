class JsonResponse:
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
    def __init__(self, payload=None, *, raise_exc=None, method="get"):
        self._payload = payload
        self._raise_exc = raise_exc
        setattr(self, method, self._request)

    def _request(self, *a, **kw):
        return JsonResponse(self._payload, raise_exc=self._raise_exc)


class TextResponse:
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


class LoopCtx:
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


class FakeCommand:
    def __init__(self, name):
        self.name = name


class FakeFollowup:
    def __init__(self):
        self.messages = []

    async def send(self, content=None, **kwargs):
        self.messages.append(content)


class FakeResponse:
    def __init__(self):
        self.messages = []
        self.deferred = False

    def is_done(self):
        return self.deferred

    async def send_message(self, content=None, **kwargs):
        self.messages.append(content)

    async def defer(self, **kwargs):
        self.deferred = True


class FakeInteraction:
    def __init__(self, *, uid=1, guild=None, admin=False):
        self.guild = guild
        self.response = FakeResponse()
        self.followup = FakeFollowup()
        perms = type("_Perms", (), {"administrator": admin})()
        self.user = type("_User", (), {"id": uid, "guild_permissions": perms})()

    @property
    def messages(self):
        return self.response.messages + self.followup.messages
