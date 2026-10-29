"""The web server: serves the page, the Quran text, and one WebSocket per recitation.

Run:  ./run.sh   then open http://localhost:8000
WebSocket /api/ws: the page sends {"type": "start", "source": "mic"|"file", "word": first word or null,
"check": false to follow the place only, without verdicts}, then
16 kHz float32 audio as binary frames, then {"type": "stop"}; {"type": "seek", "word": w} moves the place.
The server answers with "interim" (where the reciter is now) and "piece" (verdicts) messages: see session.py.
"""
import asyncio
import json
import threading
from contextlib import asynccontextmanager

import numpy as np
from fastapi import FastAPI, WebSocket
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from .quran import ROOT
from .session import Engine, Session

state = {}


@asynccontextmanager
async def lifespan(app):
    state["engine"] = engine = Engine()
    state["quran"] = json.dumps(engine.quran.display(), ensure_ascii=False).encode()
    int8 = " (int8)" if engine.ear.int8 else ""
    print(f"ready: model {engine.ear.name} on {engine.ear.device}{int8} -> http://localhost:8000", flush=True)
    yield


app = FastAPI(lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1000)


@app.middleware("http")
async def fresh_page(request, call_next):
    """Browsers re-check the page on every visit, so a rebuilt page shows at once (its scripts get new names)."""
    response = await call_next(request)
    if not request.url.path.startswith("/assets/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/api/quran")
def quran():
    return Response(state["quran"], media_type="application/json")


@app.get("/api/info")
def info():
    ear = state["engine"].ear
    return {"model": ear.name, "device": ear.device, "int8": ear.int8}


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
