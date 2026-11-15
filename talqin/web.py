"""What both servers' addresses share (talqin.api, the judge, and talqin.core): answers packed once, which web pages
may open a recitation, and a recitation's messages read from its WebSocket."""
import gzip
import hashlib
import json
from urllib.parse import urlsplit

import numpy as np
from fastapi import HTTPException
from fastapi.responses import Response

from . import config


def packed(data):
    """A JSON answer that never changes while the server runs: (body, gzipped body, ETag), compressed once (the Quran's
    2.6 MB took 0.4 s to compress on every page load), with a tag so that a client which has it gets "not modified"."""
    body = json.dumps(data, ensure_ascii=False).encode()
    return body, gzip.compress(body, 9), f'"{hashlib.sha1(body).hexdigest()[:16]}"'


def send_packed(request, answer):
    if answer is None:
        raise HTTPException(404)
    body, gz, tag = answer
    headers = {"ETag": tag, "Vary": "Accept-Encoding"}
    if tag in request.headers.get("if-none-match", ""):
        return Response(status_code=304, headers=headers)
    if "gzip" in request.headers.get("accept-encoding", ""):
        return Response(gz, media_type="application/json", headers={**headers, "Content-Encoding": "gzip"})
    return Response(body, media_type="application/json", headers=headers)


class OnlyFrom:
    """Only these addresses are answered (the judge: core through the tunnel, and its own computer): anyone else who
    can reach its address (the home network) gets 403, or a WebSocket closed before it opens."""

    def __init__(self, app, allow):
        self.app, self.allow = app, set(allow)

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket") or (scope.get("client") or ("",))[0] in self.allow:
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            await receive()  # its websocket.connect
            await send({"type": "websocket.close", "code": 1008})
            return
        body = b'{"detail":"not here"}'
        await send({"type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


def allowed(socket):
    """May this WebSocket recite here? Browsers do not apply CORS to WebSockets but say which page opened them: a page
    at the API's own address (behind the same proxy), or one in TALQIN_ORIGINS. A client that is no web page (an app,
    a script) says nothing."""
    origin = socket.headers.get("origin")
    if not origin or "*" in config.ORIGINS:
        return True
    return urlsplit(origin).netloc == socket.headers.get("host") or origin.rstrip("/") in config.ORIGINS


# The audio formats a recitation's binary frames may come in (RiwayahInfo's "audio"): 16 kHz mono, float32 (the
# default), or 16-bit little-endian PCM when the start message says "audio": "int16" (half the traffic).
AUDIO = ["float32", "int16"]


def pcm(frame, int16):
    """A binary frame's audio as float32: 16-bit PCM read as int16 / 32768, else float32 as it is. The same samples
    either way (a 16-bit microphone's int16 / 32768 is exact in float32), so the same verdicts."""
    if int16:
        return np.frombuffer(frame, "<i2", len(frame) // 2).astype(np.float32) / 32768
    return np.frombuffer(frame, "<f4", len(frame) // 4).copy()


async def feed(socket, inbox):
    """A recitation's messages, from its WebSocket into its session's [inbox] until the client goes: ("control", the
    message) for text, ("audio", float32 samples) for binary frames (in the format the last start message asked for),
    then ("close", None)."""
    int16 = False
    try:
        while True:
            msg = await socket.receive()
            if msg["type"] == "websocket.disconnect":
                break
            if msg.get("bytes") is not None:
                inbox.put(("audio", pcm(msg["bytes"], int16)))
            elif msg.get("text"):
                control = json.loads(msg["text"])
                if control.get("type") == "start":
                    int16 = control.get("audio") == "int16"  # missing: float32, as apps sent before
                inbox.put(("control", control))
    finally:
        inbox.put(("close", None))
