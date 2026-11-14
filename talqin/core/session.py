"""One recitation followed on this server, for a device that cannot run the streaming model itself (or fell behind):
audio in, the place out, with the same small model and the same tracker as the devices. The messages are the API's
(docs/protocol.md): "started", then "interim" and "piece" messages, then "done" after "stop".

Checking mistakes needs the big model, on the judge server; while there is none, a recitation that asks for it is
answered with an error (the app shows mistake checking as coming soon)."""
import queue
import traceback

import numpy as np

from .hearing import Hearing
from .tracker import ALONE, SR, Tracker

BLOCK = SR // 10  # 0.1 s, as the devices feed their tracker


def lesson(r, n_words):
    """A start message's "range" ([first word, last word]: a lesson's ayahs), checked; None when it has none."""
    if isinstance(r, list) and len(r) == 2 and all(isinstance(w, int) for w in r) and 0 <= r[0] <= r[1] < n_words:
        return r[0], r[1]
    return None


class FollowSession:
    def __init__(self, core, send):
        self.core, self.send = core, send
        self.inbox = queue.Queue()  # ("audio", float32 array) / ("control", dict) / ("close", None)
        self.tracker = Tracker(core.sounds, core.loc, core.sura, core.ayah)
        self.hearing = Hearing(core.recognizer, core.sounds)
        self.rest = np.zeros(0, np.float32)
        self.on = False  # a recitation is going on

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
                self.on = False
                self.send({"type": "error", "message": "mistakes-unavailable"})
                return
            self.hearing.begin()
            self.tracker.start(data.get("word"), ALONE, lesson(data.get("range"), self.core.sounds.n_words))
            self.rest = np.zeros(0, np.float32)
            self.on = True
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
            self.on = False
            self.send({"type": "done"})
        elif t == "seek" and self.on:
            self.tracker.at(data["word"])
        elif t == "rest":  # the app's next recitation is the judge's (app.py): this one ends without a word
            self.on = False

    def hear(self, pcm):
        out = self.tracker.update(pcm, self.hearing.feed(pcm), self.hearing.fed_s)
        if self.tracker.can_restart() and self.hearing.segment_tokens:
            self.hearing.restart()
        for m in out:
            self.send(m)
