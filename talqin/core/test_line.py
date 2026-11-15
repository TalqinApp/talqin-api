"""The waiting line (line.py): who gets a place and when, what the others are told, the judge's health and the heat
brake. Short waits instead of the real 20 s and 2 min.

Run:  python -m pytest talqin/core/test_line.py
"""
import asyncio
import json

from .line import Line

OK = {"ok": True, "gpu_c": 50, "cpu_c": 55, "refusing": []}


async def serve(**kw):
    kw.setdefault("health", lambda: OK)
    kw.setdefault("every_s", 0.05)
    line = Line("ws://judge", **kw)
    server, watching = await line.serve("127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    for _ in range(100):  # its first health check
        if line.up:
            break
        await asyncio.sleep(0.01)
    return line, server, watching, port


class Reader:
    """A worker asking for a place for one reader (each a reader of their own, unless who says)."""
    n = 0

    async def ask(self, port, rank, who=None):
        Reader.n += 1
        self.r, self.w = await asyncio.open_connection("127.0.0.1", port)
        self.w.write((json.dumps({"want": "place", "rank": rank, "who": who or f"r{Reader.n}", "plan": "x"}) + "\n").encode())
        await self.w.drain()
        return self

    async def next(self, timeout=2):
        raw = await asyncio.wait_for(self.r.readline(), timeout)
        return json.loads(raw) if raw else None

    async def until(self, kind, timeout=2):
        """Messages until one of this kind (queue messages skipped); returns it."""
        while True:
            m = await self.next(timeout)
            if m is None or m["type"] == kind:
                return m

    def leave(self):
        self.w.close()


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 20))


def test_the_best_rank_first_and_places_kept():
    async def go():
        line, server, watching, port = await serve(places=2, kept=1)
        a = await Reader().ask(port, 0)
        assert (await a.until("go"))["url"] == "ws://judge"
        b = await Reader().ask(port, 2)  # the trial: only places - kept = 1, in use
        assert (await b.next())["type"] == "queue"
        c = await Reader().ask(port, 0)  # Medium or Pro: the kept place
        assert (await c.until("go"))["type"] == "go"
        assert line.used == 2
        await asyncio.sleep(0.1)
        assert line.status()["waiting"] == [0, 0, 1]
        a.leave()
        await asyncio.sleep(0.2)
        assert line.used == 1 and line.status()["waiting"] == [0, 0, 1]  # c holds the one place the trial may use
        c.leave()
        assert (await b.until("go"))["type"] == "go"
        server.close()
        watching.cancel()
    run(go())


def test_a_place_comes_back_when_the_worker_closes():
    async def go():
        line, server, watching, port = await serve(places=1, kept=0)
        a = await Reader().ask(port, 0)
        await a.until("go")
        b = await Reader().ask(port, 1)
        q = await b.next()
        assert q == {"type": "queue", "position": 1, "wait_s": q["wait_s"]} and q["wait_s"] >= 5
        a.leave()
        assert (await b.until("go"))["type"] == "go"
        b.leave()
        await asyncio.sleep(0.1)
        assert line.used == 0 and line.waiting == []
        server.close()
        watching.cancel()
    run(go())


def test_positions_follow_the_ranks():
    async def go():
        line, server, watching, port = await serve(places=1, kept=0, trial_wait=5, overflow_after=5)
        a = await Reader().ask(port, 0)
        await a.until("go")
        t = await Reader().ask(port, 2)
        assert (await t.next())["position"] == 1
        b = await Reader().ask(port, 1)  # Basic comes before the trial
        assert (await b.next())["position"] == 1
        assert (await t.next())["position"] == 2  # told again: one more before them
        a.leave()
        assert (await b.until("go"))["type"] == "go"
        server.close()
        watching.cancel()
    run(go())


def test_full_and_busy_after_waiting_too_long():
    async def go():
        line, server, watching, port = await serve(places=1, kept=0, overflow_after=0.3, trial_wait=0.6)
        a = await Reader().ask(port, 0)
        await a.until("go")
        p = await Reader().ask(port, 0)
        t = await Reader().ask(port, 2)
        assert (await p.until("full"))["type"] == "full"  # Medium or Pro: RunPod later; "full" for now
        assert (await t.until("busy"))["type"] == "busy"
        assert line.used == 1
        server.close()
        watching.cancel()
    run(go())


def test_no_judge_no_wait():
    async def go():
        line, server, watching, port = await serve(health=lambda: (_ for _ in ()).throw(OSError("no answer")))
        assert not line.up
        assert (await (await Reader().ask(port, 1)).next())["type"] == "full"
        assert (await (await Reader().ask(port, 2)).next())["type"] == "busy"
        server.close()
        watching.cancel()
    run(go())


def test_a_refusing_judge_gives_no_place():
    async def go():
        line, server, watching, port = await serve(health=lambda: {**OK, "refusing": ["draining"]},
                                                   overflow_after=0.3)
        assert line.up and line.places == 0
        assert (await (await Reader().ask(port, 0)).until("full"))["type"] == "full"
        server.close()
        watching.cancel()
    run(go())


def test_status():
    async def go():
        line, server, watching, port = await serve(places=3, kept=1)
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.write(b'{"want": "status"}\n')
        st = json.loads(await r.readline())
        assert st["up"] and st["places"] == 3 and st["used"] == 0 and st["waiting"] == [0, 0, 0]
        assert st["gpu_c"] == 50 and st["brake"] is False
        server.close()
        watching.cancel()
    run(go())


def test_down_after_three_failures_and_told_once():
    told = []

    async def go():
        line = Line("ws://judge", alert_after=120, health=lambda: None)
        line.say = told.append  # what would go to Discord
        line.saw(OK, now=0)
        assert line.up
        line.saw(None, now=10)
        line.saw(None, now=20)
        assert line.up  # two failures: still up
        line.saw(None, now=30)
        assert not line.up and told == []
        line.saw(None, now=129)
        assert told == []  # not two minutes yet (failing since 10)
        line.saw(None, now=131)
        line.saw(None, now=141)
        assert len(told) == 1 and "not answered for 2 min" in told[0]
        line.saw(OK, now=150)
        assert line.up and len(told) == 2 and "answers again" in told[1]
    run(go())


def test_a_short_outage_is_not_told():
    told = []

    async def go():
        line = Line("ws://judge", health=lambda: None)
        line.say = told.append
        line.saw(OK, now=0)
        for t in (10, 20, 30, 40):
            line.saw(None, now=t)
        line.saw(OK, now=50)
        assert told == [] and line.up
    run(go())


def test_the_heat_brake():
    async def go():
        line = Line("ws://judge", places=10, heat_places=6, cool_s=60)
        line.saw({**OK, "gpu_c": 70}, now=0)
        assert line.places == 10
        line.saw({**OK, "gpu_c": 77}, now=10)
        assert line.brake and line.places == 6
        line.saw({**OK, "gpu_c": 73, "cpu_c": 70}, now=20)  # not cool enough yet
        assert line.brake
        line.saw({**OK, "gpu_c": 72, "cpu_c": 74}, now=30)
        line.saw({**OK, "gpu_c": 71, "cpu_c": 70}, now=60)
        assert line.brake  # cool for 30 s only
        line.saw({**OK, "gpu_c": 71, "cpu_c": 70}, now=90)
        assert not line.brake and line.places == 10
        line.saw({**OK, "cpu_c": 79}, now=100)  # the CPU too
        assert line.brake
    run(go())
