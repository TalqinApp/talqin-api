"""The production API (core.talqin.app): the Quran's text and sounds, the streaming model's files, and recitations
followed here with the small model for the devices that cannot run it. No big model, no PyTorch: a recitation that
checks mistakes is relayed to the judge (talqin.api, on a GPU) through the line (judge.py, line.py).

Run:  uvicorn talqin.core.app:app   (deploy/README.md; the data from `python -m talqin.core.export`)

  GET /v1/config                          what the apps need to know: the website, the oldest app version still served
  GET /v1/riwayat                         the riwayat here: names, streaming model, whether mistakes can be checked
                                          (for apps from TALQIN_CHECK_APP on, header X-Talqin-App, while a judge answers;
                                          "mistakes_soon": closed for now, TALQIN_MISTAKES=soon, judge.py)
  GET /v1/riwayat/{id}                    one of them
  GET /v1/riwayat/{id}/quran              the text to show
  GET /v1/riwayat/{id}/sounds             the Quran as sounds, for following
  GET /v1/files/stream/{version}/{name}   the streaming model's files (an address never changes: cached for good)
  WS  /v1/riwayat/{id}/recite             one recitation followed here, or relayed to the judge (docs/protocol.md)
  .../v1/me/...                           each signed-in reader's progress (accounts.py) and shared recordings
  GET /v1/email-domains                   the email providers an email-and-password account may use (email_rules.py)
  .../v1/staff/...                        for the dashboard: what changed, the recordings' audio (recordings.py)
  PUT /v1/devices/{id}                    each device's following and speed, for statistics (devices.py)
  GET /v1/plans, /v1/me/plan              the plans, and the reader's: what is used and left (plans.py)
  .../v1/me/mistakes...                   Pro's saved mistakes: as text, history, statistics (mistakes.py)
  .../v1/staff/readers...                 the staff's tools for the plans: give, end, quota, trial (staff.py)
  POST /v1/billing/checkout, /chargily    paying for a plan with Chargily (billing.py)
  POST /v1/me/reports                     a word the reader thinks was judged wrong, with its sound (reports.py)
"""
import asyncio
import json
import os
import re
import threading
from contextlib import asynccontextmanager

import psycopg

from fastapi import FastAPI, Header, HTTPException, Request, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse

from .. import config
from ..riwayat import served
from ..stream import StreamModel
from ..web import AUDIO, allowed, packed, pcm, send_packed
from . import accounts, billing, devices, email_rules, judge, limits, mistakes, plans, recordings, reports, staff, tafsir
from .hearing import recognizer
from .session import MAX_LATE, FollowSession
from .sounds import Sounds, SoundsLocator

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
        self.sounds = Sounds(data)
        self.loc = SoundsLocator(self.sounds)
        self.sura = [w[1] for w in quran["words"]]
        self.ayah = [w[2] for w in quran["words"]]
        self.stream = StreamModel(riwayah.stream_dir(), set(data["chars"]))
        self.recognizer = recognizer(self.stream.dir)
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
        print(f"ready: {r.id}, streaming model {c.stream.name}, sounds {c.sounds.version}", flush=True)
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
    app.include_router(devices.router)
    app.include_router(plans.router)
    app.include_router(mistakes.router)
    app.include_router(staff.router)
    app.include_router(billing.router)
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
    app.add_middleware(limits.Rate)  # the outermost: an address asking too fast is answered before anything else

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

    @app.get("/v1/files/stream/{version}/{name}")
    def stream_file(version: str, name: str):
        for c in cores.values():
            path = c.stream.file(version, name)
            if path is not None:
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
            loop = asyncio.get_running_loop()
            lock = asyncio.Lock()

            async def say_text(text):
                async with lock:
                    await socket.send_text(text)

            async def say(msg):
                await say_text(json.dumps(msg, ensure_ascii=False))

            def send(msg):  # from the follow session's thread
                try:
                    asyncio.run_coroutine_threadsafe(say(msg), loop).result(timeout=10)
                except Exception:  # the app went away
                    pass

            session = FollowSession(cores[rid], send)
            threading.Thread(target=session.run, daemon=True).start()
            # an app's control messages: its place a few times a second at most (30 a second after 200 at once)
            await route(socket, session.inbox, judge.Relay(rid, say, say_text), limits.Pace(),
                        texts=limits.Pace(rate=30, burst=200))
        finally:
            sockets.give_back(addr)

    return app


MAX_TEXT = 64 * 1024  # a control message's size (the start message carries the sign-in: about 2 KB)


async def route(socket, inbox, relay, pace=None, texts=None):
    """The app's messages, each to its recitation: the judge's (relay) for one that checks mistakes, else this
    server's follow session (its inbox: ("control", message), ("audio", float32 samples), then ("close", None)).
    Audio faster than pace allows ends the connection (1008), and so does more audio waiting to be followed than
    MAX_LATE seconds (1013: the server is too busy); a message that is not a JSON object is let go. Control messages
    bigger than MAX_TEXT, or more of them than texts allows (a Pace counting messages), end it too (1008)."""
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
                elif getattr(inbox, "late", 0) > MAX_LATE:  # this server cannot keep up: not kept without end
                    await socket.close(code=1013)
                    break
                elif hasattr(inbox, "put_audio"):
                    inbox.put_audio(pcm(msg["bytes"], int16))
                else:
                    inbox.put(("audio", pcm(msg["bytes"], int16)))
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
                    if control.get("check") and await relay.begin(control) != "no":
                        inbox.put(("control", {"type": "rest"}))  # a recitation the follow session had ends, unsaid
                        continue
                    inbox.put(("control", control))
                elif relay.on:
                    await relay.control(control)
                else:
                    inbox.put(("control", control))
    finally:
        await relay.end()
        inbox.put(("close", None))


app = create_app()
