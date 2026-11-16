"""One recitation (live mic or an audio file), run in its own thread: audio in, results out through send().

Flow: the pause detector cuts the audio -> at each pause the model hears the piece -> locate.py places it in
the Quran -> checker.py gives every word a verdict (only when mistakes are checked: following a recitation
or finding an ayah skips it). While the person speaks (mic only) the model re-hears the last few seconds
(4 s about every 0.6 s on a GPU, 8 s every 0.8 s on a CPU) to move the "you are here" marker, or, while the
place is unknown, to show the likely ayahs.

When the page follows the reciter on the device itself (stream.py: start with "tracker": "device"), that live
re-hearing is skipped: the device moves the marker and finds the ayah, and tells the server where it heard the
reciter ("place" messages). This server then only judges the phrases (memorize), placing each from its own last
place, else from the device's, else by its whole-Quran search (CPU only: the phrase is heard already).
"""
import queue
import time
import traceback
from collections import Counter

import edlib

from .asr import SR, Ear
from .checker import check, to_arabic, verdicts, verdicts_again
from .locate import FWD, JUMP, Locator
from .quran import Quran
from .riwayat import served
from .stream import load as load_stream, sounds as stream_sounds
from .vad import PAD_S, Pieces

# mic, live marker: how often it may move (each time the model is free again), and the seconds re-heard to move it
# while following a known place. On a GPU, 4 s every 0.6 s keeps it closer than 8 s every 0.8 s and just as sure
# (measured on the test reciters); a CPU is busy all the time either way, so there it stays at 8 s.
LIVE = {"cuda": (0.6, 4), "cpu": (0.8, 8)}
TAIL_S = 8  # mic: seconds re-heard while the place is unknown, or when a short tail is unsure
SKIP_MAX = 40  # words jumped over that count as skipped; further is moving to another place
LOST_S = 1.5  # mic: the place not found near the reciter for this long, the whole Quran is searched as they speak
ELSEWHERE_SOUNDS = 20  # another surah is offered only for a phrase this long...
ELSEWHERE_WORDS = 3  # ...placed there over this many words (a word or two fit many places)


def log(*lines):
    """What the model is doing, in the terminal that runs the server."""
    print(time.strftime("%H:%M:%S"), lines[0], *(f"\n         {x}" for x in lines[1:]), flush=True)


class Engine:
    """Everything loaded once for the whole server, for one riwayah (the default one if none is given)."""

    def __init__(self, riwayah=None):
        self.riwayah = riwayah or served()[0]
        self.ear = Ear(self.riwayah.model_dir())
        self.quran = Quran(self.ear.vocab, self.riwayah)
        self.loc = Locator(self.quran)
        self.istiadha = self.quran.encode(" ".join(t for _, t in self.quran.istiadha).split())
        log(f"{self.riwayah.id}: model {self.ear.name} loaded on {self.ear.device}{' (int8)' if self.ear.int8 else ''}: "
            f"{self.ear.memory()}")
        self.stream = load_stream(self.riwayah, self.ear.vocab)  # the small model devices may run, or None
        self.sounds = stream_sounds(self.quran, self.loc, self.istiadha) if self.stream else None

    def where(self, w0, w1):
        """'البقرة 2:5–2:6' for the log."""
        Q = self.quran
        return f"{Q.surahs[Q.sura[w0] - 1][1]} {Q.sura[w0]}:{Q.ayah[w0]}–{Q.sura[w1]}:{Q.ayah[w1]}"


class Session:
    def __init__(self, engine, send):
        self.e, self.send = engine, send
        self.inbox = queue.Queue()  # ("audio", float32 array) / ("control", dict) / ("close", None)
        self.pieces = None
        self.start({})

    def start(self, msg):
        self.source = msg.get("source", "mic")
        self.checking = msg.get("check", True)  # False: follow the place only, no verdicts (faster)
        # The device follows the reciter itself: no live re-hearing here (mic only; a file is heard here as before).
        self.device = msg.get("tracker") == "device" and self.source == "mic"
        self.dev = []  # where the device heard the reciter: (second of the audio, first word, last word)
        self.placed = []  # this server's places of the phrases: (start s, end s, first word, last word)
        self.busy = {"live": 0.0, "phrases": 0.0}  # seconds the model spent hearing, for the log at the end
        self.every, self.follow_s = LIVE[self.e.ear.device]
        self.pieces = Pieces(self.pieces.vad if self.pieces else None)  # the same voice detector, from a fresh start
        self.heard_s, self.next_interim = 0.0, self.every
        self.known_at, self.offered = 0.0, False  # when the place was last known; another surah offered in this piece
        self.piece_t0, self.back = None, []  # following: start of the piece being heard; went back after each guess?
        self.at(msg.get("word"))
        self.settled = False  # each recitation's first phrase may be anywhere in the Quran

    def at(self, w):
        """The reciter is about to say word w (None: the place is unknown)."""
        self.pos = self.e.quran.word_start[w] if w is not None else None
        self.last_word = w - 1 if w is not None else None
        self.recent = []  # sounds of the last unplaced pieces, searched together with the next one
        self.guessed = None  # following: the word the marker jumped to as the voice came back
        self.home = self.e.quran.sura[w] if w is not None else None  # the reciter's surah: searched first when lost
        self.settled = w is not None  # placed (or picked): from now on another surah is only offered, not taken
        self.known_at = getattr(self, "heard_s", 0.0)

    def voice_back(self):
        """Following from the mic: once the voice has been back for 0.2 s after a pause (not a click), the reciter is
        most likely at the word after the last one said (92.5% of pauses in the training recitations), so the marker
        goes there at once, shown as a guess until the model hears it. Not for a reciter who went back after 2 of their
        last 4 pauses."""
        cur = self.pieces.current()
        if cur is None or cur[1] == self.piece_t0 or self.heard_s - cur[1] < PAD_S + 0.2:
            return
        self.piece_t0 = cur[1]
        Q = self.e.quran
        if self.checking or self.source != "mic" or self.last_word is None or self.last_word + 1 >= len(Q.text) \
                or sum(self.back[-4:]) >= 2:
            return
        self.guessed = self.last_word + 1
        self.send({"type": "interim", "next": self.guessed})
        log(f"voice  back → probably at {self.e.where(self.guessed, self.guessed)} «{Q.text[self.guessed]}»")

    def run(self):
        while True:
            kind, data = self.inbox.get()
            if kind == "close":
                return
            try:
                self.handle(kind, data)
            except Exception as ex:  # keep the session alive; show the problem on the page
                traceback.print_exc()
                self.send({"type": "error", "message": repr(ex)})

    def handle(self, kind, data):
        if kind == "audio":
            self.heard_s += len(data) / SR
            for p in self.pieces.feed(data):
                self.final(p)
            if self.device:
                return  # the device follows the reciter (and finds the place): no live re-hearing here
            self.voice_back()
            if self.source == "mic" and self.heard_s >= self.next_interim and self.inbox.qsize() < 3:
                self.next_interim = self.heard_s + self.every
                self.interim()
        elif data["type"] == "start":
            self.start(data)
            log(f"── start: {self.source}, place {'unknown' if self.pos is None else self.e.where(data['word'], data['word'])}"
                f", {'mistakes checked' if self.checking else 'following only'}"
                f"{', followed on the device' if self.device else ''}")
            self.send({"type": "started"})
        elif data["type"] == "stop":
            for p in self.pieces.flush():
                self.final(p)
            log(f"── stop after {self.heard_s:.1f} s of audio", *self.summary())
            self.send({"type": "done"})
        elif data["type"] == "seek":
            self.at(data["word"])
        elif data["type"] == "place":  # the device heard the reciter at words w0..w1, at second t of the audio
            self.dev.append((data["t"], data["w0"], data["w1"]))
            if data.get("found") and self.pos is None:  # found there: follow on from there, as a found interim does
                self.at(data["w0"])
                log(f"device FOUND {self.e.where(data['w0'], data['w1'])} «{self.e.quran.text[data['w1']]}»")
        elif data["type"] == "tracker" and not data.get("device", True):  # the device fell behind: the server takes over
            self.device = False
            log("device tracking stopped (too slow there): the server moves the marker again")

    def place_json(self, p):
        Q = self.e.quran
        return {"w0": p.w0, "w1": p.w1, "sura": Q.sura[p.w0], "ayah": Q.ayah[p.w0], "ayah_end": Q.ayah[p.w1],
                "score": p.score}

    def interim(self):
        cur = self.pieces.current()
        if cur is None or len(cur[0]) < 0.6 * SR:
            return
        Q = self.e.quran
        if self.pos is not None:
            p, tail, took, heard = self.follow_live(cur[0])
            if p is not None and p.score >= 0.55:  # several places fit: follow names the nearest, reading on first
                # "said": the words just recited, shown at once in memorize mode; only when the place is sure,
                # so a guess at the next ayah never uncovers it.
                self.known_at = self.heard_s
                msg = {"type": "interim", "word": p.w1, "said": None if p.maybe else [p.w0, p.w1]}
                skipped = [] if p.maybe else self.e.loc.skipped(Q.encode(heard), p.w0, p.w1)
                if skipped:
                    msg["skipped"] = skipped
                self.send(msg)
                log(f"live   last {len(tail) / SR:.1f} s heard in {took:.2f} s → at {self.e.where(p.w1, p.w1)} «{Q.text[p.w1]}»"
                    + (f"  (also fits: {', '.join(f'{self.e.where(w, w)} «{Q.text[w]}»' for w in p.maybe[1:])})" if p.maybe else ""))
            elif self.heard_s - self.known_at >= LOST_S:  # not near the reciter for a while: the whole Quran, now
                if len(tail) < len(cur[0][-TAIL_S * SR:]):
                    heard, _, _ = self.e.ear.hear(cur[0][-TAIL_S * SR:])
                self.search_live(heard)
            return
        tail = cur[0][-TAIL_S * SR:]
        t = time.time()
        heard, _, _ = self.e.ear.hear(tail)
        took = time.time() - t
        self.busy["live"] += took
        q = Q.encode(heard)
        if len(q) >= 10:
            k = self.istiadha_end(heard)
            if k:
                q = Q.encode(heard[k:])
            elif self.istiadha_start(q):
                return  # the isti'adha being said (أعوذ بالله is also in 2:67): no place to find in it
            if len(q) < 10:
                return
            found, cands = self.find(q)
            if found:  # placed while still speaking: the page and the marker follow from now on, no pause needed
                self.at(found.w0)
                self.send({"type": "interim", "word": found.w1, "said": [found.w0, found.w1], "found": True})
                log(f"live   last {len(tail) / SR:.1f} s heard in {took:.2f} s → FOUND {self.e.where(found.w0, found.w1)}"
                    f" «{Q.text[found.w1]}»")
                return
            self.send({"type": "interim", "candidates": [self.place_json(c) for c in cands]})
            log(f"live   last {len(tail) / SR:.1f} s heard in {took:.2f} s → maybe "
                + ", ".join(f"{self.e.where(c.w0, c.w1)} ({c.score:.0%})" for c in cands[:3]))

    def follow_live(self, audio):
        """(place or None, the tail heard, seconds it took, its sounds): the last seconds of the piece placed near
        where the reciter was. When a short tail is too little to be sure (another place nearby fits as well, or it
        fits badly), the last TAIL_S seconds instead: more sounds tell look-alike phrases apart."""
        took = 0.0
        for secs in (self.follow_s, TAIL_S) if self.follow_s < TAIL_S else (TAIL_S,):
            tail = audio[-int(secs * SR):]
            t = time.time()
            heard, _, _ = self.e.ear.hear(tail)
            took += time.time() - t
            self.busy["live"] += time.time() - t
            p = self.e.loc.follow(self.e.quran.encode(heard), self.pos) if len(heard) >= 4 else None
            if (p is not None and p.score >= 0.55 and not p.maybe) or len(tail) == len(audio):
                break  # sure, or the whole piece was heard already
        return p, tail, took, heard

    def search_live(self, heard):
        """The place not heard near the reciter for a while (another surah, or a wrong place picked): the whole Quran
        searched as they speak. In their surah (or before any phrase was placed): there at once; in another surah:
        offered (once a piece)."""
        Q = self.e.quran
        q = Q.encode(heard)
        k = self.istiadha_end(heard) if len(q) >= 10 else 0
        if k:
            q = Q.encode(heard[k:])
        elif len(q) < 10 or self.istiadha_start(q):
            return
        if len(q) < 10:
            return
        found, _ = self.find(q, only=self.home) if self.home is not None else (None, [])
        if found and not any(Q.ayah[w] for w in range(found.w0, found.w1 + 1)):
            found = None  # a basmala: tells nothing about the place
        if found is None:
            found, _ = self.find(q, skip=self.home)
            if found and not any(Q.ayah[w] for w in range(found.w0, found.w1 + 1)):
                found = None
        if found is None:
            return
        if self.settled and Q.sura[found.w0] != self.home:
            if not self.offered and len(q) >= ELSEWHERE_SOUNDS and found.w1 - found.w0 + 1 >= ELSEWHERE_WORDS:
                self.offered = True
                self.send({"type": "interim", "elsewhere": self.place_json(found)})
                log(f"live   another surah, {self.e.where(found.w0, found.w1)}: asked")
            return
        self.known_at = self.heard_s
        if self.settled and abs(Q.word_start[found.w0] - self.pos) <= FWD:  # where the reciter was all along
            self.send({"type": "interim", "word": found.w1, "said": [found.w0, found.w1]})
            return
        self.at(found.w0)
        self.send({"type": "interim", "word": found.w1, "said": [found.w0, found.w1], "found": True})
        log(f"live   lost → FOUND {self.e.where(found.w0, found.w1)} «{Q.text[found.w1]}»")

    def istiadha_end(self, heard):
        """How many of the heard sounds are an isti'adha at the start of the piece (0: none)."""
        q, ist = self.e.quran.encode(heard), self.e.istiadha
        if len(q) < 0.7 * len(ist):
            return 0
        m = edlib.align(ist, q[:len(ist) + 6], mode="HW", task="locations")
        a, b = m["locations"][0]
        return b + 1 if m["editDistance"] <= 0.25 * len(ist) and a <= 3 else 0

    def istiadha_start(self, q):
        """Are the sounds q the start of an isti'adha, still being said?"""
        m = edlib.align(q, self.e.istiadha, mode="HW", task="locations")
        return m["editDistance"] <= 0.25 * len(q) and m["locations"][0][0] <= 3

    def final(self, p):
        self.offered = False
        t = time.time()
        heard, conf, times = self.e.ear.hear(p.audio)
        took = time.time() - t
        self.busy["phrases"] += took
        if not heard:  # a click or a breath: nothing to show
            return
        times = [round(p.t0 + t, 3) for t in times]
        msg = {"type": "piece", "t0": round(p.t0, 3), "t1": round(p.t1, 3), "heard": to_arabic(heard)}
        k = self.istiadha_end(heard)
        if k:
            msg["special"] = "istiadha"
            heard, conf, times = heard[k:], conf[k:], times[k:]
        if len(heard) >= 4:
            self.judge(heard, conf, times, p, msg)
        self.send(msg)
        Q = self.e.quran
        e = msg.get("elsewhere")
        where = (self.e.where(msg["w0"], msg["w1"]) if "w0" in msg
                 else f"another surah, {self.e.where(e['w0'], e['w1'])}: asked" if e
                 else msg.get("special") or "place unknown")
        verdicts = Counter(x["v"] for x in msg.get("words", []))
        flags = [f"«{Q.text[x['w']]}» {x['v']}: {x['exp']} → {x['got'] or '—'} ({x['conf']}%)"
                 for x in msg.get("words", []) if x["v"] != "ok"]
        log(f"PIECE  {p.t0:.1f}–{p.t1:.1f} s ({p.t1 - p.t0:.1f} s of audio) heard in {took:.2f} s → {where}"
            + (f"{' (found)' if msg.get('found') else ''} · " + ", ".join(f"{v} {n}" for v, n in verdicts.items())
               if verdicts else ""),
            f"heard: {msg['heard']}", *flags, self.e.ear.memory())

    def find(self, q, only=None, skip=None):
        """find_in, and again without a و and its vowel at the start of the phrase when that fits better: the model often
        writes one that was not said as a phrase begins (يا أيها heard as wa-ya ayyuha)."""
        full = self.find_in(q, only, skip)
        char = self.e.quran.char
        if full[0] is not None or not (len(q) > 6 and q[0] == char.get("w") and any(q[1] == char.get(v) for v in "aiu")):
            return full
        rest = self.find_in(q[2:], only, skip)
        better = bool(rest[1]) and (not full[1] or rest[1][0].score > full[1][0].score)
        return rest if rest[0] is not None or better else full

    def find_in(self, q, only=None, skip=None):
        """Whole-Quran search (only in surah `only`, or in all but surah `skip`, when given): (a clear place or
        None, the candidates to show)."""
        L = self.e.loc
        cands = L.candidates(q, only=only, skip=skip)
        if L.clear(cands, len(q)):
            return cands[0], cands
        if self.recent:  # a short or common piece: search again with the pieces just before it
            ctx = "".join(self.recent) + q
            wide = L.candidates(ctx, only=only, skip=skip)
            if L.clear(wide, len(ctx)):
                return L.follow(q, self.e.quran.word_start[wide[0].w0]), wide
        return None, cands

    def device_anchor(self, t0):
        """Where the device heard the reciter by second t0 (the end of its last place up to then), else where it
        first did after: a sound position to follow from, or None."""
        Q = self.e.quran
        last = [w1 for t, _, w1 in self.dev if t <= t0]
        if last:
            return Q.word_start[last[-1]] + len(Q.toks[last[-1]])
        return Q.word_start[self.dev[0][1]] if self.dev else None

    def summary(self):
        """Lines for the log at the end of a recitation: the model's work, and how the device's place compared."""
        busy = sum(self.busy.values())
        out = [f"model busy {busy:.1f} s = {60 * busy / max(self.heard_s, 1e-9):.1f} s per minute of recitation "
               f"(live marker {self.busy['live']:.1f} s, phrases {self.busy['phrases']:.1f} s)"]
        if self.dev:
            Q, same, differ = self.e.quran, 0, []
            for t0, t1, w0, w1 in self.placed:
                # the device's places around the phrase's end (it tells the last words up to about a second later)
                near = [(t, d1) for t, _, d1 in self.dev if t1 - 0.5 <= t <= t1 + 2.0]
                if not near:
                    continue
                if any(abs(d1 - w1) <= 1 for _, d1 in near):
                    same += 1
                else:
                    d1 = min(near, key=lambda x: abs(x[0] - t1 - 0.6))[1]
                    differ.append(f"{t0:.1f}–{t1:.1f} s: server {self.e.where(w0, w1)} «{Q.text[w1]}», "
                                  f"device «{Q.text[d1]}» {self.e.where(d1, d1)}")
            out.append(f"device and server at the same word at {same} of {same + len(differ)} phrase ends")
            out += differ[:20]
        return out

    def judge(self, heard, conf, times, p, msg):
        Q, L = self.e.quran, self.e.loc
        q = Q.encode(heard)
        place = L.follow(q, self.pos) if self.pos is not None else None
        again = None  # the phrase's passes, when the reciter went back and read on again inside it
        if place is not None and self.checking and (1 - place.score) * len(q) > JUMP:
            again = L.passes(q, place.w0, place.w1)
            if again:
                again, edits = again
                place = place._replace(score=round(1 - edits / len(q), 3), w0=min(x[2] for x in again),
                                       w1=max(x[3] for x in again), maybe=())
        if (place is None or place.score < 0.6) and self.device:  # lost or not placed yet: from the device's place
            anchor = self.device_anchor(p.t0)
            if anchor is not None and anchor != self.pos:
                near = L.follow(q, anchor)
                if place is None or near.score > place.score:
                    place, again = near, None
        if place is None or place.score < 0.6:  # unknown or lost: the rest of this surah, then the rest of the Quran
            found, cands = self.find(q, only=self.home) if self.home is not None else (None, [])
            if found and not any(Q.ayah[w] for w in range(found.w0, found.w1 + 1)):
                found = None  # a basmala: tells nothing about the place
            if found is None:
                found, others = self.find(q, skip=self.home)
                cands = sorted(cands + others, key=lambda c: -c.score)[:5]
            msg["candidates"] = [self.place_json(c) for c in cands]
            if found and (place is None or found.score >= place.score + 0.15):
                again = None
                if self.settled and Q.sura[found.w0] != self.home:
                    # another surah: the reader is asked before going there (for a phrase long enough to tell)
                    if len(q) >= ELSEWHERE_SOUNDS and found.w1 - found.w0 + 1 >= ELSEWHERE_WORDS:
                        msg["elsewhere"] = self.place_json(found)
                    place = None
                else:
                    place = found
                    msg["found"] = True
            elif cands and cands[0].score >= 0.7 and not any(Q.ayah[w] for w in range(cands[0].w0, cands[0].w1 + 1)):
                place, msg["special"] = None, "basmala"  # said before any surah: tells nothing about the place
            elif place is not None and (place.score < 0.45 or len(q) < 12):
                place = None  # a short piece that fits this badly is noise (humming, a cough), not recitation
        if place is None:
            if msg.get("special") != "basmala" or self.pos is None:
                self.recent = (self.recent + [q])[-2:]
            return
        self.recent = []
        w0, w1 = place.w0, place.w1
        at = again[-1][3] if again else w1  # the last word said (after going back: maybe before the furthest one)
        if self.guessed is not None:  # the marker jumped ahead as this piece started: did the reciter go back instead?
            self.back.append(w0 < self.guessed)
            self.guessed = None
        if self.checking:
            if self.last_word is not None and self.last_word + 1 < w0 <= self.last_word + SKIP_MAX and not msg.get("found"):
                msg["skipped"] = [w for w in range(self.last_word + 1, w0) if Q.ayah[w]]  # basmala is optional
            if again:
                w0, w1, words, extras = verdicts_again(Q, heard, conf, times, again, p.silences, round(p.t1, 3))
                msg["again"] = [[a, b] for _, _, a, b in again]  # the words of each pass, in the order said
            else:
                words, extras = verdicts(Q, heard, conf, times, w0, w1, p.silences, round(p.t1, 3))
        else:  # following only: when each word was said, from the index's own sounds (no phonemizer, no verdicts)
            words, _ = check(Q, heard, conf, times, w0, [[Q.toks[w] for w in range(w0, w1 + 1)]], round(p.t1, 3))
            skipped = L.skipped(q, w0, w1)  # words of the phrase left out (not shown as recited)
            words = [{"w": x["w"], "v": "ok", "t0": x["t0"], "t1": x["t1"]} for x in words if x["w"] not in skipped]
            extras = []
            if skipped:
                msg["skipped"] = skipped
        msg.update(w0=w0, w1=w1, score=place.score, words=words, extras=extras)
        self.known_at = self.heard_s
        self.pos, self.last_word = Q.word_start[at] + len(Q.toks[at]), w1
        self.home, self.settled = Q.sura[w1], True
        self.placed.append((p.t0, p.t1, w0, w1))
