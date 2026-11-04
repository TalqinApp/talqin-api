"""The API's addresses (docs/protocol.md has every message; FastAPI's own page at /docs):

  GET /v1/riwayat                        the riwayat this server has: each one's names, judging model, streaming model
  GET /v1/riwayat/{id}                   one of them
  GET /v1/riwayat/{id}/quran             the text to show: surahs, ayah markers, Mushaf pages, every word
  GET /v1/riwayat/{id}/sounds            the Quran as sounds, for following on the device (404 without a streaming model)
  GET /v1/files/stream/{version}/{name}  the streaming model's files (an address never changes: cached for good)
  WS  /v1/riwayat/{id}/recite            one recitation: audio in; the place and the verdicts out

The addresses from before /v1 (/api/...) answer for the default riwayah, for pages built before; remove them once
none is left.
"""
import asyncio
import gzip
import hashlib
import json
import threading
from urllib.parse import urlsplit

import numpy as np
from fastapi import APIRouter, HTTPException, Request, WebSocket
from fastapi.responses import FileResponse, Response

from .. import config
from ..session import Session

router = APIRouter()
engines = {}  # riwayah id -> Engine, the default riwayah first (filled at startup)
answers = {}  # (riwayah id, "quran" | "sounds") -> a packed answer, or None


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


def engine(rid):
    if rid not in engines:
        raise HTTPException(404, f"no riwayah {rid!r} here")
    return engines[rid]


def info(e):
    r, ear = e.riwayah, e.ear
    return {"id": r.id, "name": r.name, "short": r.short,
            "model": {"name": ear.name, "device": ear.device, "int8": ear.int8},
            "stream": e.stream.info() if e.stream else None}


@router.get("/v1/riwayat")
def riwayat():
    return [info(e) for e in engines.values()]


@router.get("/v1/riwayat/{rid}")
def riwayah(rid: str):
    return info(engine(rid))


@router.get("/v1/riwayat/{rid}/quran")
def quran(rid: str, request: Request):
    engine(rid)
    return send_packed(request, answers[rid, "quran"])


@router.get("/v1/riwayat/{rid}/sounds")
def sounds(rid: str, request: Request):
    engine(rid)
    return send_packed(request, answers[rid, "sounds"])


@router.get("/v1/files/stream/{version}/{name}")
def stream_file(version: str, name: str):
    for e in engines.values():
        path = e.stream.file(version, name) if e.stream else None
        if path is not None:
            return FileResponse(path, media_type="application/octet-stream" if name.endswith(".onnx") else "text/plain")
    raise HTTPException(404)


def allowed(socket):
    """May this WebSocket recite here? Browsers do not apply CORS to WebSockets but say which page opened them: a page
    at the API's own address (behind the same proxy), or one in TALQIN_ORIGINS. A client that is no web page (an app,
    a script) says nothing."""
    origin = socket.headers.get("origin")
    if not origin or "*" in config.ORIGINS:
        return True
    return urlsplit(origin).netloc == socket.headers.get("host") or origin.rstrip("/") in config.ORIGINS


@router.websocket("/v1/riwayat/{rid}/recite")
async def recite(socket: WebSocket, rid: str):
    if rid not in engines or not allowed(socket):
        await socket.close(code=1008)
        return
    await socket.accept()
    loop = asyncio.get_running_loop()

    def send(msg):  # from the session's thread
        try:
            asyncio.run_coroutine_threadsafe(socket.send_json(msg), loop).result(timeout=10)
        except Exception:  # the page was closed
            pass

    session = Session(engines[rid], send)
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


# The addresses from before /v1, for the default riwayah (pages built before talqin-web).
def default():
    return next(iter(engines))


@router.get("/api/quran", include_in_schema=False)
def old_quran(request: Request):
    return quran(default(), request)


@router.get("/api/sounds", include_in_schema=False)
def old_sounds(request: Request):
    return sounds(default(), request)


@router.get("/api/info", include_in_schema=False)
def old_info():
    i = info(engines[default()])
    return {**i["model"], "stream": i["stream"]}


@router.get("/api/stream/{version}/{name}", include_in_schema=False)
def old_stream_file(version: str, name: str):
    return stream_file(version, name)


@router.websocket("/api/ws")
async def old_recite(socket: WebSocket):
    await recite(socket, default())
