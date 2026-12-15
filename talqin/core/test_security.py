"""Attacks on core, each one stopped (limits.py and the modules' own checks), on a real PostgreSQL where it needs one:
sign-ins that are not Google's for this project, the staff's and readers' routes without their keys, another reader's
clips, requests too big, recitations too many or too fast, the judge's places taken by one account, uploads that would
fill the disk, reports and recitations without end, the judge answering others than core, and errors telling what is inside.

Run:  TALQIN_TEST_DATABASE=postgresql://talqin:test@127.0.0.1:55432/talqin python -m pytest talqin/core/test_security.py
"""
import asyncio
import io
import json
import re
import time
import wave
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from . import accounts, judge, limits, mistakes, recordings, reports
from . import app as core_app
from ..web import OnlyFrom
from .test_accounts import KEY, URL, as_, token
from .test_judge import SECOND, setup, start, until  # noqa: F401 (setup: the judge tests' fixture)
from .test_line import Reader, run, serve
from .test_mistakes import item


@pytest.fixture
def db(monkeypatch, tmp_path):
    if not URL:
        pytest.skip("no TALQIN_TEST_DATABASE")
    monkeypatch.setattr(accounts, "signing_key", lambda t: KEY.public_key())
    monkeypatch.setattr(accounts, "DATABASE", URL)
    monkeypatch.setattr(recordings, "STAFF_TOKEN", "staff-key")
    monkeypatch.setattr(recordings, "DIR", tmp_path / "recordings")
    monkeypatch.setattr(mistakes, "DIR", tmp_path / "mistakes")
    recordings._recent.clear()
    accounts.open_db()
    with accounts.pool.connection() as conn:
        conn.execute("""truncate readers, readers_gone, usage, quota, staff_log, recordings, reports,
                        mistakes, sessions, docs, feed cascade""")
    yield
    accounts.close_db()


@pytest.fixture
def api(db):
    """All of core's API as served (without the riwayat's models: no recitation followed here)."""
    return TestClient(core_app.create_app())


def wav(seconds):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\0\0" * int(seconds * 16000))
    return buf.getvalue()


# --- sign-ins and keys

def test_only_googles_sign_ins_for_this_project(api):
    now = int(time.time())
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    unsigned = jwt.encode({"iss": f"https://securetoken.google.com/{accounts.PROJECT}", "aud": accounts.PROJECT,
                           "sub": "a", "iat": now, "exp": now + 3600}, None, algorithm="none")
    for t in (token("a", key=other),  # signed by someone else
              token("a", project="another-project"),  # a sign-in of another Firebase project
              token("a", expires_in=-3600),  # expired
              token("../../etc"),  # an account id that would name another folder
              unsigned,  # no signature at all
              "not a token"):
        assert api.get("/v1/me", headers={"Authorization": f"Bearer {t}"}).status_code == 401
    assert api.get("/v1/me", headers=as_("a")).status_code == 200


def routes(app, prefix):
    """Every route under prefix, as FastAPI describes them (with 1 for each part of the path that varies)."""
    for path, methods in app.openapi()["paths"].items():
        if path.startswith(prefix):
            for m in sorted(methods):
                yield m.upper(), re.sub(r"\{\w+\}", "1", path)


def test_every_staff_route_needs_the_staff_key(api):
    found = list(routes(api.app, "/v1/staff"))
    assert len(found) >= 12
    for method, path in found:
        for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "staff-key"}, as_("a")):
            assert api.request(method, path, headers=headers).status_code == 401, (method, path, headers)
    assert api.get("/v1/staff/feed", headers={"Authorization": "Bearer staff-key"}).status_code == 200


def test_every_readers_route_needs_a_sign_in(api):
    found = list(routes(api.app, "/v1/me"))
    assert len(found) >= 15
    for method, path in found:
        assert api.request(method, path).status_code == 401, (method, path)


def test_another_readers_mistakes_are_not_theirs(api):
    mistakes.save("a", "warsh", [item(10)])
    with accounts.pool.connection() as conn:
        mid = conn.execute("select id from mistakes where uid = 'a'").fetchone()[0]
    assert mid not in [m["id"] for m in api.get("/v1/me/mistakes", headers=as_("b")).json()["mistakes"]]
    r = api.post("/v1/me/reports", headers=as_("b"),
                 data={"data": json.dumps({"word": 10, "reason": "other", "mistake": mid})})
    assert r.status_code == 404
    assert api.delete("/v1/me/mistakes", headers=as_("b")).json()["deleted"] == 0
    with accounts.pool.connection() as conn:
        assert conn.execute("select count(*) from mistakes where uid = 'a'").fetchone()[0] == 1


# --- requests too big, the API's pages, the headers

def test_too_big_is_refused_before_it_is_read(api):
    big = b" " * (accounts.MAX_DOC + 2 * limits.MB)
    r = api.put("/v1/me/docs/plans", content=big, headers={"content-type": "application/json"})
    assert r.status_code == 413  # before the sign-in is even looked at

    def chunks():  # no length said: counted as it comes
        for _ in range(5):
            yield b" " * limits.MB

    r = api.post("/v1/me/sessions", content=chunks(), headers={"content-type": "application/json", **as_("a")})
    assert r.status_code == 413
    assert api.post("/v1/me/sessions", json={"sessions": []}, headers=as_("a")).status_code == 200  # the small: yes


def test_no_api_pages_and_safe_headers(api):
    for page in ("/docs", "/redoc", "/openapi.json"):
        assert api.get(page).status_code == 404
    h = api.get("/health").headers
    assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "DENY"


# --- recitations: too many at once, from another site, audio too fast

def test_recitations_at_once_from_one_address(monkeypatch):
    monkeypatch.setattr(limits, "MAX_SOCKETS_ADDRESS", 2)
    monkeypatch.setitem(core_app.cores, "warsh", object())
    c = TestClient(core_app.create_app())
    url, here = "/v1/riwayat/warsh/recite", {"x-real-ip": "198.51.100.7"}
    with c.websocket_connect(url, headers=here), c.websocket_connect(url, headers=here):
        with pytest.raises(WebSocketDisconnect) as refused:
            with c.websocket_connect(url, headers=here):
                pass
        assert refused.value.code == 1013
        with c.websocket_connect(url, headers={"x-real-ip": "203.0.113.9"}):  # another address: yes
            pass
    with c.websocket_connect(url, headers=here):  # given back when they closed
        pass
    with pytest.raises(WebSocketDisconnect) as other_site:
        with c.websocket_connect(url, headers={"origin": "https://evil.example"}):
            pass
    assert other_site.value.code == 1008


def test_audio_faster_than_recited_ends_the_recitation():
    got = []

    class Judged:  # a recitation being checked
        on = True

        async def audio(self, frame):
            got.append(len(frame))

        async def begin(self, start):
            return "relayed"

        async def end(self):
            pass

    app = FastAPI()

    @app.websocket("/r")
    async def r(socket: WebSocket):
        await socket.accept()
        await core_app.route(socket, None, Judged(), limits.Pace(rate=1.5, burst=2.0))

    with TestClient(app).websocket_connect("/r") as ws:
        ws.send_text("not json")  # let go
        ws.send_text("[1, 2]")  # not an object: let go
        ws.send_text(json.dumps({"type": "start", "check": True, "audio": "int16"}))
        for _ in range(4):
            ws.send_bytes(SECOND)  # 4 s at once: 2 are taken, then the connection ends
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()
        assert e.value.code == 1008
    assert got == [len(SECOND)] * 2


def test_pace():
    t = [0.0]
    p = limits.Pace(rate=1.5, burst=30, clock=lambda: t[0])
    assert p.take(30) and not p.take(1)
    t[0] = 10  # 10 s later: 15 s more may come
    assert p.take(15) and not p.take(0.5)
    t[0] = 1000
    assert p.take(30) and not p.take(0.1)  # never more than the burst at once


def test_waiting_in_line_keeps_only_so_much():
    r = judge.Relay("warsh", None, None)
    r.on, r.judge, r.kept, r.kept_s, r.kept_text, r.int16 = True, None, [], 0.0, 0, True

    async def go():
        for _ in range(judge.KEEP_ITEMS + 500):
            await r.control({"type": "seek", "word": 1})
        assert len(r.kept) == judge.KEEP_ITEMS
        r.kept, r.kept_s, r.kept_text = [], 0.0, 0
        # messages that are none of the protocol's are not kept at all (6000 of 1 MB each were: 6 GB of memory)
        for _ in range(50):
            await r.control({"type": "seek", "word": 1, "junk": "x" * 60_000})
            await r.control({"type": "anything", "junk": "x" * 60_000})
        assert sum(len(x) for x in r.kept) < 2000 and r.kept_text == sum(len(x) for x in r.kept)
        r.kept, r.kept_s, r.kept_text = [], 0.0, judge.KEEP_TEXT - 10  # ...and the protocol's own, only so many bytes
        await r.control({"type": "seek", "word": 1})
        assert r.kept == []
        r.kept, r.kept_s, r.kept_text = [], 0.0, 0
        for _ in range(judge.KEEP_ITEMS + 500):
            await r.audio(b"\0\0")  # a sample at a time
        assert len(r.kept) == judge.KEEP_ITEMS
        r.kept, r.kept_s = [], 0.0
        for _ in range(200):
            await r.audio(SECOND)
        assert r.kept_s == judge.KEEP_S

    asyncio.run(go())


def test_only_the_protocols_messages_reach_the_judge():
    # the judge is ours, inside, written for our own pages: whoever may check must not write to it as they please
    start = judge.clean_start({"type": "start", "check": "yes", "source": "/etc/passwd", "word": "x", "tracker": 7,
                               "audio": "int16", "range": [5, 2], "auth": "token", "debug": True, "dump": "/tmp/x"})
    assert start == {"type": "start", "check": True, "source": "mic", "word": None, "audio": "int16"}
    app = {"type": "start", "source": "mic", "word": 12, "check": True, "tracker": "device", "audio": "int16",
           "range": [10, 40], "auth": "token", "app": "1.3.2", "phone": "abc"}
    assert judge.clean_start(app) == {"type": "start", "check": True, "source": "mic", "word": 12, "tracker": "device",
                                      "audio": "int16", "range": [10, 40]}
    ok = [{"type": "stop"}, {"type": "seek", "word": 3},
          {"type": "place", "t": 1.5, "w0": 3, "w1": 5}, {"type": "place", "t": 2, "w0": 3, "w1": 5, "found": True}]
    assert [judge.clean_control(m) for m in ok] == ok
    assert judge.clean_control({"type": "stop", "junk": "x" * 1000}) == {"type": "stop"}
    for bad in ({"type": "seek"}, {"type": "seek", "word": -1}, {"type": "seek", "word": "3"}, {"type": "seek", "word": True},
                {"type": "seek", "word": 10 ** 12}, {"type": "place", "t": "now", "w0": 1, "w1": 2},
                {"type": "place", "t": float("nan"), "w0": 1, "w1": 2}, {"type": "place", "t": 1, "w0": [1], "w1": 2},
                {"type": "tracker", "device": False}, {"type": "start"}, {"type": "eval", "code": "x"}, {}):
        assert judge.clean_control(bad) is None, bad


def test_control_messages_too_big_or_too_many_end_the_connection():
    # each is read (JSON) and kept in memory here; audio was paced, they were not
    def connect(texts):
        app = FastAPI()

        @app.websocket("/r")
        async def r(socket: WebSocket):
            await socket.accept()
            await core_app.route(socket, None, judge.Relay("warsh", None, None), limits.Pace(), texts=texts)

        return TestClient(app).websocket_connect("/r")

    with connect(limits.Pace(rate=30, burst=200)) as ws:
        ws.send_text(json.dumps({"type": "seek", "word": 1}))  # an app's own: fine
        ws.send_text(json.dumps({"type": "start", "junk": "x" * core_app.MAX_TEXT}))
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()
        assert e.value.code == 1008
    with connect(limits.Pace(rate=1, burst=5)) as ws:
        for _ in range(7):
            ws.send_text(json.dumps({"type": "seek", "word": 1}))
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()
        assert e.value.code == 1008


# --- the judge's places: one per account

def test_one_place_per_account_the_newest():
    async def go():
        line, server, watching, port = await serve(places=2, kept=0)
        a = await Reader().ask(port, 1, who="u1")
        assert (await a.until("go"))["type"] == "go"
        b = await Reader().ask(port, 1, who="u1")  # the same account, on another phone
        assert await a.next() == {"type": "replaced"}
        assert await a.next() is None  # its connection closed: the place given back
        assert (await b.until("go"))["type"] == "go"
        c = await Reader().ask(port, 1, who="u2")
        assert (await c.until("go"))["type"] == "go"  # both places: b's and c's
        d = await Reader().ask(port, 1, who="u3")
        assert (await d.next())["type"] == "queue"
        e = await Reader().ask(port, 1, who="u3")  # waiting, too: one wait per account
        assert await d.next() == {"type": "replaced"}
        while (m := await e.next())["position"] != 1:
            assert m["type"] == "queue"
        assert line.used == 2 and len(line.order()) == 1
        for x in (b, c, e):
            x.leave()
        watching.cancel()
        server.close()

    run(go())


def test_a_second_recitation_of_the_same_account_takes_the_place(setup):
    b, client = setup()
    with client.websocket_connect("/v1/riwayat/warsh/recite") as first:
        first.send_text(json.dumps(start("u1")))
        assert first.receive_json()["type"] == "started"
        with client.websocket_connect("/v1/riwayat/warsh/recite") as second:
            second.send_text(json.dumps(start("u1")))
            assert until(first, "following")[-1]["why"] == "elsewhere"
            assert second.receive_json()["type"] == "started"
            second.send_bytes(SECOND)
            assert until(second, "piece")[-1]["type"] == "piece"


def test_what_is_used_is_kept_as_it_goes(setup, monkeypatch):
    b, client = setup()
    used = []

    async def reader(start):
        return judge.Who("u1", spent=lambda w, s: used.append((w, s)))

    monkeypatch.setattr(judge, "may_check", reader)
    monkeypatch.setattr(judge, "FLUSH_S", 0)
    with client:
        with client.websocket_connect("/v1/riwayat/warsh/recite") as ws:
            ws.send_text(json.dumps(start()))
            assert ws.receive_json()["type"] == "started"
            ws.send_bytes(SECOND)
            until(ws, "piece")
            for _ in range(100):  # kept before the recitation ends: a second one sees it
                if used:
                    break
                b.run(asyncio.sleep(0.02))
            assert used
            ws.send_bytes(SECOND)
            until(ws, "piece")
            ws.send_text(json.dumps({"type": "stop"}))
            until(ws, "done")
        for _ in range(100):
            if sum(w for w, _ in used) == 4:
                break
            b.run(asyncio.sleep(0.02))
    assert sum(w for w, _ in used) == 4 and sum(s for _, s in used) == pytest.approx(2.0)


# --- uploads, reports, recitations kept

META = json.dumps({"riwayah": "warsh", "pieces": []})


def rid(n):
    return f"{n:032x}-1"


def put(api, recording, seconds=1.0, uid=None, device="a" * 32, address="198.51.100.1"):
    files = {"audio": ("r.wav", wav(seconds), "audio/wav")}
    if uid:
        return api.put(f"/v1/me/recordings/{recording}", headers=as_(uid), data={"meta": META}, files=files)
    return api.put(f"/v1/devices/{device}/recordings/{recording}", headers={"x-real-ip": address},
                   data={"meta": META}, files=files)


def test_uploads_that_would_fill_the_disk(api, monkeypatch):
    monkeypatch.setattr(recordings, "READER_PER_HOUR", 3)
    for n in range(3):
        assert put(api, rid(n), uid="a").status_code == 200
    assert put(api, rid(9), uid="a").status_code == 429  # a reader: so many an hour
    assert put(api, rid(0), uid="a").status_code == 200  # one kept before, sent again (the answer was lost): kept
    # guests, all together: so much audio an hour, whatever installs and addresses they say they are
    monkeypatch.setattr(recordings, "GUEST_SECONDS_HOUR", 20)
    for n in range(2):
        assert put(api, rid(100 + n), seconds=12, device=f"{n + 1:032x}", address=f"198.51.100.{n + 2}").status_code == 200
    assert put(api, rid(200), seconds=12, device="f" * 32, address="203.0.113.5").status_code == 429


def test_a_readers_audio_in_a_day_and_a_meta_of_megabytes(api, monkeypatch):
    # 60 recordings an hour of 12 minutes each were 12 hours of audio every hour, from each account
    monkeypatch.setattr(recordings, "READER_SECONDS_DAY", 20)
    assert put(api, rid(300), seconds=12, uid="d").status_code == 200
    assert put(api, rid(301), seconds=12, uid="d").status_code == 200  # 12 s so far: under the day's 20
    assert put(api, rid(302), seconds=1, uid="d").status_code == 429
    assert put(api, rid(303), seconds=1, uid="e").status_code == 200  # another reader's day is their own
    # the meta is kept in the database, the feed and the dashboard: megabytes of anything in it were kept thrice
    big = json.dumps({**json.loads(META), "junk": "x" * (recordings.MAX_META + 10)})
    r = api.put(f"/v1/me/recordings/{rid(304)}", headers=as_("e"), data={"meta": big},
                files={"audio": ("r.wav", wav(1.0), "audio/wav")})
    assert r.status_code == 413
    with accounts.pool.connection() as conn:
        assert conn.execute("select count(*) from recordings where id = %s", (rid(304),)).fetchone()[0] == 0


def test_a_recording_the_database_refuses_leaves_no_file(api, monkeypatch):
    # its file was written, then the database refused its meta (a character or a number it cannot keep): no row, so
    # no limit ever counted it and nothing ever removed it. 23 MB at each try, without end.
    audio = {"audio": ("r.wav", wav(1.0), "audio/wav")}
    for n, extra in enumerate(('"note": "a\\u0000b"', '"at": 1e999', '"x": NaN')):
        meta = '{"riwayah": "warsh", "pieces": [], ' + extra + "}"
        r = api.put(f"/v1/me/recordings/{rid(400 + n)}", headers=as_("f"), data={"meta": meta}, files=audio)
        assert r.status_code == 422, extra
    # and should the database refuse for another reason, the file goes too
    def refuse(*a, **k):
        raise RuntimeError("the database is away")

    real = accounts.pool.connection
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 2:  # the second use in _keep: the insert
            refuse()
        return real()

    monkeypatch.setattr(accounts.pool, "connection", flaky)
    calls.clear()
    with pytest.raises(RuntimeError):
        recordings._keep(rid(410), META, type("Up", (), {"file": io.BytesIO(wav(1.0))})(), "f", None)
    monkeypatch.setattr(accounts.pool, "connection", real)
    assert not list((recordings.DIR / "incoming").glob("*")) if (recordings.DIR / "incoming").exists() else True
    with accounts.pool.connection() as conn:
        assert conn.execute("select count(*) from recordings where uid = 'f'").fetchone()[0] == 0


def test_data_the_database_cannot_keep_is_the_senders_mistake(api):
    # a character PostgreSQL has no place for, in any field: 422, not a server error with its traceback each time
    r = api.put("/v1/devices/" + "d" * 32, json={"platform": "android", "model": "a\x00b"})
    assert r.status_code == 422
    r = api.put("/v1/me/docs/bookmarks", headers={**as_("g"), "X-Talqin-App": "1.3.2"},
                json={"version": 0, "data": {"marks": ["a\x00b"]}})
    assert r.status_code == 422


def test_requests_without_end_from_one_address(monkeypatch):
    t = [0.0]
    answered = []

    async def inner(scope, receive, send):
        answered.append(scope["path"])

    rate = limits.Rate(inner, rate=10, burst=20, clock=lambda: t[0])

    async def ask(path="/v1/plans", addr=b"198.51.100.7", kind="http"):
        sent = []

        async def send(m):
            sent.append(m)

        async def receive():
            return {"type": "websocket.connect"}

        await rate({"type": kind, "path": path, "headers": [(b"x-real-ip", addr)]}, receive, send)
        return sent

    async def go():
        for _ in range(20):
            assert await ask() == []
        refused = await ask()
        assert refused[0]["status"] == 429 and len(answered) == 20
        assert (await ask(kind="websocket"))[0] == {"type": "websocket.close", "code": 1013}
        assert await ask(addr=b"203.0.113.9") == []  # another address: answered
        assert await ask("/v1/staff/feed") == [] and await ask("/health") == []  # the staff's key guards these
        t[0] = 1.0  # a second later: ten more
        for _ in range(10):
            assert await ask() == []
        assert (await ask())[0]["status"] == 429

    asyncio.run(go())


def test_the_staffs_routes_only_for_their_addresses(api):
    key = {"Authorization": "Bearer staff-key"}
    guarded = limits.StaffOnly(api.app, {"203.0.113.5"})
    client = TestClient(guarded)
    assert client.get("/v1/staff/feed", headers={**key, "X-Real-IP": "203.0.113.5"}).status_code == 200
    assert client.get("/v1/staff/feed", headers={"X-Real-IP": "203.0.113.5"}).status_code == 401  # the key still needed
    for path in ("/v1/staff/feed", "/v1/staff/readers", "/v1/staff/audio/x/0.flac"):  # the right key, from elsewhere
        r = client.get(path, headers={**key, "X-Real-IP": "198.51.100.7"})
        assert (r.status_code, r.json()) == (404, {"detail": "Not Found"})
    assert client.get("/v1/config", headers={"X-Real-IP": "198.51.100.7"}).status_code == 200  # the rest: for all
    anywhere = TestClient(limits.StaffOnly(api.app, set()))  # none said: any address, with the key
    assert anywhere.get("/v1/staff/feed", headers=key).status_code == 200


def test_the_models_downloads_are_counted():
    t = [0.0]
    d = limits.Downloads(most=5, per_address=2, clock=lambda: t[0])
    assert [d.take("a"), d.take("a"), d.take("a")] == [True, True, False]
    assert [d.take("b"), d.take("b"), d.take("c"), d.take("d")] == [True, True, True, False]  # everyone's: five
    t[0] = 3601
    assert d.take("a")


def test_the_model_past_the_limit_comes_from_where_it_is_public(monkeypatch, tmp_path):
    for name in ("model.int8.onnx", "tokens.txt"):
        (tmp_path / name).write_text(name)
    stream = SimpleNamespace(file=lambda version, name: tmp_path / name if version == "v1" else None)
    monkeypatch.setitem(core_app.cores, "warsh", SimpleNamespace(stream=stream))
    monkeypatch.setattr(limits, "MAX_DOWNLOADS_ADDRESS", 1)
    monkeypatch.setattr(core_app, "MODEL_URL", "https://models.example/v1")
    api = TestClient(core_app.create_app())  # its sign-ins and database are not needed here
    model = "/v1/files/stream/v1/model.int8.onnx"
    assert api.get(model).status_code == 200
    r = api.get(model, follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (302, "https://models.example/v1/model.int8.onnx")
    assert r.headers["cache-control"] == "no-cache"  # asked here again the next time
    assert api.get(model, headers={"X-Real-IP": "203.0.113.9"}).status_code == 200  # another address
    monkeypatch.setattr(core_app, "MODEL_URL", "")
    assert api.get(model).status_code == 429
    assert api.get("/v1/files/stream/v1/tokens.txt").status_code == 200  # a few bytes: not counted


def test_the_judges_own_words_stay_inside(setup):
    # the judge tells its errors in full (for our own pages): an app is told only that there was one
    b, client = setup()
    b.trouble = "KeyError('/app/talqin/session.py line 151')"
    with client.websocket_connect("/v1/riwayat/warsh/recite") as ws:
        ws.send_text(json.dumps(start("u9")))
        assert until(ws, "error")[-1] == {"type": "error", "message": "server-error"}
    b.trouble = "busy"  # an error the apps know: as it is
    with client.websocket_connect("/v1/riwayat/warsh/recite") as ws:
        ws.send_text(json.dumps(start("u9")))
        assert until(ws, "error")[-1] == {"type": "error", "message": "busy"}


def test_nothing_kept_when_the_disk_is_nearly_full(api, monkeypatch):
    monkeypatch.setattr(limits, "MIN_FREE", 1e18)
    assert put(api, rid(1), uid="m").status_code == 503  # the app sends it again later
    r = api.post("/v1/me/reports", headers=as_("m"),
                 data={"data": json.dumps({"word": 1, "reason": "other", "session": "r:1"})},
                 files={"audio": ("w.wav", wav(0.3), "audio/wav")})
    assert r.status_code == 503
    mistakes.save("m", "warsh", [item(10)])
    with accounts.pool.connection() as conn:
        assert conn.execute("select count(*) from mistakes").fetchone()[0] == 0


def test_reports_without_end_or_sense(api, monkeypatch):
    monkeypatch.setattr(reports, "PER_DAY", 2)

    def send(audio=None, **d):
        files = {"audio": ("w.wav", audio if audio is not None else wav(0.3), "audio/wav")}
        return api.post("/v1/me/reports", headers=as_("m"),
                        data={"data": json.dumps({"word": 5, "reason": "other", **d})}, files=files)

    assert send(session="r:1").status_code == 200
    assert send(session="r:2").status_code == 200
    assert send(session="r:3").status_code == 429  # so many a day
    monkeypatch.setattr(reports, "PER_DAY", 100)
    assert send(session="r:4", word=10 ** 30).status_code == 422  # refused, never a server error
    assert send(session="r:5", mistake=2 ** 70).status_code == 422
    assert send(session="r:6", details={"x": "y" * 40_000}).status_code == 422  # over MAX_DETAILS
    assert send(session="r:7", audio=b"<html><script>alert(1)</script></html>").status_code == 422  # a WAV only
    assert send(session="r:8", conf=10 ** 12).status_code == 200  # a strange confidence: let go
    with accounts.pool.connection() as conn:
        assert conn.execute("select conf from reports where session = 'r:8'").fetchone()[0] is None


def test_recitations_kept_without_end(api, monkeypatch):
    big = {"id": "s1", "x": "y" * 9000}
    assert api.post("/v1/me/sessions", headers=as_("a"), json={"sessions": [big]}).status_code == 422
    monkeypatch.setattr(accounts, "MAX_KEPT", 3)
    some = [{"id": f"s{i}", "s": 60} for i in range(3)]
    assert api.post("/v1/me/sessions", headers=as_("a"), json={"sessions": some}).status_code == 200
    assert api.post("/v1/me/sessions", headers=as_("a"), json={"sessions": [{"id": "s9"}]}).status_code == 413


def test_devices_made_up_without_end(api, monkeypatch):
    from . import devices
    monkeypatch.setattr(devices, "NEW_PER_HOUR_ADDRESS", 3)
    devices._new.clear()
    here = {"x-real-ip": "198.51.100.20"}
    body = {"platform": "android", "model": "x", "app": "1.3.1"}
    for n in range(3):
        assert api.put(f"/v1/devices/{n + 1:032x}", json=body, headers=here).status_code == 200
    assert api.put(f"/v1/devices/{9:032x}", json=body, headers=here).status_code == 429  # a fourth new one
    assert api.put(f"/v1/devices/{1:032x}", json={**body, "speed": 3}, headers=here).status_code == 200  # its own: yes
    assert api.put(f"/v1/devices/{9:032x}", json=body, headers={"x-real-ip": "203.0.113.20"}).status_code == 200


# --- the judge answers core and its own computer only

def test_the_judge_answers_only_core_and_itself():
    app = FastAPI()

    @app.get("/v1/health")
    def health():
        return {"ok": True}

    @app.websocket("/ws")
    async def ws(socket: WebSocket):
        await socket.accept()
        await socket.send_text("hi")
        await socket.close()

    closed = TestClient(OnlyFrom(app, {"10.0.0.1"}))
    assert closed.get("/v1/health").status_code == 403
    with pytest.raises(WebSocketDisconnect):
        with closed.websocket_connect("/ws"):
            pass
    opened = TestClient(OnlyFrom(app, {"testclient"}))  # the test client's own address
    assert opened.get("/v1/health").json() == {"ok": True}
    with opened.websocket_connect("/ws") as w:
        assert w.receive_text() == "hi"


def test_recordings_at_once(api):
    """40 of the longest at once took a worker to 1.4 GB: so many come in at once, refused before they are read (503:
    the app sends them again), and their places are given back."""
    import asyncio

    most, answers, hold = 24 * limits.MB, [], asyncio.Event()

    async def app(scope, receive, send):
        await hold.wait()
        await limits.refuse(send, 200, b"{}")

    gate = limits.BodyLimit(app, rules=[("PUT", re.compile("^/big$"), most)],
                            uploads=limits.Sockets(3, 2))

    async def ask(addr, path="/big"):
        out = []

        async def send(m):
            out.append(m)

        await gate({"type": "http", "method": "PUT", "path": path, "headers": [(b"x-real-ip", addr)]}, None, send)
        return out[0]["status"]

    async def go():
        a = [asyncio.ensure_future(ask(x)) for x in (b"1", b"1", b"1", b"2", b"3")]
        small = asyncio.ensure_future(ask(b"1", "/small"))  # other requests are not counted
        await asyncio.sleep(0.05)
        done = [t.done() for t in a]
        hold.set()
        answers.extend(await asyncio.gather(*a))
        assert await small == 200
        assert done == [False, False, True, False, True]  # the refused ones at once
        assert await ask(b"1") == 200  # the places given back

    asyncio.run(go())
    assert answers == [200, 200, 503, 200, 503]  # the third of one address, and the fourth of all


def test_a_meta_of_odd_kinds_is_refused_not_an_error(api):
    for odd in ({"riwayah": {}, "pieces": []}, {"riwayah": "warsh", "pieces": [{"t0": 0, "t1": 10 ** 400}]},
                {"riwayah": "warsh", "pieces": [{"t0": 0, "t1": 1, "w0": 10 ** 30, "w1": 2}]}):
        r = api.put(f"/v1/devices/{'b' * 32}/recordings/{rid(700)}", headers={"x-real-ip": "198.51.100.77"},
                    data={"meta": json.dumps(odd)}, files={"audio": ("r.wav", wav(1.0), "audio/wav")})
        assert r.status_code == 422
    assert put(api, rid(700), device="b" * 32, address="198.51.100.77").status_code == 200


def test_only_the_apps_ways_to_sign_in():
    from . import email_rules
    assert email_rules.refusal({"firebase": {"sign_in_provider": "google.com"}}) is None
    for way in ("anonymous", "phone", "custom"):
        assert email_rules.refusal({"firebase": {"sign_in_provider": way}}) == "email-provider"


def test_recitations_not_kept_with_the_disk_nearly_full(api, monkeypatch):
    monkeypatch.setattr(limits, "disk_ok", lambda path: False)
    body = {"sessions": [{"id": "full-1", "s": 10}]}
    assert api.post("/v1/me/sessions", headers=as_("a"), json=body).status_code == 503
