"""Attacks on core, each one stopped (limits.py and the modules' own checks), on a real PostgreSQL where it needs one:
sign-ins that are not Google's for this project, the staff's and readers' routes without their keys, another reader's
clips, requests too big, recitations too many or too fast, the judge's places taken by one account, uploads that would
fill the disk, reports and recitations without end, two upgrades paid to pay less, a webhook sent twice at once, a way
back after paying to another site, the judge answering others than core, and errors telling what is inside.

Run:  TALQIN_TEST_DATABASE=postgresql://talqin:test@127.0.0.1:55432/talqin python -m pytest talqin/core/test_security.py
"""
import asyncio
import io
import json
import queue
import re
import threading
import time
import wave

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from . import accounts, billing, judge, limits, mistakes, recordings, reports
from . import app as core_app
from ..web import OnlyFrom
from .session import FollowSession
from .test_accounts import KEY, URL, as_, token
from .test_billing import SECRET, hook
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
    monkeypatch.setattr(billing, "MODE", "live")
    monkeypatch.setattr(billing, "KEY", SECRET)
    asked = []

    def fake_chargily(path, body):
        asked.append((path, body))
        cid = f"sec{len(asked):04d}"
        return {"id": cid, "status": "pending", "checkout_url": f"https://pay.chargily.dz/test/checkouts/{cid}/pay"}

    monkeypatch.setattr(billing, "chargily", fake_chargily)
    recordings._recent.clear()
    accounts.open_db()
    with accounts.pool.connection() as conn:
        conn.execute("""truncate readers, readers_gone, plan_grants, trials, usage, quota, staff_log, checkouts, recordings, reports,
                        mistakes, sessions, docs, feed cascade""")
    yield asked
    accounts.close_db()


@pytest.fixture
def api(db):
    """All of core's API as served (without the riwayat's models: no recitation followed here)."""
    c = TestClient(core_app.create_app())
    c.asked = db
    return c


def give(uid, plan):
    with accounts.pool.connection() as conn:
        conn.execute("""insert into plan_grants (uid, plan, starts, ends, source) values (%s, %s, now() - interval '1 day',
                        now() + interval '29 days', 'staff')""", (uid, plan))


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
    assert len(found) >= 15
    for method, path in found:
        for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "staff-key"}, as_("a")):
            assert api.request(method, path, headers=headers).status_code == 401, (method, path, headers)
    assert api.get("/v1/staff/feed", headers={"Authorization": "Bearer staff-key"}).status_code == 200


def test_every_readers_route_needs_a_sign_in(api):
    found = [*routes(api.app, "/v1/me"), ("GET", "/v1/billing/quotes"), ("POST", "/v1/billing/checkout")]
    assert len(found) >= 15
    for method, path in found:
        assert api.request(method, path).status_code == 401, (method, path)


def test_another_readers_mistakes_are_not_theirs(api):
    give("b", "pro")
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
    assert api.post("/v1/billing/chargily", content=b"{" + b" " * (3 * limits.MB) + b"}").status_code == 413
    assert api.post("/v1/me/sessions", json={"sessions": []}, headers=as_("a")).status_code == 200  # the small: yes


def test_no_api_pages_and_safe_headers(api):
    for page in ("/docs", "/redoc", "/openapi.json"):
        assert api.get(page).status_code == 404
    h = api.get("/health").headers
    assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "DENY"


# --- recitations: too many at once, from another site, audio too fast

class Quiet:
    """The follow session, doing nothing (no model here)."""

    def __init__(self, core, send):
        self.inbox = queue.Queue()

    def run(self):
        while self.inbox.get()[0] != "close":
            pass


def test_recitations_at_once_from_one_address(monkeypatch):
    monkeypatch.setattr(limits, "MAX_SOCKETS_ADDRESS", 2)
    monkeypatch.setitem(core_app.cores, "warsh", object())
    monkeypatch.setattr(core_app, "FollowSession", Quiet)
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
    got = queue.Queue()
    app = FastAPI()

    @app.websocket("/r")
    async def r(socket: WebSocket):
        await socket.accept()
        await core_app.route(socket, got, judge.Relay("warsh", None, None), limits.Pace(rate=1.5, burst=2.0))

    with TestClient(app).websocket_connect("/r") as ws:
        ws.send_text("not json")  # let go
        ws.send_text("[1, 2]")  # not an object: let go
        ws.send_text(json.dumps({"type": "start", "audio": "int16"}))
        for _ in range(4):
            ws.send_bytes(SECOND)  # 4 s at once: 2 are taken, then the connection ends
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()
        assert e.value.code == 1008
    items = []
    while not got.empty():
        items.append(got.get())
    assert [k for k, _ in items if k == "control"] == ["control"]
    assert sum(len(a) for k, a in items if k == "audio") == 2 * 16000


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
    ok = [{"type": "stop"}, {"type": "seek", "word": 3}, {"type": "tracker", "device": False},
          {"type": "place", "t": 1.5, "w0": 3, "w1": 5}, {"type": "place", "t": 2, "w0": 3, "w1": 5, "found": True}]
    assert [judge.clean_control(m) for m in ok] == ok
    assert judge.clean_control({"type": "stop", "junk": "x" * 1000}) == {"type": "stop"}
    for bad in ({"type": "seek"}, {"type": "seek", "word": -1}, {"type": "seek", "word": "3"}, {"type": "seek", "word": True},
                {"type": "seek", "word": 10 ** 12}, {"type": "place", "t": "now", "w0": 1, "w1": 2},
                {"type": "place", "t": float("nan"), "w0": 1, "w1": 2}, {"type": "place", "t": 1, "w0": [1], "w1": 2},
                {"type": "tracker", "device": True}, {"type": "start"}, {"type": "eval", "code": "x"}, {}):
        assert judge.clean_control(bad) is None, bad


def test_control_messages_too_big_or_too_many_end_the_connection():
    # each is read (JSON) and kept in memory here; audio was paced, they were not
    def connect(texts):
        app = FastAPI()

        @app.websocket("/r")
        async def r(socket: WebSocket):
            await socket.accept()
            await core_app.route(socket, queue.Queue(), judge.Relay("warsh", None, None), limits.Pace(), texts=texts)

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


def test_a_phone_id_that_is_not_text_starts_no_error(api):
    from . import plans
    with accounts.pool.connection() as conn:
        conn.execute("insert into readers (uid) values ('p1'), ('p2'), ('p3') on conflict do nothing")
        for uid, phone in (("p1", ["a"]), ("p2", {"a": 1}), ("p3", 12345)):
            assert plans.start_trial(conn, uid, phone) is True  # as a phone that said nothing
        assert conn.execute("select count(*) from trials where phone is not null").fetchone()[0] == 0


def test_so_many_followed_here_at_once(monkeypatch):
    from . import session as follow
    monkeypatch.setattr(follow, "MAX_FOLLOW", 1)
    monkeypatch.setattr(follow, "_following", 0)

    def made(sent):  # a follow session without the model: what it does at start, rest and close
        s = FollowSession.__new__(FollowSession)
        s.on, s.send, s.inbox = False, sent.append, follow.Inbox()
        s.hearing = type("Hearing", (), {"begin": lambda self: None})()
        s.tracker = type("Tracker", (), {"start": lambda self, *a: None})()
        s.core = type("Core", (), {"sounds": type("Sounds", (), {"n_words": 10})()})()
        return s

    a_sent, b_sent = [], []
    a, b = made(a_sent), made(b_sent)
    a.handle("control", {"type": "start"})
    b.handle("control", {"type": "start"})
    assert a_sent == [{"type": "started"}] and b_sent == [{"type": "error", "message": "busy"}]
    a.handle("control", {"type": "rest"})  # a's ends: b's turn
    b.handle("control", {"type": "start"})
    assert b_sent[-1] == {"type": "started"}
    b.inbox.put(("close", None))  # the app went away: its place given back
    b.run()
    assert follow._following == 0


def followed(monkeypatch, sent, tracker):
    """A follow session without the model, with this tracker."""
    from . import session as follow
    monkeypatch.setattr(follow, "_following", 0)
    s = FollowSession.__new__(FollowSession)
    s.on, s.send, s.inbox, s.rest = False, sent.append, follow.Inbox(), __import__("numpy").zeros(0, "float32")
    s.hearing = type("Hearing", (), {"begin": lambda self: None, "feed": lambda self, pcm: [], "fed_s": 0.0,
                                     "segment_tokens": []})()
    s.tracker = tracker
    s.core = type("Core", (), {"sounds": type("Sounds", (), {"n_words": 10})()})()
    return s


def test_a_place_that_is_not_a_number_is_no_place(monkeypatch):
    # {"type": "start", "word": "x"} raised inside the tracker with the recitation already begun
    places = []
    tracker = type("Tracker", (), {"start": lambda self, word, *a: places.append(word),
                                   "seek": lambda self, word: places.append(word)})()
    sent = []
    s = followed(monkeypatch, sent, tracker)
    for word in ("x", True, 1.5, [3], {"w": 1}, None, 7):
        s.handle("control", {"type": "start", "word": word})
    for word in ("x", None, [1], 4):
        s.handle("control", {"type": "seek", "word": word})
    s.handle("control", {"type": "seek"})
    assert places == [None, None, None, None, None, None, 7, 4]
    assert all(m == {"type": "started"} for m in sent)


def test_a_problem_ends_the_recitation_and_is_logged_once(monkeypatch, capsys):
    # the same error at each next sound (ten a second, each with its traceback) would fill the log
    import numpy as np
    from . import session as follow

    def update(self, *a):
        raise RuntimeError("inside the tracker")

    sent = []
    s = followed(monkeypatch, sent, type("Tracker", (), {"start": lambda self, *a: None, "update": update})())
    s.inbox.put(("control", {"type": "start"}))
    for _ in range(30):
        s.inbox.put_audio(np.zeros(1600, np.float32))
    s.inbox.put(("close", None))
    s.run()
    assert sent == [{"type": "started"}, {"type": "error", "message": "server-error"}]
    assert capsys.readouterr().err.count("Traceback") == 1
    assert not s.on and follow._following == 0 and s.inbox.late == 0


def test_audio_the_server_cannot_keep_up_with_is_not_kept_without_end(monkeypatch):
    # nothing reads this inbox (a server too busy): the audio waiting in it is memory, 1.5 MB a second from the
    # sockets one address may open
    from . import session as follow
    monkeypatch.setattr(core_app, "MAX_LATE", 3)
    inbox = follow.Inbox()
    app = FastAPI()

    @app.websocket("/r")
    async def r(socket: WebSocket):
        await socket.accept()
        await core_app.route(socket, inbox, judge.Relay("warsh", None, None), limits.Pace(rate=100, burst=1000))

    with TestClient(app).websocket_connect("/r") as ws:
        ws.send_text(json.dumps({"type": "start", "audio": "int16"}))
        for _ in range(8):
            ws.send_bytes(SECOND)
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()
        assert e.value.code == 1013
    assert 3 < inbox.late <= 4


def test_errors_tell_the_client_nothing_of_the_server():
    from . import session as follow
    s = FollowSession.__new__(FollowSession)
    s.inbox, sent, s.on = follow.Inbox(), [], False
    s.send = sent.append

    def boom(kind, data):
        raise RuntimeError("/app/talqin/core/secret.py line 3")

    s.handle = boom
    s.inbox.put(("control", {"type": "start"}))
    s.inbox.put(("close", None))
    s.run()
    assert sent == [{"type": "error", "message": "server-error"}]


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
    b, client, _ = setup()
    with client.websocket_connect("/v1/riwayat/warsh/recite") as first:
        first.send_text(json.dumps(start("pro", who="u1")))
        assert first.receive_json()["type"] == "started"
        with client.websocket_connect("/v1/riwayat/warsh/recite") as second:
            second.send_text(json.dumps(start("pro", who="u1")))
            assert until(first, "following")[-1]["why"] == "elsewhere"
            assert second.receive_json()["type"] == "started"
            second.send_bytes(SECOND)
            assert until(second, "piece")[-1]["type"] == "piece"


def test_what_is_used_is_kept_as_it_goes(setup, monkeypatch):
    b, client, _ = setup()
    used = []

    async def reader(start):
        return judge.Who("u1", "pro", spent=lambda w, s: used.append((w, s)))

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
    give("g", "pro")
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


def test_the_judges_own_words_stay_inside(setup):
    # the judge tells its errors in full (for our own pages): an app is told only that there was one
    b, client, _ = setup()
    b.trouble = "KeyError('/app/talqin/session.py line 151')"
    with client.websocket_connect("/v1/riwayat/warsh/recite") as ws:
        ws.send_text(json.dumps(start("pro", who="u9")))
        assert until(ws, "error")[-1] == {"type": "error", "message": "server-error"}
    b.trouble = "busy"  # an error the apps know: as it is
    with client.websocket_connect("/v1/riwayat/warsh/recite") as ws:
        ws.send_text(json.dumps(start("pro", who="u9")))
        assert until(ws, "error")[-1] == {"type": "error", "message": "busy"}


def test_nothing_kept_when_the_disk_is_nearly_full(api, monkeypatch):
    give("m", "pro")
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
    give("m", "medium")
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


# --- payments

def checkout(api, uid, plan):
    r = api.post("/v1/billing/checkout", headers=as_(uid), json={"plan": plan, "back": "https://talqin.app/plans"})
    assert r.status_code == 200, r.text
    return r.json()["url"].split("/")[-2], r.json()["price"]


def test_two_upgrades_paid_give_what_was_paid_for(api):
    cid, price = checkout(api, "a", "basic")
    assert hook(api, cid, amount=price).status_code == 200
    (c1, p1), (c2, p2) = checkout(api, "a", "pro"), checkout(api, "a", "pro")  # two at once, at the upgrade's price
    assert p1 == p2 < billing.PRICES["pro"]
    assert hook(api, c1, amount=p1).status_code == 200
    assert hook(api, c2, amount=p2).status_code == 200
    with accounts.pool.connection() as conn:
        rows = conn.execute("""select starts, least(ended, ends) from plan_grants where uid = 'a' and plan = 'pro'
                               order by id""").fetchall()
    days = [(e - s).total_seconds() / 86400 for s, e in rows]
    assert days[0] == pytest.approx(30, abs=0.1)
    assert days[1] == pytest.approx(30 * p2 / billing.PRICES["pro"], abs=0.1)  # not another month for less


def test_the_same_payment_sent_twice_at_once_counts_once(api):
    cid, price = checkout(api, "a", "pro")
    codes = []
    threads = [threading.Thread(target=lambda: codes.append(hook(api, cid, amount=price).status_code)) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert codes == [200] * 4
    assert hook(api, cid, kind="checkout.failed", amount=price).status_code == 200  # late, out of order
    with accounts.pool.connection() as conn:
        assert conn.execute("select count(*) from plan_grants where ref = %s", (cid,)).fetchone()[0] == 1
        assert conn.execute("select status from checkouts where id = %s", (cid,)).fetchone()[0] == "paid"


def signed_in(uid, email):
    now = int(time.time())
    t = jwt.encode({"iss": f"https://securetoken.google.com/{accounts.PROJECT}", "aud": accounts.PROJECT, "sub": uid,
                    "iat": now, "exp": now + 3600, "email": email}, KEY, algorithm="RS256", headers={"kid": "test"})
    return {"Authorization": f"Bearer {t}"}


def test_test_mode_pays_only_for_testers(api, monkeypatch):
    monkeypatch.setattr(billing, "MODE", "test")
    assert api.get("/v1/billing/quotes", headers=as_("x")).json()["open"] is False  # test mode, not a tester
    r = api.post("/v1/billing/checkout", headers=as_("x"), json={"plan": "pro"})
    assert (r.status_code, r.json()["detail"]) == (503, "payment opens soon")  # the test page would pay without money
    give("x", "basic")  # a tester: a plan given by the staff
    assert api.get("/v1/billing/quotes", headers=as_("x")).json()["open"] is True
    assert api.post("/v1/billing/checkout", headers=as_("x"), json={"plan": "pro"}).status_code == 200
    monkeypatch.setattr(billing, "TESTERS", {"y@example.com"})
    y = signed_in("y", "Y@example.com")
    assert api.post("/v1/billing/checkout", headers=y, json={"plan": "pro"}).status_code == 200  # a tester by email
    monkeypatch.setattr(billing, "MODE", "live")
    assert api.post("/v1/billing/checkout", headers=as_("z"), json={"plan": "pro"}).status_code == 200  # live: all


def test_checkouts_asked_without_end(api, monkeypatch):
    monkeypatch.setattr(billing, "PER_HOUR", 3)
    for _ in range(3):
        checkout(api, "a", "pro")
    assert api.post("/v1/billing/checkout", headers=as_("a"), json={"plan": "pro"}).status_code == 429


@pytest.mark.parametrize("url, ok", [
    ("https://talqin.app/plans", True), ("https://web.talqin.app/x?y=1", True), ("talqin://plan", True),
    ("https://talqin.app.evil.example/plans", False), ("https://talqin.app@evil.example/", False),
    ("https://evil.example/?https://talqin.app", False), ("http://talqin.app/plans", False),
    ("https://talqin.app:8443/", False), ("javascript:alert(1)//https://talqin.app", False), ("", False),
    ("//evil.example", False)])
def test_back_after_paying_only_to_our_pages(url, ok):
    assert billing.back_ok(url) is ok


def test_an_evil_way_back_is_not_given_to_chargily(api):
    r = api.post("/v1/billing/checkout", headers=as_("a"), json={"plan": "pro", "back": "https://talqin.app.evil.example/"})
    assert r.status_code == 200 and api.asked[-1][1]["success_url"] == billing.BACK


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
