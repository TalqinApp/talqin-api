"""The production API (core.talqin.app): the Quran's text and sounds, the streaming model's files, and recitations
followed here with the small model for the devices that cannot run it. No big model, no PyTorch: checking mistakes
will come from the judge server (talqin.api) later.

Run:  uvicorn talqin.core.app:app   (deploy/README.md; the data from `python -m talqin.core.export`)

  GET /v1/config                          what the apps need to know: the website, the oldest app version still served
  GET /v1/riwayat                         the riwayat here: names, streaming model, whether mistakes can be checked
  GET /v1/riwayat/{id}                    one of them
  GET /v1/riwayat/{id}/quran              the text to show
  GET /v1/riwayat/{id}/sounds             the Quran as sounds, for following
  GET /v1/files/stream/{version}/{name}   the streaming model's files (an address never changes: cached for good)
  WS  /v1/riwayat/{id}/recite             one recitation followed here (docs/protocol.md)
  .../v1/me/...                           each signed-in reader's progress (accounts.py) and shared recordings
  .../v1/staff/...                        for the dashboard: what changed, the recordings' audio (recordings.py)
  PUT /v1/devices/{id}                    each device's following and speed, for statistics (devices.py)
"""
import asyncio
import json
import os
import threading
from contextlib import asynccontextmanager

import numpy as np
from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse

from .. import config
from ..riwayat import served
from ..stream import StreamModel
from ..web import allowed, packed, send_packed
from . import accounts, devices, recordings
from .hearing import recognizer
from .session import FollowSession
from .sounds import Sounds, SoundsLocator

FILES = "/v1/files/"  # the streaming model's files: never compressed, cached for good
WEBSITE = os.environ.get("TALQIN_WEBSITE", "https://talqin.app")
MIN_APP = os.environ.get("TALQIN_MIN_APP", "0.2.0")  # older apps are asked to update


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

    def info(self):
        r = self.riwayah
        # "model": the judging model, none here (apps from before "mistakes" expect the field)
        return {"id": r.id, "name": r.name, "short": r.short, "model": {"name": "", "device": "", "int8": False},
                "mistakes": False, "stream": self.stream.info()}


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
                  description="Quran recitation: follow it and find the ayah. Messages: docs/protocol.md.")
    app.add_middleware(Gzip, minimum_size=1000)
    app.add_middleware(CORSMiddleware, allow_origins=["*"] if "*" in config.ORIGINS else config.ORIGINS,
                       allow_methods=["GET", "POST", "PUT", "DELETE"], allow_headers=["*"])
    app.include_router(accounts.router)
    app.include_router(recordings.router)
    app.include_router(devices.router)

    @app.middleware("http")
    async def caching(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith(FILES) and response.status_code == 200:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.get("/v1/config")
    def app_config():
        return {"website": WEBSITE, "min_app": MIN_APP}

    @app.get("/v1/riwayat")
    def riwayat():
        return [c.info() for c in cores.values()]

    @app.get("/v1/riwayat/{rid}")
    def riwayah(rid: str):
        return core(rid).info()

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

    @app.websocket("/v1/riwayat/{rid}/recite")
    async def recite(socket: WebSocket, rid: str):
        if rid not in cores or not allowed(socket):
            await socket.close(code=1008)
            return
        await socket.accept()
        loop = asyncio.get_running_loop()

        def send(msg):  # from the session's thread
            try:
                asyncio.run_coroutine_threadsafe(socket.send_json(msg), loop).result(timeout=10)
            except Exception:  # the app went away
                pass

        session = FollowSession(cores[rid], send)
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

    return app


app = create_app()
