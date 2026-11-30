"""One recitation followed on this server, for a device that cannot run the streaming model itself (or fell behind):
audio in, the place out, with the same small model and the same tracker as the devices. The messages are the API's
(docs/protocol.md): "started", then "interim" and "piece" messages, then "done" after "stop".

Checking mistakes needs the big model, on the judge server; while there is none, a recitation that asks for it is
answered with an error (the app shows mistake checking as coming soon). At most TALQIN_MAX_FOLLOW (8) recitations
are followed at once in a worker (the devices follow nearly all of them themselves); one more is answered "busy"."""
import os
import queue
import threading
import traceback

import numpy as np

from .hearing import Hearing
from .tracker import ALONE, SR, Tracker

BLOCK = SR // 10  # 0.1 s, as the devices feed their tracker
MAX_FOLLOW = int(os.environ.get("TALQIN_MAX_FOLLOW", "8"))  # followed at once in this worker: the CPU it may take
MAX_LATE = float(os.environ.get("TALQIN_MAX_LATE", "90"))  # seconds of audio that may wait here to be followed
_following = 0
_lock = threading.Lock()


class Inbox(queue.Queue):
    """A follow session's messages. `late`: the seconds of audio waiting in it. A server too busy to keep up must
    not keep audio without end (it is memory): past MAX_LATE the app's connection is ended (app.py's route)."""

    def __init__(self):
        super().__init__()
        self.late = 0.0
        self._count = threading.Lock()

    def put_audio(self, samples):
        with self._count:
            self.late += len(samples) / SR
        self.put(("audio", samples))

    def took(self, samples):
        with self._count:
            self.late = max(0.0, self.late - len(samples) / SR)


def word_of(w):
    """A word's number from a message (start, seek), or None when it is not a number."""
    return w if isinstance(w, int) and not isinstance(w, bool) else None


def lesson(r, n_words):
    """A start message's "range" ([first word, last word]: a lesson's ayahs), checked; None when it has none."""
    if isinstance(r, list) and len(r) == 2 and all(isinstance(w, int) for w in r) and 0 <= r[0] <= r[1] < n_words:
        return r[0], r[1]
    return None


class FollowSession:
    def __init__(self, core, send):
        self.core, self.send = core, send
        self.inbox = Inbox()  # ("audio", float32 array) / ("control", dict) / ("close", None)
        self.tracker = Tracker(core.sounds, core.loc, core.sura, core.ayah)
        self.hearing = Hearing(core.recognizer, core.sounds)
        self.rest = np.zeros(0, np.float32)
        self.on = False  # a recitation is going on

    def run(self):
        while True:
            kind, data = self.inbox.get()
            if kind == "close":
                self.off()
                return
            try:
                self.handle(kind, data)
            except Exception:  # keep the session alive; the problem in the log, not to the client
                traceback.print_exc()
                self.off()  # this recitation ends: the same problem at each next sound would fill the log
                self.send({"type": "error", "message": "server-error"})

    def handle(self, kind, data):
        if kind == "audio":
            self.inbox.took(data)
            if not self.on:
                return
            audio = np.concatenate([self.rest, data])
            whole = len(audio) - len(audio) % BLOCK
            self.rest = audio[whole:]
            for k in range(0, whole, BLOCK):
                self.hear(audio[k:k + BLOCK])
            return
        t = data.get("type")
        if t == "start":
            if data.get("check"):
                self.off()
                self.send({"type": "error", "message": "mistakes-unavailable"})
                return
            if not self.take():
                self.send({"type": "error", "message": "busy"})
                return
            self.hearing.begin()
            n = self.core.sounds.n_words
            # "near": the pages in view, where the reciter is looked for first (checked as a range is)
            self.tracker.start(word_of(data.get("word")), ALONE, lesson(data.get("range"), n), lesson(data.get("near"), n))
            self.rest = np.zeros(0, np.float32)
            self.send({"type": "started"})
        elif t == "stop":
            if not self.on:
                return
            if len(self.rest):
                self.hear(self.rest)
                self.rest = np.zeros(0, np.float32)
            tokens = self.hearing.flush()
            out = self.tracker.update([], tokens, self.hearing.fed_s + 0.5) + self.tracker.stop()
            for m in out:
                self.send(m)
            self.off()
            self.send({"type": "done"})
        elif t == "seek" and self.on:
            if word_of(data.get("word")) is not None:
                self.tracker.seek(data["word"])
        elif t == "rest":  # the app's next recitation is the judge's (app.py): this one ends without a word
            self.off()

    def take(self):
        """A place to follow here (this session's own when it follows already); False when all are taken."""
        global _following
        if self.on:
            return True
        with _lock:
            if _following >= MAX_FOLLOW:
                return False
            _following += 1
        self.on = True
        return True

    def off(self):
        global _following
        if self.on:
            self.on = False
            with _lock:
                _following -= 1

    def hear(self, pcm):
        out = self.tracker.update(pcm, self.hearing.feed(pcm), self.hearing.fed_s)
        if self.tracker.can_restart() and self.hearing.segment_tokens:
            self.hearing.restart()
        for m in out:
            self.send(m)
