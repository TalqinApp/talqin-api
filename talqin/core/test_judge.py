"""Mistake checking relayed to the judge (judge.py, and app.py's route): with the real line (line.py) and a fake judge
that answers a piece of 2 words per second of audio. What the app receives, what reaches the judge, the line, the
limits, and the judge going away.

Run:  python -m pytest talqin/core/test_judge.py
"""
import asyncio
import json
import queue
import threading

import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from websockets.asyncio.server import serve

import numpy as np

from . import app as core_app
from . import judge, mistakes
from .line import Line

KEY = "staff-key"
SECOND = b"\0\0" * 16000  # a second of 16-bit audio
OK = {"ok": True, "gpu_c": 50, "cpu_c": 50, "refusing": []}


class Back:
    """The fake judge and the line, in a loop of their own (as on other machines)."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.judged = []  # per judge connection: {"start", "seconds", "controls", "order"}
        self.drop = False  # the judge goes away after "started"
        self.trouble = None  # an error the judge tells after "started", in its own words

    def run(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(10)

    async def judge_conn(self, ws):
        got = {"start": None, "seconds": 0.0, "controls": [], "order": []}
        self.judged.append(got)
        next_piece = 1.0
        async for m in ws:
            if isinstance(m, bytes):
                got["seconds"] += len(m) / 2 / 16000
                got["order"].append("audio")
                while got["seconds"] >= next_piece - 1e-9:
                    t = next_piece - 1
                    next_piece += 1
                    await ws.send(json.dumps({"type": "piece", "t0": t, "t1": t + 1, "w0": 5, "w1": 6,
                                              "words": [{"w": 5, "v": "ok", "t0": t, "t1": t + 0.2},
                                                        {"w": 6, "v": "letter", "t0": t + 0.4, "t1": t + 0.7,
                                                         "exp": "a", "got": "b"}]}))
                continue
            c = json.loads(m)
            got["order"].append(c["type"])
            if c["type"] == "start":
                got["start"] = c
                await ws.send(json.dumps({"type": "started"}))
                if self.trouble:
                    await ws.send(json.dumps({"type": "error", "message": self.trouble}))
                if self.drop:
                    await ws.close()
                    return
            elif c["type"] == "stop":
                await ws.send(json.dumps({"type": "done"}))
            else:
                got["controls"].append(c)

    async def start(self, **kw):
        server = await serve(self.judge_conn, "127.0.0.1", 0)
        self.judge_port = server.sockets[0].getsockname()[1]
        self.line = Line(f"ws://127.0.0.1:{self.judge_port}", health=lambda: OK, every_s=0.05, **kw)
        line_server, self.watching = await self.line.serve("127.0.0.1", 0)
        self.line_port = line_server.sockets[0].getsockname()[1]
        for _ in range(100):
            if self.line.up:
                break
            await asyncio.sleep(0.01)
        self.servers = [server, line_server]

    async def stop(self):
        self.watching.cancel()
        for s in self.servers:
            s.close()


@pytest.fixture
def setup(monkeypatch):
    backs = []

    def make(**kw):
        b = Back()
        b.run(b.start(**kw))
        backs.append(b)
        monkeypatch.setattr(judge, "LINE", f"127.0.0.1:{b.line_port}")
        monkeypatch.setattr(judge, "STAFF", KEY)
        inboxes = []
        app = FastAPI()

        @app.websocket("/v1/riwayat/{rid}/recite")
        async def recite(socket: WebSocket, rid: str):  # as core's, with a plain queue for the follow session
            await socket.accept()
            lock = asyncio.Lock()

            async def say_text(text):
                async with lock:
                    await socket.send_text(text)

            async def say(msg):
                await say_text(json.dumps(msg))

            inbox = queue.Queue()
            inboxes.append(inbox)
            await core_app.route(socket, inbox, judge.Relay(rid, say, say_text))

        return b, TestClient(app), inboxes

    yield make
    for b in backs:
        b.run(b.stop())


def start(plan="pro", who="t1", **test):
    return {"type": "start", "source": "mic", "word": 10, "check": True, "tracker": "device", "audio": "int16",
            "app": "1.3.0", "test": {"key": KEY, "who": who, "plan": plan, **test}}


def until(ws, kind):
    """Messages until one of this kind; all of them."""
    seen = []
    while True:
        m = ws.receive_json()
        seen.append(m)
        if m["type"] == kind:
            return seen


def test_a_recitation_judged(setup):
    b, client, _ = setup()
    with client.websocket_connect("/v1/riwayat/warsh/recite") as ws:
        ws.send_text(json.dumps(start()))
        assert ws.receive_json() == {"type": "started"}  # the judge's own
        for _ in range(20):
            ws.send_bytes(SECOND[:3200])  # 0.1 s
        ws.send_text(json.dumps({"type": "place", "t": 1.5, "w0": 10, "w1": 11}))
        seen = until(ws, "piece") + until(ws, "piece")
        ws.send_text(json.dumps({"type": "stop"}))
        until(ws, "done")
    assert [m["type"] for m in seen] == ["piece", "piece"]
    got = b.judged[0]
    assert got["seconds"] == pytest.approx(2.0)
    assert "test" not in got["start"] and "app" not in got["start"] and got["start"]["audio"] == "int16"
    assert got["controls"] == [{"type": "place", "t": 1.5, "w0": 10, "w1": 11}]


def test_waiting_in_line_keeps_what_was_said(setup):
    b, client, _ = setup(places=1, kept=0, overflow_after=10, trial_wait=10)
    with client.websocket_connect("/v1/riwayat/warsh/recite") as a:
        a.send_text(json.dumps(start("pro")))
        assert a.receive_json()["type"] == "started"
        with client.websocket_connect("/v1/riwayat/warsh/recite") as t:
            t.send_text(json.dumps(start("trial", who="t2")))
            q = t.receive_json()
            assert q["type"] == "queue" and q["position"] == 1
            for _ in range(25):
                t.send_bytes(SECOND[:3200])
            t.send_text(json.dumps({"type": "seek", "word": 12}))
            a.send_text(json.dumps({"type": "stop"}))
            until(a, "done")  # a's place comes free: the trial's turn
            assert t.receive_json()["type"] == "started"
            t.send_bytes(SECOND[:16000])
            t.send_text(json.dumps({"type": "stop"}))
            until(t, "done")
    got = b.judged[1]
    assert got["seconds"] == pytest.approx(3.0)
    assert got["order"][0] == "start" and got["order"][1:26] == ["audio"] * 25 and got["order"][26] == "seek"


def test_full_when_no_place_comes(setup):
    b, client, _ = setup(places=1, kept=0, overflow_after=0.3)
    with client.websocket_connect("/v1/riwayat/warsh/recite") as a:
        a.send_text(json.dumps(start("pro")))
        assert a.receive_json()["type"] == "started"
        with client.websocket_connect("/v1/riwayat/warsh/recite") as p:
            p.send_text(json.dumps(start("medium", who="t2")))
            assert until(p, "following")[-1] == {"type": "following", "why": "full"}


def test_the_plans_words_run_out(setup):
    b, client, _ = setup()
    with client.websocket_connect("/v1/riwayat/warsh/recite") as ws:
        ws.send_text(json.dumps(start("basic", words=3)))
        assert ws.receive_json()["type"] == "started"
        for _ in range(3):
            ws.send_bytes(SECOND)
        seen = until(ws, "following")
    assert [m["type"] for m in seen] == ["piece", "piece", "following"] and seen[-1]["why"] == "limit"


def test_the_plans_hours_run_out(setup):
    b, client, _ = setup()
    with client.websocket_connect("/v1/riwayat/warsh/recite") as ws:
        ws.send_text(json.dumps(start("medium", seconds=1.5)))
        assert ws.receive_json()["type"] == "started"
        for _ in range(20):
            ws.send_bytes(SECOND[:3200])
        assert until(ws, "following")[-1]["why"] == "limit"


def test_the_judge_goes_away(setup):
    b, client, _ = setup()
    b.drop = True
    with client.websocket_connect("/v1/riwayat/warsh/recite") as ws:
        ws.send_text(json.dumps(start()))
        assert ws.receive_json()["type"] == "started"
        assert ws.receive_json() == {"type": "following", "why": "down"}


def test_old_apps_and_readers_without_a_plan(setup):
    b, client, inboxes = setup()
    with client.websocket_connect("/v1/riwayat/warsh/recite") as ws:
        old = {"type": "start", "word": 3, "check": True}  # 1.2.0: as before, the follow session answers it
        ws.send_text(json.dumps(old))
        ws.send_text(json.dumps({"type": "start", "word": 3, "check": True, "app": "1.3.0"}))
        assert ws.receive_json() == {"type": "following", "why": "plan"}
    got = []
    while not inboxes[0].empty():
        got.append(inboxes[0].get())
    assert got[0] == ("control", old) and ("control", {"type": "rest"}) in got
    assert b.judged == []


def test_closed_for_now(setup, monkeypatch):
    """TALQIN_MISTAKES=soon: no reader checks (the apps are told it is coming soon), the staff's test readers do."""
    b, client, inboxes = setup()
    monkeypatch.setattr(judge, "MISTAKES", "soon")
    assert judge.can_check("1.3.2") is False
    assert judge.soon()
    with client.websocket_connect("/v1/riwayat/warsh/recite") as ws:
        reader = {"type": "start", "word": 3, "check": True, "app": "1.3.2"}
        ws.send_text(json.dumps(reader))  # answered by the follow session: "mistakes-unavailable"
        ws.send_text(json.dumps(start()))
        assert ws.receive_json() == {"type": "started"}  # the staff's test reader: judged
        ws.send_text(json.dumps({"type": "stop"}))
        until(ws, "done")
    assert inboxes[0].get() == ("control", reader)
    assert len(b.judged) == 1
    monkeypatch.setattr(judge, "MISTAKES", "open")  # open again: as before
    assert judge.can_check("1.3.2") is True


def test_no_line_no_checking(setup, monkeypatch):
    b, client, _ = setup()
    monkeypatch.setattr(judge, "LINE", "127.0.0.1:1")  # nothing there
    with client.websocket_connect("/v1/riwayat/warsh/recite") as ws:
        ws.send_text(json.dumps(start()))
        assert ws.receive_json() == {"type": "following", "why": "busy"}


def test_versions():
    assert judge.new_enough("1.3.0") and judge.new_enough("1.3.0+3003") and judge.new_enough("1.10.0")
    assert not judge.new_enough("1.2.0") and not judge.new_enough("") and not judge.new_enough(None)
    assert not judge.new_enough("beta")


def test_pros_mistakes_are_kept(setup, monkeypatch):
    b, client, _ = setup()
    kept = []
    monkeypatch.setattr(mistakes, "save", lambda uid, riwayah, items: kept.extend((uid, riwayah, *i) for i in items))
    audio = (np.arange(2 * 16000) % 30000).astype("<i2").tobytes()  # each sample says where it is
    for plan in ("medium", "pro"):
        with client.websocket_connect("/v1/riwayat/warsh/recite") as ws:
            ws.send_text(json.dumps(start(plan)))
            assert ws.receive_json()["type"] == "started"
            for i in range(0, len(audio), 3200):
                ws.send_bytes(audio[i:i + 3200])
            ws.send_text(json.dumps({"type": "stop"}))
            until(ws, "done")
    assert [(k[0], k[1], k[2], k[3]) for k in kept] == [("test:t1", "warsh", 6, "letter")] * 2  # Pro only
    first = kept[0][6]
    assert first[0] == int((0.4 - mistakes.PAD_S) * 16000)  # the word's audio, from where the judge heard it
    assert kept[1][6][0] == int((1.4 - mistakes.PAD_S) * 16000)


def test_what_was_used_is_kept_when_the_app_goes_at_once(setup, monkeypatch):
    b, client, _ = setup()
    used = []

    async def reader(start):
        return judge.Who("u1", "basic", left_words=3, spent=lambda w, s: used.append((w, s)))

    monkeypatch.setattr(judge, "may_check", reader)
    with client:  # the server's loop goes on after the app's socket (as uvicorn's does)
        with client.websocket_connect("/v1/riwayat/warsh/recite") as ws:
            ws.send_text(json.dumps(start()))
            assert ws.receive_json()["type"] == "started"
            for _ in range(3):
                ws.send_bytes(SECOND)
            assert until(ws, "following")[-1]["why"] == "limit"
        # the app went away at once: the words and seconds are kept all the same
        for _ in range(100):
            if used:
                break
            b.run(asyncio.sleep(0.05))
    assert used and used[0][0] >= 3 and used[0][1] >= 2
