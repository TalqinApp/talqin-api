"""Pause detection: cuts a stream of 16 kHz audio into pieces at the reciter's pauses, like the training clips.

The model was trained on pause-to-pause pieces, and a pause is where waqf forms are allowed, so a piece is
judged only once it is finished. Shorter silences inside a piece are kept as possible stops (the checker
then accepts waqf there too). Silero's speech probability fades during a long madd (a 6-count lāāām takes it
down to 0.03 while the voice stays loud), so loudness well over the room's noise floor also counts as voice.
Some voices (a melodic reciter, a quiet recording) are only 10-15 dB over the floor and silero hardly hears them,
so once voice has started it goes on while the sound stays clearly over the floor: only a real drop back to the
floor ends a piece. (Against the segmenter's phrase times on 25 reciters, this cut the recitation thrown away
from 3.5% to 0.05%, and found more of the real pauses.)
"""
from collections import deque

import numpy as np
import torch
from silero_vad import load_silero_vad

SR = 16000
FRAME = 512  # silero's step at 16 kHz: 32 ms
PAUSE_S = 0.45  # a silence this long ends the piece
STOP_S = 0.15  # a shorter silence inside a piece: maybe a stop
PAD_S = 0.3  # audio kept before the first voiced frame (a soft first consonant, as ف or ه, starts quietly)
END_PAD_S = 0.3  # audio kept after the last voiced frame (a quiet final ن at a stop)
MAX_S = 25  # longer stretches are cut at their longest inner silence (GPU memory, waiting time)
ON, OFF = 0.5, 0.35  # speech probability: starts speech / keeps it going
LOUD_DB = 12  # this much over the noise floor starts voice, whatever silero says...
KEEP_DB = 8  # ...and voice goes on while this much over it (a melodic voice dips far under its start level)...
RANGE_DB = 25  # ...if also within this much of the loud parts (a room's echo after a stop is not voice)
FLOOR_GAP_DB = 20  # the floor is at least this far under the loud parts, even before any pause was heard
LEVELS_S = 15  # floor and loud parts: the quietest 5% and the loudest 10% of the last 15 s


def frames(seconds):
    return max(1, round(seconds * SR / FRAME))


class Piece:
    def __init__(self, audio, t0, silences):
        self.audio, self.t0 = audio, t0
        self.t1 = t0 + len(audio) / SR
        self.silences = silences  # [(start s, end s)] inner silences, absolute times


class Pieces:
    """Feed float32 16 kHz audio of any length; finished pieces come back as they complete."""

    def __init__(self, vad=None):
        # silero keeps state from frame to frame, so one per stream; a session passes its own again for each new
        # recitation, reset to a fresh start (loading one takes ~50 ms)
        self.vad = vad if vad is not None else load_silero_vad()
        self.vad.reset_states()
        self.rest = np.zeros(0, np.float32)  # audio shorter than one frame, waiting for more
        self.n = 0  # frames seen
        self.pre = deque(maxlen=frames(PAD_S))  # silence just before speech (the piece's leading pad)
        self.cur, self.flags = [], []  # frames of the piece being heard, and which are speech
        self.start = 0  # frame index of self.cur[0]
        self.speaking = False
        self.levels = deque(maxlen=frames(LEVELS_S))  # loudness (dB) of recent frames

    def feed(self, audio):
        audio = np.concatenate([self.rest, audio.astype(np.float32)])
        whole = len(audio) // FRAME * FRAME
        self.rest = audio[whole:]
        done = []
        for k in range(0, whole, FRAME):
            frame = audio[k:k + FRAME]
            with torch.no_grad():
                p = self.vad(torch.from_numpy(frame), SR).item()
            db = 10 * np.log10(float(np.mean(frame ** 2)) + 1e-10)
            self.levels.append(db)
            floor, peak = np.percentile(self.levels, [5, 90])
            floor = min(floor, peak - FLOOR_GAP_DB)  # a file cut mid-recitation: its first seconds have no pause
            start = p >= ON or db > max(floor + LOUD_DB, peak - RANGE_DB)
            goes_on = p >= OFF or db > max(floor + KEEP_DB, peak - RANGE_DB)
            self.speaking = start or (self.speaking and goes_on)
            self.n += 1
            if not self.cur:
                if self.speaking:
                    self.start = self.n - 1 - len(self.pre)
                    self.cur, self.flags = list(self.pre) + [frame], [False] * len(self.pre) + [True]
                else:
                    self.pre.append(frame)
                continue
            self.cur.append(frame)
            self.flags.append(self.speaking)
            if not any(self.flags[-frames(PAUSE_S):]):
                done += self._finish(len(self.flags) - frames(PAUSE_S) + frames(END_PAD_S))
            elif len(self.cur) >= frames(MAX_S):
                done += self._finish(self._longest_silence())
        return done

    def flush(self):
        """The stream ended: the piece being heard is finished."""
        return self._finish(len(self.cur)) if self.cur else []

    def current(self):
        """(audio, start s) of the piece being heard, for live tracking; None between pieces."""
        if not self.cur:
            return None
        return np.concatenate(self.cur), self.start * FRAME / SR

    def _longest_silence(self):
        """Middle frame of the longest silence in the second half of the piece (else its last frame)."""
        best, run, at = 0, 0, len(self.flags)
        for i, f in enumerate(self.flags):
            run = 0 if f else run + 1
            if run > best and i >= len(self.flags) // 2:
                best, at = run, i - run // 2
        return at

    def _finish(self, end):
        """Emit frames [0, end) as a piece; keep the rest as the start of the next one."""
        piece, flags = self.cur[:end], self.flags[:end]
        t0 = self.start * FRAME / SR
        silences, run, spoke = [], 0, False
        for i, f in enumerate(flags):
            if f:
                if spoke and run >= frames(STOP_S):
                    silences.append((t0 + (i - run) * FRAME / SR, t0 + i * FRAME / SR))
                run, spoke = 0, True
            else:
                run += 1
        out = [Piece(np.concatenate(piece), t0, silences)] if sum(flags) >= frames(0.25) else []  # else a click
        rest, rest_flags = self.cur[end:], self.flags[end:]
        self.start += end
        if any(rest_flags):
            self.cur, self.flags = rest, rest_flags
        else:
            self.pre.clear()
            self.pre.extend(rest[-self.pre.maxlen:])
            self.cur, self.flags = [], []
        return out
