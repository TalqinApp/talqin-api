"""The waiting line for mistake checking: one process for all of core's workers (the compose service "line"). At most
JUDGE_PLACES recitations are judged at once; the others wait: Medium and Pro first (rank 0), then Basic (1), then the
trial (2), first come first served inside each. Basic and the trial use at most JUDGE_PLACES - JUDGE_KEPT places, so
a Medium or Pro reader finds one quickly. The line also watches the judge (GET /v1/health every 10 s, down after 3
failures), takes fewer at once while it is hot (the heat brake), and tells Discord when the judge has been down for 2
minutes, and when it is back.

A worker (judge.py) asks for a place over TCP, one JSON line each way:

  {"want": "place", "rank": 0 | 1 | 2, "who": "...", "plan": "pro"}
    -> {"type": "queue", "position": n, "wait_s": s}  while waiting (again when the position changes)
    -> {"type": "go", "url": "ws://10.0.0.2:8791"}   a place, kept until the worker closes the connection
    -> {"type": "full"}   ranks 0 and 1: no place within OVERFLOW_AFTER seconds, or no judge (overflow())
    -> {"type": "busy"}   the trial: no place within TRIAL_WAIT seconds, or no judge
    -> {"type": "replaced"}   the same "who" asked again (another recitation of the same account): one place, or one
                              wait, per account, for the newest; this connection is closed
  {"want": "status"} -> {"up", "places", "used", "waiting", "brake", "refusing", "gpu_c", "cpu_c"}

Run:  python -m talqin.core.line
Settings: JUDGE_URL (ws://10.0.0.2:8791; none: no judge), JUDGE_PLACES (10), JUDGE_KEPT (2), OVERFLOW_AFTER (120),
TRIAL_WAIT (120), HEAT_PLACES (6), LINE_PORT (8200), DISCORD_WEBHOOK_ALERTS, JUDGE_ALERTS (1; 0: the judge down is
not told on Discord, as while mistake detection is closed).
"""
import asyncio
import json
import math
import os
import signal
import time
import urllib.request

RANKS = 3


def log(**k):
    print(json.dumps({"t": time.strftime("%Y-%m-%d %H:%M:%S"), **k}, ensure_ascii=False), flush=True)


def fetch_health(url):
    """The judge's GET /v1/health (url: its ws:// address); raises when it does not answer."""
    http = url.replace("ws://", "http://", 1).replace("wss://", "https://", 1).rstrip("/")
    with urllib.request.urlopen(f"{http}/v1/health", timeout=5) as r:
        return json.load(r)


def post_alert(webhook, text):
    """A message to the Discord alerts channel (as deploy/alert.sh)."""
    body = json.dumps({"content": text[:1900]}).encode()
    req = urllib.request.Request(webhook, body, {"Content-Type": "application/json", "User-Agent": "talqin-line"})
    urllib.request.urlopen(req, timeout=20).close()


class Waiter:
    def __init__(self, rank, fut):
        self.rank, self.fut, self.t0 = rank, fut, time.monotonic()


class Line:
    def __init__(self, url, places=10, kept=2, overflow_after=20.0, trial_wait=120.0, heat_places=6,
                 heat_on=(77, 79), heat_off=(72, 74), cool_s=60.0, every_s=10.0, fails_down=3, alert_after=120.0,
                 health=None, alert=None):
        self.url = url
        self.most, self.kept, self.heat_places = places, kept, heat_places
        self.overflow_after, self.trial_wait = overflow_after, trial_wait
        self.heat_on, self.heat_off, self.cool_s = heat_on, heat_off, cool_s
        self.every_s, self.fails_down, self.alert_after = every_s, fails_down, alert_after
        self.health = health or (lambda: fetch_health(self.url))  # blocking: run in a thread
        self.alert = alert  # f(text), blocking; None: no alerts
        self.up = False  # the judge answers (unknown at the start: down until its first answer)
        self.refusing = []  # the judge's reasons to refuse new recitations (hot, draining): no place meanwhile
        self.last = {}  # its last health answer
        self.fails, self.failing_since, self.alerted = 0, None, False
        self.brake, self.cool_since = False, None
        self.waiting = []  # Waiters, in arrival order
        self.used = 0  # places given and not yet given back
        self.holders = {}  # who -> the connection of their place or wait: one per account
        self.hold_s = 240.0  # how long a place is kept, on average (for the wait shown)

    # -- places

    @property
    def places(self):
        if not self.up or self.refusing:
            return 0
        return min(self.most, self.heat_places) if self.brake else self.most

    def limit(self, rank):
        """How many places may be in use for a reader of this rank to get one."""
        return self.places if rank == 0 else self.places - self.kept

    def order(self):
        return sorted((w for w in self.waiting if not w.fut.done()), key=lambda w: (w.rank, w.t0))

    def dispatch(self):
        """Gives the free places, best rank first; the first in line who cannot have one stops the others too."""
        while True:
            line = self.order()
            if not line or self.used >= self.limit(line[0].rank):
                return
            self.used += 1
            line[0].fut.set_result(True)

    def position(self, w):
        line = self.order()
        return line.index(w) + 1 if w in line else 0

    def wait_s(self, position):
        """About how long until a place: a place comes free every hold_s / places seconds."""
        s = position * self.hold_s / max(1, self.places or self.most)
        return max(5, 5 * math.ceil(s / 5))

    def overflow(self, rank):
        """No place for this reader. Ranks 0 and 1 go to RunPod here, once it is there; for now "full"."""
        return "full" if rank < 2 else "busy"

    async def place(self, reader, writer, rank, who, plan):
        """A worker asks for a place: the answers as the module says. The place, once given, is kept until the worker
        closes the connection."""
        def send(msg):
            writer.write((json.dumps(msg) + "\n").encode())

        t0 = time.monotonic()
        if not self.up:
            send({"type": self.overflow(rank)})
            log(event="place", who=who, plan=plan, rank=rank, result=self.overflow(rank), why="judge down")
            return
        if who:
            old = self.holders.get(who)
            if old is not None:  # the same account's other recitation: the newest has it
                try:
                    old.write(b'{"type": "replaced"}\n')
                    old.close()
                except Exception:
                    pass
            self.holders[who] = writer
        w = Waiter(rank, asyncio.get_running_loop().create_future())
        self.waiting.append(w)
        self.dispatch()
        gone = asyncio.ensure_future(reader.read(1))  # the worker closed: the reader left, or is done
        deadline = t0 + (self.overflow_after if rank < 2 else self.trial_wait)
        got, result, shown, waited, held = False, "left", None, 0.0, 0.0
        try:
            while not w.fut.done():
                pos = self.position(w)
                if pos != shown:
                    shown = pos
                    send({"type": "queue", "position": pos, "wait_s": self.wait_s(pos)})
                    await writer.drain()
                left = deadline - time.monotonic()
                if left <= 0 or not self.up:
                    result = self.overflow(rank)
                    send({"type": result})
                    break
                done, _ = await asyncio.wait({w.fut, gone}, timeout=min(1.0, left))
                if gone in done:
                    break
            waited = time.monotonic() - t0
            if w.fut.done() and not w.fut.cancelled():  # a place (perhaps in the same instant as leaving)
                got = True
                if not gone.done():
                    result = "judged"
                    send({"type": "go", "url": self.url})
                    await writer.drain()
                    await gone
                    held = time.monotonic() - t0 - waited
                    self.hold_s = 0.9 * self.hold_s + 0.1 * held
        finally:
            gone.cancel()
            if not w.fut.done():
                w.fut.cancel()
            self.waiting.remove(w)
            if got:
                self.used -= 1
            if who and self.holders.get(who) is writer:
                del self.holders[who]
            self.dispatch()
            log(event="place", who=who, plan=plan, rank=rank, result=result, waited=round(waited, 1),
                held=round(held, 1))

    def status(self):
        counts = [0] * RANKS
        for w in self.order():
            counts[w.rank] += 1
        return {"up": self.up, "places": self.places, "used": self.used, "waiting": counts, "brake": self.brake,
                "refusing": self.refusing, "gpu_c": self.last.get("gpu_c"), "cpu_c": self.last.get("cpu_c")}

    # -- the judge's health

    def saw(self, h, now=None):
        """One health check: h, the judge's answer, or None when it did not answer."""
        now = time.monotonic() if now is None else now
        if h is not None and h.get("ok"):
            self.fails, self.failing_since = 0, None
            self.last, self.refusing = h, list(h.get("refusing") or [])
            if not self.up:
                self.up = True
                log(event="judge", up=True)
                if self.alerted:
                    self.alerted = False
                    self.say("✅ The judge (mistake checking) answers again.")
            self.heat(h.get("gpu_c"), h.get("cpu_c"), now)
        else:
            self.fails += 1
            if self.failing_since is None:
                self.failing_since = now
            if self.up and self.fails >= self.fails_down:
                self.up = False
                log(event="judge", up=False)
            if not self.up and self.url and not self.alerted and now - self.failing_since >= self.alert_after:
                self.alerted = True
                self.say(f"⚠️ The judge (mistake checking) has not answered for {round((now - self.failing_since) / 60)}"
                         " min: readers get following only.")
        self.dispatch()

    def heat(self, gpu, cpu, now):
        """The heat brake: fewer places from GPU 77 C or CPU 79 C, until both are under 72 / 74 C for a minute."""
        g, c = gpu or 0, cpu or 0
        if not self.brake:
            if g >= self.heat_on[0] or c >= self.heat_on[1]:
                self.brake, self.cool_since = True, None
                log(event="brake", on=True, gpu_c=gpu, cpu_c=cpu)
        elif g <= self.heat_off[0] and c <= self.heat_off[1]:
            self.cool_since = self.cool_since if self.cool_since is not None else now
            if now - self.cool_since >= self.cool_s:
                self.brake = False
                log(event="brake", on=False, gpu_c=gpu, cpu_c=cpu)
        else:
            self.cool_since = None

    def say(self, text):
        log(event="alert", text=text)
        if self.alert:
            asyncio.get_running_loop().run_in_executor(None, self._alert, text)

    def _alert(self, text):
        try:
            self.alert(text)
        except Exception as ex:
            log(event="alert-failed", error=repr(ex)[:200])

    async def watch(self):
        while True:
            h = None
            if self.url:
                try:
                    h = await asyncio.to_thread(self.health)
                except Exception:
                    h = None
            self.saw(h)
            await asyncio.sleep(self.every_s)

    # -- the server

    async def client(self, reader, writer):
        try:
            req = json.loads(await asyncio.wait_for(reader.readline(), 10))
            if req.get("want") == "status":
                writer.write((json.dumps(self.status()) + "\n").encode())
                await writer.drain()
            elif req.get("want") == "place":
                rank = min(RANKS - 1, max(0, int(req.get("rank", RANKS - 1))))
                await self.place(reader, writer, rank, str(req.get("who", ""))[:80], str(req.get("plan", ""))[:20])
        except Exception as ex:
            if not isinstance(ex, (ConnectionError, asyncio.IncompleteReadError)):
                log(event="error", error=repr(ex)[:200])
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def serve(self, host="0.0.0.0", port=8200):
        server = await asyncio.start_server(self.client, host, port)
        watching = asyncio.ensure_future(self.watch())
        return server, watching


def from_env():
    e = os.environ.get
    webhook = e("DISCORD_WEBHOOK_ALERTS", "") if e("JUDGE_ALERTS", "1") != "0" else ""
    return Line(e("JUDGE_URL", "").strip(), places=int(e("JUDGE_PLACES", "10")), kept=int(e("JUDGE_KEPT", "2")),
                overflow_after=float(e("OVERFLOW_AFTER", "120")), trial_wait=float(e("TRIAL_WAIT", "120")),
                heat_places=int(e("HEAT_PLACES", "6")),
                alert=(lambda text: post_alert(webhook, text)) if webhook else None)


async def main():
    line = from_env()
    server, watching = await line.serve(port=int(os.environ.get("LINE_PORT", "8200")))
    log(event="start", judge=line.url or None, places=line.most, kept=line.kept)
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    await stop.wait()
    watching.cancel()
    server.close()


if __name__ == "__main__":
    asyncio.run(main())
