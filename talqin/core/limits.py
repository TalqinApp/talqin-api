"""Limits that keep one client from taking the server from the others: the size of a request (refused before it is
read), recitations open at once (per worker, and from one internet address), audio sent faster than it is recited,
and the free disk space left before a file is kept.

Settings: TALQIN_MAX_SOCKETS (60 recitations open at once in a worker), TALQIN_MAX_SOCKETS_ADDRESS (10 from one
address, in a worker), MIN_FREE_GB (5: below it, no new recording, report or clip is kept).
"""
import os
import shutil
import time
from pathlib import Path

from fastapi import HTTPException

MB = 1 << 20
MAX_SOCKETS = int(os.environ.get("TALQIN_MAX_SOCKETS", "60"))
MAX_SOCKETS_ADDRESS = int(os.environ.get("TALQIN_MAX_SOCKETS_ADDRESS", "10"))
MIN_FREE = float(os.environ.get("MIN_FREE_GB", "5")) * 1e9


def address(headers, client):
    """The client's internet address: nginx's X-Real-IP (nginx writes it over the client's own, and core listens only
    to nginx). Not X-Forwarded-For's first address, which the client can write."""
    return headers.get("x-real-ip") or (client.host if client else "")


class BodyLimit:
    """Requests bigger than their path's limit are refused (413): before they are read when they say their length,
    else as soon as they go over. rules: [(method, compiled pattern of the path, bytes)]; others: default."""

    def __init__(self, app, rules=(), default=2 * MB):
        self.app, self.rules, self.default = app, rules, default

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


async def refuse(send, status, body):
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                            (b"connection", b"close")]})
    await send({"type": "http.response.body", "body": body})


class Sockets:
    """The recitations (WebSockets) open at once in this worker: at most [most], and [per_address] from one address."""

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
