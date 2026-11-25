"""Mistake checking, relayed: a recitation that asks for it ("check": true in its start message) is judged by the judge
(talqin.api, on a GPU at home through the tunnel), not here. The worker asks the line (line.py) for a place, tells the
reader their place in line meanwhile, keeps what they recite while they wait (up to 2 minutes), then passes everything
both ways: the reader's messages and audio to the judge, the judge's messages back.

Who may check, and how much, is decided by may_check() (plans.py once the plans are there). Messages to the app besides
the judge's own (docs/protocol.md):
  {"type": "queue", "position": n, "wait_s": s}   waiting for a place
  {"type": "following", "why": ...}               this recitation is not judged (or no longer): the reader goes on
                                                  following; why: "busy" (a long line), "full" (no place: RunPod later),
                                                  "down" (the judge stopped answering), "limit" (the plan's words or
                                                  hours are used up; "resets": when), "plan", "sign-in", "elsewhere"
                                                  (the same account began a checking recitation elsewhere: one at a
                                                  time per account, the newest)
What a recitation uses is kept for the plan as it goes (every FLUSH_S seconds) and at its end.

Settings: TALQIN_LINE (line:8200; none: no checking here), TALQIN_CHECK_APP (1.3.0: older apps never check here),
TALQIN_MISTAKES (open; soon: closed to readers while the models are improved, the apps say it is coming soon; the
staff's test readers still check, and the judge's own pages are not this server's).
websockets (the judge's client) comes with uvicorn[standard].
"""
import asyncio
import hmac
import json
import os
import socket as sockets
import time

import websockets
from websockets.asyncio.client import connect

LINE = os.environ.get("TALQIN_LINE", "")
CHECK_APP = os.environ.get("TALQIN_CHECK_APP", "1.3.0")
STAFF = os.environ.get("TALQIN_STAFF_TOKEN", "")
MISTAKES = os.environ.get("TALQIN_MISTAKES", "open")  # "soon": closed to readers for now (soon())
RANK = {"pro": 0, "medium": 0, "basic": 1, "trial": 2}
KEEP_S = 150  # audio kept while waiting in line, at most (the trial waits up to 2 minutes)
KEEP_ITEMS = 6000  # ...and messages (an app sends about 10 a second: a client sending tiny ones is cut off there)
KEEP_TEXT = 256 * 1024  # ...and the bytes of the control messages among them (each is a few dozen: big ones are not an app's)
SR = 16000
STATUS_S = 5  # the line's status, asked again at most this often
FLUSH_S = 10  # what a recitation used is kept for the plan this often


def log(**k):
    print(json.dumps({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "judge": k}, ensure_ascii=False), flush=True)


def version(v):
    """'1.3.0+3003' -> (1, 3, 0); None when it is not a version."""
    try:
        return tuple(int(x) for x in str(v).split("+")[0].strip().split("."))
    except ValueError:
        return None


def new_enough(app):
    v = version(app) if app else None
    return v is not None and v >= version(CHECK_APP)


_status = (0.0, {})


def line_status():
    """The line's status (line.py), asked at most every STATUS_S seconds; {} when there is no line or it does not
    answer. Blocking: for the plain (thread) routes."""
    global _status
    if not LINE:
        return {}
    if time.monotonic() - _status[0] < STATUS_S:
        return _status[1]
    host, port = LINE.rsplit(":", 1)
    try:
        with sockets.create_connection((host, int(port)), timeout=1) as s:
            s.sendall(b'{"want": "status"}\n')
            s.settimeout(1)
            data = s.makefile().readline()
        st = json.loads(data)
    except Exception:
        st = {}
    _status = (time.monotonic(), st)
    return st


def soon():
    """Checking is closed to readers on purpose (TALQIN_MISTAKES=soon): GET /v1/riwayat's "mistakes_soon", the apps
    saying it is coming soon (the models are being improved). TALQIN_MISTAKES=open opens it again."""
    return MISTAKES == "soon"


def can_check(app):
    """Does this server check mistakes for this app version now: GET /v1/riwayat's "mistakes"."""
    return not soon() and new_enough(app) and bool(line_status().get("up"))


class Who:
    """A reader allowed to check: their id, plan, rank in the line (by the plan; the launch's free Pro: 1), and what is
    left of their plan (None: no limit);
    spent(words, seconds) is told what this recitation used (plans.py keeps it); features: the plan's (with
    voice_history, the marked words' clips are kept: mistakes.py)."""

    def __init__(self, who, plan, left_words=None, left_s=None, resets=None, spent=None, features=(), rank=None):
        self.who, self.plan, self.rank = who, plan, RANK.get(plan, 2) if rank is None else rank
        self.left_words, self.left_s, self.resets = left_words, left_s, resets
        self.spent, self.features = spent, features


async def may_check(start):
    """Who asks to check, and may they: a Who, or why not: "app" (an app from before checking here: answered as
    before, "mistakes-unavailable"), "soon" (closed to readers for now: the same), or one of following's whys
    ("sign-in", "plan", "limit")."""
    t = start.get("test")
    if isinstance(t, dict) and STAFF and hmac.compare_digest(str(t.get("key", "")).encode(), STAFF.encode()):
        # a test reader (real_path_test/users.py on the server): the staff's key, any plan
        from .plans import FEATURES
        plan = str(t.get("plan", "pro"))
        return Who(f"test:{str(t.get('who', ''))[:40]}", plan, t.get("words"), t.get("seconds"),
                   features=FEATURES.get(plan, ()))
    if soon():
        return "soon"  # closed to readers for now: answered as an app from before checking here
    if not new_enough(start.get("app")):
        return "app"
    return await checks(start)


async def checks(start):
    """The plans' part (plans.py)."""
    from .plans import checks as by_plan
    return await by_plan(start)


def seconds(frame, int16):
    return len(frame) / (2 if int16 else 4) / SR


# What an app tells the judge (docs/protocol.md), and nothing else: the judge is ours, inside, written for our own
# pages; whoever may check (anyone, while the launch's plan is free) would otherwise write to it as they please.
MAX_WORD = 1_000_000
SAID = ("mistakes-unavailable", "busy", "server-error")  # the errors an app knows; the judge's own words stay here


def a_word(v):
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v < MAX_WORD


def a_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) < 1e9


def clean_start(start):
    """The judge's start message from the app's: the protocol's fields, each of its kind."""
    out = {"type": "start", "check": True, "source": "file" if start.get("source") == "file" else "mic",
           "word": start["word"] if a_word(start.get("word")) else None}
    if start.get("tracker") == "device":
        out["tracker"] = "device"
    if start.get("audio") == "int16":
        out["audio"] = "int16"
    r = start.get("range")
    if isinstance(r, list) and len(r) == 2 and a_word(r[0]) and a_word(r[1]) and r[0] <= r[1]:
        out["range"] = r
    return out


def clean_control(msg):
    """A control message for the judge, or None when it is none of the protocol's."""
    t = msg.get("type")
    if t == "stop":
        return {"type": "stop"}
    if t == "seek" and a_word(msg.get("word")):
        return {"type": "seek", "word": msg["word"]}
    if t == "place" and a_number(msg.get("t")) and a_word(msg.get("w0")) and a_word(msg.get("w1")):
        return {"type": "place", "t": msg["t"], "w0": msg["w0"], "w1": msg["w1"],
                **({"found": True} if msg.get("found") is True else {})}
    if t == "tracker" and msg.get("device") is False:
        return {"type": "tracker", "device": False}
    return None


class Relay:
    """The checking recitations of one app WebSocket, one at a time. say(dict) and say_text(str) send to the app."""

    def __init__(self, rid, say, say_text):
        self.rid, self.say, self.say_text = rid, say, say_text
        self.on = False  # a checking recitation is going on (waiting or judged)
        self.task = None

    async def begin(self, start):
        """A start message with "check": true. Returns "relayed" (this recitation is the judge's now), "answered" (the
        app was told why not) or "no" (for the follow session, as before: it answers "mistakes-unavailable")."""
        if not LINE:
            return "no"
        try:
            who = await may_check(start)
        except Exception as ex:  # the database away, a start message of no sense: not judged, said plainly
            log(error=f"may_check: {ex!r}"[:200])
            await self.say({"type": "following", "why": "down"})
            return "answered"
        if who in ("app", "soon"):
            return "no"
        if not isinstance(who, Who):
            await self.say({"type": "following", "why": who})
            return "answered"
        if who.left_words == 0 or (who.left_s is not None and who.left_s <= 0):
            await self.say({"type": "following", "why": "limit", "resets": who.resets})
            return "answered"
        self.who = who
        self.start = clean_start(start)
        self.int16 = start.get("audio") == "int16"
        self.kept, self.kept_s, self.kept_text = [], 0.0, 0  # what came while waiting for a place
        self.judge = None
        self.sent_s, self.words, self.waited, self.result = 0.0, 0, 0.0, "left"
        self.kept_words, self.kept_sent_s, self.kept_at = 0, 0.0, time.monotonic()  # what was kept for the plan
        self.clips = None
        if "voice_history" in who.features:  # Pro: the marked words' clips are kept
            from .mistakes import Clips
            self.clips = Clips(who.who, self.rid, self.int16)
        self.on = True
        self.task = asyncio.ensure_future(self.run())
        return "relayed"

    async def audio(self, frame):
        if not self.on:
            return
        s = seconds(frame, self.int16)
        if self.judge is None:
            if self.kept_s + s <= KEEP_S and len(self.kept) < KEEP_ITEMS:
                self.kept.append(frame)
                self.kept_s += s
            return
        await self.to_judge(frame, s)

    async def control(self, msg):
        msg = clean_control(msg) if self.on else None
        if msg is None:
            return
        text = json.dumps(msg)
        if self.judge is None:
            if len(self.kept) < KEEP_ITEMS and self.kept_text + len(text) <= KEEP_TEXT:
                self.kept.append(text)
                self.kept_text += len(text)
        else:
            await self.to_judge(text, 0)

    async def to_judge(self, data, s):
        try:
            await self.judge.send(data)
        except websockets.ConnectionClosed:
            return  # run() sees it too, and ends the recitation
        self.sent_s += s
        if s and self.clips is not None:
            self.clips.add(data)
        if s and self.who.left_s is not None and self.sent_s >= self.who.left_s:
            await self.over("limit")

    async def over(self, why):
        """This recitation is no longer judged: the app goes on following."""
        if self.on:
            self.result = why
            await self.say({"type": "following", "why": why, **({"resets": self.who.resets} if why == "limit" else {})})
            self.on = False
            if self.task is not None and self.task is not asyncio.current_task():
                self.task.cancel()

    async def run(self):
        t0 = time.monotonic()
        line = judge = watch = None
        try:
            host, port = LINE.rsplit(":", 1)
            try:
                lr, line = await asyncio.wait_for(asyncio.open_connection(host, int(port)), 5)
                line.write((json.dumps({"want": "place", "rank": self.who.rank, "who": self.who.who,
                                        "plan": self.who.plan}) + "\n").encode())
                await line.drain()
            except (OSError, asyncio.TimeoutError):
                await self.over("busy")
                return
            while True:
                raw = await lr.readline()
                m = json.loads(raw) if raw else {"type": "busy"}
                if m["type"] == "queue":
                    await self.say(m)
                elif m["type"] == "go":
                    url = m["url"]
                    break
                else:  # full, busy; replaced: the same account asked for a place elsewhere
                    self.waited = time.monotonic() - t0
                    why = {"full": "full", "replaced": "elsewhere"}.get(m["type"], "busy")
                    await self.over(why)
                    return
            self.waited = time.monotonic() - t0
            watch = asyncio.ensure_future(self.watch_line(lr))  # the line may take the place back
            try:
                judge = await connect(f"{url}/v1/riwayat/{self.rid}/recite", open_timeout=8, compression=None,
                                      proxy=None, max_size=4 << 20, user_agent_header="talqin-core")
                await judge.send(json.dumps(self.start))
                while self.kept:  # what the reader said while waiting, then live (no await between the two)
                    x = self.kept.pop(0)
                    await judge.send(x)
                    if isinstance(x, bytes):
                        self.sent_s += seconds(x, self.int16)
                        if self.clips is not None:
                            self.clips.add(x)
                self.judge = judge
            except (OSError, asyncio.TimeoutError, websockets.WebSocketException):
                await self.over("down")
                return
            self.result = "judged"
            if self.who.left_s is not None and self.sent_s >= self.who.left_s:
                await self.over("limit")  # the plan's hours ran out in what was kept
                return
            async for text in judge:
                if not isinstance(text, str):
                    continue
                m = json.loads(text)
                kind = m.get("type")
                if kind == "error" and m.get("message") not in SAID:  # the judge's own trouble, in its own words
                    log(error=f"judge: {str(m.get('message'))[:200]}")
                    text = '{"type": "error", "message": "server-error"}'
                await self.say_text(text)
                if kind == "piece":
                    self.words += len(m.get("words") or [])
                    if self.clips is not None:
                        await self.keep_clips(m)
                    if self.who.left_words is not None and self.words >= self.who.left_words:
                        await self.over("limit")
                        return
                    if time.monotonic() - self.kept_at >= FLUSH_S:
                        await self.flush()
                elif kind == "done":
                    return
            await self.over("down")  # the judge went away before "done"
        except asyncio.CancelledError:
            pass
        except Exception as ex:
            log(error=repr(ex)[:200])
            await self.over("down")
        finally:
            self.on = False
            self.judge = None
            if watch is not None:
                watch.cancel()
            # to the end even when this is cancelled meanwhile (the app went away just after "following")
            await asyncio.shield(self.wrap_up(judge, line))

    async def watch_line(self, lr):
        """After the place is given, the line says "replaced" when the same account asked for one elsewhere: this
        recitation is no longer judged (the newest is)."""
        try:
            raw = await lr.readline()
            if raw and json.loads(raw).get("type") == "replaced":
                await self.over("elsewhere")
        except (OSError, ValueError, AttributeError):
            pass

    async def flush(self):
        """What the recitation used since the last time, kept for the plan (marked kept before the write: a
        recitation cancelled meanwhile never counts it twice)."""
        words, s = self.words - self.kept_words, self.sent_s - self.kept_sent_s
        self.kept_words, self.kept_sent_s, self.kept_at = self.words, self.sent_s, time.monotonic()
        if self.who.spent and (words or s):
            try:
                await asyncio.to_thread(self.who.spent, words, s)
            except asyncio.CancelledError:
                raise
            except Exception as ex:
                log(error=f"spent: {ex!r}"[:200])

    async def wrap_up(self, judge, line):
        """The judge and the place let go, what the recitation used kept for the plan, and a log line."""
        for c in (judge, line):
            if c is not None:
                try:
                    await close(c)
                except Exception:
                    pass
        await self.flush()
        log(who=self.who.who, plan=self.who.plan, result=self.result, waited=round(self.waited, 1),
            seconds=round(self.sent_s, 1), words=self.words)

    async def keep_clips(self, piece):
        try:
            items = self.clips.marked(piece)
            if items:
                from .mistakes import save
                await asyncio.to_thread(save, self.who.who, self.rid, items)
        except Exception as ex:
            log(error=f"clips: {ex!r}"[:200])

    async def end(self):
        """The app started another recitation, or went away: this one ends (the judge and the place let go)."""
        task, self.task = self.task, None
        self.on = False
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except BaseException:
                pass


async def close(c):
    if isinstance(c, asyncio.StreamWriter):
        c.close()
    else:
        await asyncio.wait_for(c.close(), 3)
