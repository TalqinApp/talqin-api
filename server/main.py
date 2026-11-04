"""The web server: serves the page, the Quran text, and one WebSocket per recitation.

Run:  ./run.sh   then open http://localhost:8000
WebSocket /api/ws: the page sends {"type": "start", "source": "mic"|"file", "word": first word or null,
"check": false to follow the place only, without verdicts, "tracker": "device" when the page follows the reciter
on the device itself}, then 16 kHz float32 audio as binary frames, then {"type": "stop"};
{"type": "seek", "word": w} moves the place. With "tracker": "device" the page also sends {"type": "place", "t": s,
"w0": w, "w1": w, "found": true|absent} (where the device heard the reciter), and {"type": "tracker", "device":
false} if the device falls behind (the server moves the marker again).
The server answers with "interim" (where the reciter is now) and "piece" (verdicts) messages: see session.py.

The device's model: /api/info says which one ("stream", or null without one), /api/stream/<version>/<file> serves
its files (cached for good: a new model has a new version), /api/sounds the Quran as sounds (stream.py).
"""
import asyncio
import gzip
import hashlib
import json
import threading
from contextlib import asynccontextmanager

import numpy as np
from fastapi import FastAPI, Request, WebSocket
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from .quran import ROOT
from .session import Engine, Session

state = {}


def packed(data):
    """A JSON answer that never changes while the server runs: (body, gzipped body, ETag), compressed once."""
    body = json.dumps(data, ensure_ascii=False).encode()
    return body, gzip.compress(body, 9), f'"{hashlib.sha1(body).hexdigest()[:16]}"'


def send_packed(request, answer):
    body, gz, tag = answer
    headers = {"ETag": tag, "Vary": "Accept-Encoding"}
    if tag in request.headers.get("if-none-match", ""):
        return Response(status_code=304, headers=headers)
    if "gzip" in request.headers.get("accept-encoding", ""):
        return Response(gz, media_type="application/json", headers={**headers, "Content-Encoding": "gzip"})
    return Response(body, media_type="application/json", headers=headers)


@asynccontextmanager
async def lifespan(app):
    state["engine"] = engine = Engine()
    # The same 2.6 MB every time: compressed once here (compressing it took 0.4 s on every page load), with a tag
    # so that a browser which has it already gets "not modified" instead of the 0.5 MB again.
    state["quran"] = packed(engine.quran.display())
    state["sounds"] = packed(engine.sounds) if engine.sounds else None  # 0.2 MB gzipped, for the device's search
    int8 = " (int8)" if engine.ear.int8 else ""
    print(f"ready: model {engine.ear.name} on {engine.ear.device}{int8} -> http://localhost:8000", flush=True)
    yield


class Gzip(GZipMiddleware):
    """Compresses answers, but not the device's model: it hardly shrinks (8-bit weights) and is 25 MB to compress."""

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith("/api/stream/"):
            return await self.app(scope, receive, send)
        await super().__call__(scope, receive, send)


app = FastAPI(lifespan=lifespan)
app.add_middleware(Gzip, minimum_size=1000)


@app.middleware("http")
async def fresh_page(request, call_next):
    """Browsers re-check the page on every visit, so a rebuilt page shows at once; its scripts and styles get new
    names when they change (web/dist/assets), so those are kept as they are."""
    response = await call_next(request)
    if request.url.path.startswith(("/assets/", "/api/stream/")) and response.status_code == 200:
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    else:
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/api/quran")
def quran(request: Request):
    return send_packed(request, state["quran"])


@app.get("/api/sounds")
def sounds(request: Request):
    if not state["sounds"]:
        return Response(status_code=404)
    return send_packed(request, state["sounds"])


@app.get("/api/stream/{version}/{name}")
def stream_file(version: str, name: str):
    model = state["engine"].stream
    path = model.file(version, name) if model else None
    if path is None:
        return Response(status_code=404)
    return FileResponse(path, media_type="application/octet-stream" if name.endswith(".onnx") else "text/plain")


@app.get("/api/info")
def info():
    engine = state["engine"]
    ear, stream = engine.ear, engine.stream
    return {"model": ear.name, "device": ear.device, "int8": ear.int8, "stream": stream.info() if stream else None}


@app.websocket("/api/ws")
async def recite(socket: WebSocket):
    await socket.accept()
    loop = asyncio.get_running_loop()

    def send(msg):  # from the session's thread
        try:
            asyncio.run_coroutine_threadsafe(socket.send_json(msg), loop).result(timeout=10)
        except Exception:  # the page was closed
            pass

    session = Session(state["engine"], send)
    threading.Thread(target=session.run, daemon=True).start()
    try:
        while True:
            msg = await socket.receive()
            if msg["type"] == "websocket.disconnect":
                break
            if msg.get("bytes") is not None:
                session.inbox.put(("audio", np.frombuffer(msg["bytes"], np.float32).copy()))
            elif msg.get("text"):
                session.inbox.put(("control", json.loads(msg["text"])))
    finally:
        session.inbox.put(("close", None))


app.mount("/", StaticFiles(directory=ROOT / "web" / "dist", html=True, check_dir=False), name="web")
