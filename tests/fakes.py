from datetime import datetime


class HttpResponse:
    def __init__(self, body=None, *, status=200):
        self.status = status
        self._body = body

    async def __aenter__(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self

    async def __aexit__(self, *exc):
        return False

    def raise_for_status(self):
        return None

    async def json(self, content_type=None):
        assert not isinstance(self._body, str), "the code read a text body as JSON"
        return self._body

    async def text(self):
        assert isinstance(self._body, str), "the code read a JSON body as text"
        return self._body


class HttpSession:
    def __init__(self, respond, *, method="get"):
        self._respond = respond if callable(respond) else lambda _url, **_kw: respond
        self.calls = []
        setattr(self, method, self._request)

    def _request(self, url, **kwargs):
        self.calls.append((url, kwargs))
        body = self._respond(url, **kwargs)
        return body if isinstance(body, HttpResponse) else HttpResponse(body)


class LoopCtx:
    def __init__(self):
        self.sent = []
        self.bot = None

    async def update_presence(self):
        return None

    async def send_dms(self, uids, msg, label, source=None):
        self.sent.append((list(uids), msg, label))
        return len(uids)


class FakeFollowup:
    async def send(self, content=None, **kwargs):
        return None


class FakeResponse:
    def __init__(self):
        self.deferred = False

    def is_done(self):
        return self.deferred

    async def send_message(self, content=None, **kwargs):
        return None

    async def defer(self, **kwargs):
        self.deferred = True


class FakeInteraction:
    def __init__(self, *, uid=1, guild=None, admin=False):
        self.guild = guild
        self.response = FakeResponse()
        self.followup = FakeFollowup()
        perms = type("_Perms", (), {"administrator": admin})()
        self.user = type("_User", (), {"id": uid, "guild_permissions": perms})()


def frozen_datetime(moment):
    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz) if tz else moment

    return _Frozen
