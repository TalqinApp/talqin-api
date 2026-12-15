"""Limits that keep one client from taking the server from the others: the size of a request (refused before it is
read), requests a second from one internet address, recitations open at once (per worker, and from one address),
audio sent faster than it is recited, recordings sent at once, downloads of the model, and the free disk space left
before a file is kept. And the staff's routes, only for the addresses they are used from.

Settings: TALQIN_MAX_SOCKETS (60 recitations open at once in a worker), TALQIN_MAX_SOCKETS_ADDRESS (10 from one
address, in a worker), TALQIN_RATE (50 requests a second from one address, in a worker) and TALQIN_RATE_BURST (600 at
once before that), TALQIN_MAX_UPLOADS (16 recordings coming in at once in a worker) and TALQIN_MAX_UPLOADS_ADDRESS (6
from one address, in a worker), TALQIN_MAX_DOWNLOADS (40 downloads of the model in an hour, in a worker) and
TALQIN_MAX_DOWNLOADS_ADDRESS (5 to one address), TALQIN_STAFF_FROM (the addresses the staff's routes answer, separated
by commas; none: any, with the key), MIN_FREE_GB (5: below it, no new recording, report or clip is kept).
"""
import os
import shutil
import time
from pathlib import Path

from fastapi import HTTPException

MB = 1 << 20
RATE = float(os.environ.get("TALQIN_RATE", "50"))  # requests a second from one address, in a worker...
RATE_BURST = float(os.environ.get("TALQIN_RATE_BURST", "600"))  # ...after this many at once
MAX_SOCKETS = int(os.environ.get("TALQIN_MAX_SOCKETS", "60"))
MAX_SOCKETS_ADDRESS = int(os.environ.get("TALQIN_MAX_SOCKETS_ADDRESS", "10"))
MAX_UPLOADS = int(os.environ.get("TALQIN_MAX_UPLOADS", "16"))
MAX_UPLOADS_ADDRESS = int(os.environ.get("TALQIN_MAX_UPLOADS_ADDRESS", "6"))
MAX_DOWNLOADS = int(os.environ.get("TALQIN_MAX_DOWNLOADS", "40"))
MAX_DOWNLOADS_ADDRESS = int(os.environ.get("TALQIN_MAX_DOWNLOADS_ADDRESS", "5"))
STAFF_FROM = {a.strip() for a in os.environ.get("TALQIN_STAFF_FROM", "").split(",") if a.strip()}
BIG = 10 * MB  # a path that takes more than this takes recordings: so many at once (Uploads)
MIN_FREE = float(os.environ.get("MIN_FREE_GB", "5")) * 1e9


def address(headers, client):
    """The client's internet address: nginx's X-Real-IP (nginx writes it over the client's own, and core listens only
    to nginx). Not X-Forwarded-For's first address, which the client can write."""
    return headers.get("x-real-ip") or (client.host if client else "")


def address_of(scope):
    """The same, from a request not read yet."""
    real = dict(scope.get("headers") or []).get(b"x-real-ip")
    return real.decode("latin-1") if real else (scope.get("client") or ("",))[0]


class BodyLimit:
    """Requests bigger than their path's limit are refused (413): before they are read when they say their length,
    else as soon as they go over. rules: [(method, compiled pattern of the path, bytes)]; others: default. And only so
    many big ones (recordings) at once: more are told to come later (503, the app sends them again), before they are read."""

    def __init__(self, app, rules=(), default=2 * MB, uploads=None):
        self.app, self.rules, self.default = app, rules, default
        self.uploads = uploads or Sockets(MAX_UPLOADS, MAX_UPLOADS_ADDRESS)

    def limit(self, method, path):
        for m, pattern, n in self.rules:
            if m == method and pattern.match(path):
                return n
        return self.default

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        most = self.limit(scope["method"], scope["path"])
        length = dict(scope.get("headers") or []).get(b"content-length")
        if length is not None:
            try:
                too_big = int(length) > most
            except ValueError:
                too_big = True
            if too_big:
                return await refuse(send, 413, b'{"detail":"too big"}')
        if most <= BIG:
            return await self.counted(scope, receive, send, most)
        addr = address_of(scope)
        if not self.uploads.take(addr):
            return await refuse(send, 503, b'{"detail":"busy: later"}')
        try:
            await self.counted(scope, receive, send, most)
        finally:
            self.uploads.give_back(addr)

    async def counted(self, scope, receive, send, most):
        seen, over, started = 0, False, False

        async def counted():  # past the limit: for the app, the client went away; the answer is ours (413)
            nonlocal seen, over
            if over:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > most:
                    over = True
                    return {"type": "http.disconnect"}
            return message

        async def answer(message):
            nonlocal started
            if over:
                return  # the app's own answer to a request cut short
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, counted, answer)
        except Exception:
            if not over:
                raise
        if over and not started:
            await refuse(send, 413, b'{"detail":"too big"}')


class Rate:
    """Requests (and recitations opened) from one internet address: at most [rate] a second after [burst] at once,
    in this worker; more are refused (429; a recitation: closed, 1013). An app makes a dozen as it opens and a few a
    minute after; many readers may share an address (a mobile network), so the limit is far above one app's use: it
    only keeps one source from taking the whole server. Not the staff's routes (they need the staff's key) nor
    /health."""

    def __init__(self, app, rate=None, burst=None, clock=time.monotonic):
        self.app, self.clock = app, clock
        self.rate = RATE if rate is None else rate
        self.burst = RATE_BURST if burst is None else burst
        self.buckets = {}  # address -> [requests it may still make now, when that was counted]

    def allow(self, addr):
        now = self.clock()
        b = self.buckets.get(addr)
        if b is None:
            if len(self.buckets) > 20_000:  # let go of the addresses quiet long enough to have their full allowance
                quiet = self.burst / self.rate
                for a in [a for a, (_, t) in self.buckets.items() if now - t >= quiet]:
                    del self.buckets[a]
            b = self.buckets[addr] = [self.burst, now]
        b[0] = min(self.burst, b[0] + (now - b[1]) * self.rate)
        b[1] = now
        if b[0] < 1:
            return False
        b[0] -= 1
        return True

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] not in ("http", "websocket") or path.startswith("/v1/staff/") or path == "/health":
            return await self.app(scope, receive, send)
        if self.allow(address_of(scope)):
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            await receive()  # its websocket.connect
            await send({"type": "websocket.close", "code": 1013})
            return
        await refuse(send, 429, b'{"detail":"too many requests: slower"}')


class StaffOnly:
    """The staff's routes answer only these addresses (TALQIN_STAFF_FROM: where the dashboard runs); to any other they
    are not there (404), whatever key it has: a key that leaked opens nothing from elsewhere."""

    def __init__(self, app, addresses=None):
        self.app, self.addresses = app, STAFF_FROM if addresses is None else addresses

    async def __call__(self, scope, receive, send):
        if (self.addresses and scope["type"] == "http" and scope["path"].startswith("/v1/staff")
                and address_of(scope) not in self.addresses):
            return await refuse(send, 404, b'{"detail":"Not Found"}')
        await self.app(scope, receive, send)


class Downloads:
    """The model's downloads in the last hour, in this worker: at most [most], and [per_address] to one address. The
    apps take it from Hugging Face and come here only when they cannot: more than that is sent there (app.py)."""

    def __init__(self, most=None, per_address=None, clock=time.monotonic):
        self.most = MAX_DOWNLOADS if most is None else most
        self.per_address = MAX_DOWNLOADS_ADDRESS if per_address is None else per_address
        self.clock, self.given = clock, []  # [(when, address)], the oldest first

    def take(self, addr):
        now = self.clock()
        self.given = [(t, a) for t, a in self.given if now - t < 3600]
        if len(self.given) >= self.most or sum(a == addr for _, a in self.given) >= self.per_address:
            return False
        self.given.append((now, addr))
        return True


async def refuse(send, status, body):
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                            (b"connection", b"close")]})
    await send({"type": "http.response.body", "body": body})


class Sockets:
    """The recitations (WebSockets) open at once in this worker: at most [most], and [per_address] from one address.
    The recordings coming in are counted the same way (BodyLimit)."""

    def __init__(self, most=None, per_address=None):
        self.most = MAX_SOCKETS if most is None else most
        self.per_address = MAX_SOCKETS_ADDRESS if per_address is None else per_address
        self.n, self.by_address = 0, {}

    def take(self, addr):
        if self.n >= self.most or self.by_address.get(addr, 0) >= self.per_address:
            return False
        self.n += 1
        self.by_address[addr] = self.by_address.get(addr, 0) + 1
        return True

    def give_back(self, addr):
        self.n = max(0, self.n - 1)
        left = self.by_address.get(addr, 0) - 1
        if left > 0:
            self.by_address[addr] = left
        else:
            self.by_address.pop(addr, None)


class Pace:
    """Audio at most [rate] times as fast as it is recited, after [burst] seconds at once (what waited while the
    network was slow): an app sends what it hears as it hears it; more is a client that floods the server."""

    def __init__(self, rate=1.5, burst=30.0, clock=time.monotonic):
        self.rate, self.burst, self.clock = rate, burst, clock
        self.allowance, self.t = burst, clock()

    def take(self, seconds):
        now = self.clock()
        self.allowance = min(self.burst, self.allowance + (now - self.t) * self.rate)
        self.t = now
        if seconds > self.allowance:
            return False
        self.allowance -= seconds
        return True


def disk_ok(path):
    """Is there room to keep a file under [path] (MIN_FREE_GB free on its disk)?"""
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    try:
        return shutil.disk_usage(p).free >= MIN_FREE
    except OSError:
        return True


def need_room(path):
    if not disk_ok(path):
        raise HTTPException(503, "no room on the server now: later")
