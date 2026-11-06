"""What both servers' addresses share (talqin.api, the judge, and talqin.core): answers packed once, and which web
pages may open a recitation."""
import gzip
import hashlib
import json
from urllib.parse import urlsplit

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


def allowed(socket):
    """May this WebSocket recite here? Browsers do not apply CORS to WebSockets but say which page opened them: a page
    at the API's own address (behind the same proxy), or one in TALQIN_ORIGINS. A client that is no web page (an app,
    a script) says nothing."""
    origin = socket.headers.get("origin")
    if not origin or "*" in config.ORIGINS:
        return True
    return urlsplit(origin).netloc == socket.headers.get("host") or origin.rstrip("/") in config.ORIGINS
