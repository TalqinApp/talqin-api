"""The production API (core.talqin.app): the Quran's text and sounds, and the streaming model's files. The devices
follow the reciter themselves; only a recitation that checks mistakes comes here, and is relayed to the judge
(talqin.api, on a GPU) through the line (judge.py, line.py). No big model, no PyTorch.

Run:  uvicorn talqin.core.app:app   (deploy/README.md; the data from `python -m talqin.core.export`)

  GET /v1/config                          what the apps need to know: the website, the oldest app version still served
  GET /v1/riwayat                         the riwayat here: names, streaming model, whether mistakes can be checked
                                          (for apps from TALQIN_CHECK_APP on, header X-Talqin-App, while a judge answers;
                                          "mistakes_soon": closed for now, TALQIN_MISTAKES=soon, judge.py)
  GET /v1/riwayat/{id}                    one of them
  GET /v1/riwayat/{id}/quran              the text to show
  GET /v1/riwayat/{id}/sounds             the Quran as sounds, for following
  GET /v1/files/stream/{version}/{name}   the streaming model's files (an address never changes: cached for good)
  WS  /v1/riwayat/{id}/recite             a recitation to check, relayed to the judge (docs/protocol.md)
  .../v1/me/...                           each signed-in reader's progress (accounts.py) and shared recordings
  GET /v1/email-domains                   the email providers an email-and-password account may use (email_rules.py)
  .../v1/staff/...                        for the dashboard: what changed, the recordings' audio (recordings.py)
  PUT /v1/devices/{id}                    each device's following and speed, for statistics (devices.py)
  GET /v1/me/plan                         everything is open and free; the reader's checking minutes today (plans.py)
  .../v1/me/mistakes...                   the saved mistakes: as text, history, statistics (mistakes.py)
  .../v1/staff/readers...                 the staff's tools for a reader's checking minutes (staff.py)
  POST /v1/me/reports                     a word the reader thinks was judged wrong, with its sound (reports.py)
"""
import asyncio
import json
import os
import re
from contextlib import asynccontextmanager

import psycopg

from fastapi import FastAPI, Header, HTTPException, Request, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from .. import config
from ..riwayat import served
from ..stream import StreamModel
from ..web import AUDIO, allowed, packed, send_packed
from . import accounts, devices, email_rules, home, judge, limits, mistakes, plans, recordings, reports, staff, tafsir

# Where the model is public (Hugging Face), the same files: downloads past the limit are sent there (limits.Downloads)
MODEL_URL = os.environ.get("STREAM_MODEL_URL", "").rstrip("/")
FILES = "/v1/files/"  # the streaming model's files: never compressed, cached for good
WEBSITE = os.environ.get("TALQIN_WEBSITE", "https://talqin.app")
MIN_APP = os.environ.get("TALQIN_MIN_APP", "0.2.0")  # older apps are asked to update
DOCS = os.environ.get("TALQIN_DOCS") == "1"  # FastAPI's pages of the API (/docs): only where asked, never in production
MB = limits.MB
BODIES = [  # the biggest request each takes; others: 2 MB (limits.py)
    ("PUT", re.compile(r"^/v1/(me|devices/[^/]+)/recordings/[^/]+$"), recordings.MAX_BYTES + 2 * MB),
    ("POST", re.compile(r"^/v1/me/reports$"), reports.MAX_AUDIO + 2 * MB),
    ("PUT", re.compile(r"^/v1/me/docs/[^/]+$"), accounts.MAX_DOC + MB),
    ("POST", re.compile(r"^/v1/me/sessions$"), 4 * MB),
]


class Core:
    """Everything loaded once for one riwayah: its text, its sounds, the streaming model."""

    def __init__(self, riwayah):
        self.riwayah = riwayah
        folder = config.DATA / riwayah.id / "core"
        quran = json.load(open(folder / "quran.json", encoding="utf-8"))
        data = json.load(open(folder / "sounds.json", encoding="utf-8"))
        self.stream = StreamModel(riwayah.stream_dir(), set(data["chars"]))
        self.version = data["version"]
        self.answers = {"quran": packed(quran), "sounds": packed(data)}

    def info(self, mistakes=False):
        r = self.riwayah
        # "model": the judging model, none here (apps from before "mistakes" expect the field)
        return {"id": r.id, "name": r.name, "short": r.short, "model": {"name": "", "device": "", "int8": False},
                "mistakes": mistakes, "mistakes_soon": judge.soon(), "stream": self.stream.info(), "audio": AUDIO}


cores = {}  # riwayah id -> Core, the default riwayah first


def core(rid):
    if rid not in cores:
        raise HTTPException(404, f"no riwayah {rid!r} here")
    return cores[rid]


@asynccontextmanager
async def lifespan(app):
    for r in served():
        c = cores[r.id] = Core(r)
        print(f"ready: {r.id}, streaming model {c.stream.name}, sounds {c.version}", flush=True)
    accounts.open_db()
    print(f"accounts: {'kept' if accounts.pool else 'not kept (no TALQIN_DATABASE)'}", flush=True)
    yield
    accounts.close_db()


class Gzip(GZipMiddleware):
    """Compresses answers, but not the model: it hardly shrinks (8-bit weights) and is 25 MB to compress."""

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith(FILES):
            return await self.app(scope, receive, send)
        await super().__call__(scope, receive, send)


def create_app():
    app = FastAPI(title="Talqin API", version="1.0", lifespan=lifespan,
                  description="Quran recitation: follow it and find the ayah. Messages: docs/protocol.md.",
                  docs_url="/docs" if DOCS else None, redoc_url="/redoc" if DOCS else None,
                  openapi_url="/openapi.json" if DOCS else None)
    app.add_middleware(Gzip, minimum_size=1000)
    app.add_middleware(CORSMiddleware, allow_origins=["*"] if "*" in config.ORIGINS else config.ORIGINS,
                       allow_methods=["GET", "POST", "PUT", "DELETE"], allow_headers=["*"])
    app.include_router(accounts.router)
    app.include_router(email_rules.router)
    app.include_router(recordings.router)
    app.include_router(home.router)
    app.include_router(devices.router)
    app.include_router(plans.router)
    app.include_router(mistakes.router)
    app.include_router(staff.router)
    app.include_router(reports.router)
    app.include_router(tafsir.router)

    @app.middleware("http")
    async def caching(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith(FILES) and response.status_code == 200:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"  # a file is what its type says, never a page
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.scheme == "https":
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    @app.exception_handler(psycopg.DataError)
    async def not_kept(request, exc):
        # data the database has no place for (a character or a number it cannot keep): the sender's mistake (422),
        # not the server's (500, with its traceback in the log at each try)
        print(json.dumps({"refused": request.url.path, "why": str(exc)[:200]}), flush=True)
        return JSONResponse({"detail": "not something the server can keep"}, status_code=422)

    app.add_middleware(limits.BodyLimit, rules=BODIES)  # before anything reads the body
    app.add_middleware(limits.Rate)  # an address asking too fast is answered before anything else
    app.add_middleware(limits.StaffOnly)  # the outermost: the staff's routes are not there for other addresses

    @app.get("/v1/config")
    def app_config():
        return {"website": WEBSITE, "min_app": MIN_APP}

    @app.get("/v1/riwayat")
    def riwayat(x_talqin_app: str = Header(default="")):
        mistakes = judge.can_check(x_talqin_app)
        return [c.info(mistakes) for c in cores.values()]

    @app.get("/v1/riwayat/{rid}")
    def riwayah(rid: str, x_talqin_app: str = Header(default="")):
        return core(rid).info(judge.can_check(x_talqin_app))

    @app.get("/v1/riwayat/{rid}/quran")
    def quran(rid: str, request: Request):
        return send_packed(request, core(rid).answers["quran"])

    @app.get("/v1/riwayat/{rid}/sounds")
    def sounds(rid: str, request: Request):
        return send_packed(request, core(rid).answers["sounds"])

    downloads = limits.Downloads()  # this worker's, in the last hour

    @app.get("/v1/files/stream/{version}/{name}")
    def stream_file(version: str, name: str, request: Request):
        for c in cores.values():
            path = c.stream.file(version, name)
            if path is not None:
                if name.endswith(".onnx") and not downloads.take(limits.address(request.headers, request.client)):
                    if MODEL_URL:
                        return RedirectResponse(f"{MODEL_URL}/{name}", 302)
                    raise HTTPException(429, "too many downloads: later")
                return FileResponse(path, media_type="application/octet-stream" if name.endswith(".onnx") else "text/plain")
        raise HTTPException(404)

    @app.get("/health")
    def health():
        return {"ok": True}

    sockets = limits.Sockets()  # this worker's recitations open now

    @app.websocket("/v1/riwayat/{rid}/recite")
    async def recite(socket: WebSocket, rid: str):
        if rid not in cores or not allowed(socket):
            await socket.close(code=1008)
            return
        addr = limits.address(socket.headers, socket.client)
        if not sockets.take(addr):
            await socket.close(code=1013)  # too many at once (from this address, or here): later
            return
        try:
            await socket.accept()
            lock = asyncio.Lock()

            async def say_text(text):
                async with lock:
                    await socket.send_text(text)

            async def say(msg):
                await say_text(json.dumps(msg, ensure_ascii=False))

            # an app's control messages: its place a few times a second at most (30 a second after 200 at once)
            await route(socket, say, judge.Relay(rid, say, say_text), limits.Pace(),
                        texts=limits.Pace(rate=30, burst=200))
        finally:
            sockets.give_back(addr)

    return app


MAX_TEXT = 64 * 1024  # a control message's size (the start message carries the sign-in: about 2 KB)


async def route(socket, say, relay, pace=None, texts=None):
    """The app's messages, to the judge (relay) while it checks a recitation. One that is not to be checked is not
    followed here (the devices follow by themselves): said ("device-only"), and so is checking closed or not for this
    app ("mistakes-unavailable"). What comes with no recitation going on is let go, and so is a message that is not a
    JSON object. Audio faster than pace allows ends the connection (1008), and so do control messages bigger than
    MAX_TEXT, or more of them than texts allows (a Pace counting messages)."""
    int16 = False
    try:
        while True:
            msg = await socket.receive()
            if msg["type"] == "websocket.disconnect":
                break
            if msg.get("bytes") is not None:
                if pace is not None and not pace.take(len(msg["bytes"]) / (2 if int16 else 4) / 16000):
                    await socket.close(code=1008)
                    break
                if relay.on:
                    await relay.audio(msg["bytes"])
            elif msg.get("text"):
                if len(msg["text"]) > MAX_TEXT or (texts is not None and not texts.take(1)):
                    await socket.close(code=1008)  # no app sends such messages: each is read and kept here
                    break
                try:
                    control = json.loads(msg["text"])
                except ValueError:
                    continue
                if not isinstance(control, dict):
                    continue
                if control.get("type") == "start":
                    await relay.end()  # a new recitation: a checking one before it is over
                    int16 = control.get("audio") == "int16"  # missing: float32, as apps sent before
                    if not control.get("check"):
                        await say({"type": "error", "message": "device-only"})
                    elif await relay.begin(control) == "no":
                        await say({"type": "error", "message": "mistakes-unavailable"})
                elif relay.on:
                    await relay.control(control)
    finally:
        await relay.end()


app = create_app()
