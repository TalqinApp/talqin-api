"""The web server of the Talqin API (routes.py). The app (talqin-mobile, also web.talqin.app) runs apart.

Run:  ./run.sh   (README.md); the API's own page at /docs, the WebSocket messages in docs/protocol.md.
Settings: JUDGE_ALLOW (the judge for core: the only addresses it answers, like 10.0.0.1,10.0.0.2,127.0.0.1; none:
everyone).
"""
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

from .. import config
from ..riwayat import served
from ..session import Engine
from ..web import OnlyFrom
from . import guard
from .routes import answers, engines, packed, router

FILES = ("/v1/files/", "/api/stream/")  # the streaming model's files: never compressed, cached for good
ALLOW = {a.strip() for a in os.environ.get("JUDGE_ALLOW", "").split(",") if a.strip()}


@asynccontextmanager
async def lifespan(app):
    for r in served():
        e = engines[r.id] = Engine(r)
        answers[r.id, "quran"] = packed(e.quran.display())
        answers[r.id, "sounds"] = packed(e.sounds) if e.sounds else None  # 0.2 MB gzipped, for the device's search
        int8 = " (int8)" if e.ear.int8 else ""
        print(f"ready: {r.id}, model {e.ear.name} on {e.ear.device}{int8}", flush=True)
    guard.started(engines.values())
    print("the API at http://localhost:8000/v1/riwayat, its addresses at http://localhost:8000/docs", flush=True)
    yield


class Gzip(GZipMiddleware):
    """Compresses answers, but not the device's model: it hardly shrinks (8-bit weights) and is 25 MB to compress."""

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith(FILES):
            return await self.app(scope, receive, send)
        await super().__call__(scope, receive, send)


def create_app():
    app = FastAPI(title="Talqin API", version="1.0",
                  description="Quran recitation: follow, find and check it. Messages: docs/protocol.md.",
                  lifespan=lifespan)
    app.add_middleware(Gzip, minimum_size=1000)
    # Web pages at other addresses (talqin-web elsewhere, `npm run dev`) may call it: TALQIN_ORIGINS.
    app.add_middleware(CORSMiddleware, allow_origins=["*"] if "*" in config.ORIGINS else config.ORIGINS,
                       allow_methods=["GET", "POST"], allow_headers=["*"])

    @app.middleware("http")
    async def caching(request, call_next):
        """Clients check the answers again each time (an ETag makes that cheap); a streaming model file never changes
        (a new model gets a new address), so it is kept for good."""
        response = await call_next(request)
        if request.url.path.startswith(FILES) and response.status_code == 200:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "no-cache"
        return response

    app.include_router(router)
    if ALLOW:
        app.add_middleware(OnlyFrom, allow=ALLOW)
    return app


app = create_app()
