"""The reciter followed with the streaming model: the Python copy of packages/tracker/src/tracker.ts (and of
packages/tracker_dart's tracker.dart), line for line, so the server follows the devices that cannot run the model
exactly as the devices follow themselves. talqin/core/test_trace.py checks it against the TypeScript copy step by step.

Same rules and thresholds as session.py's live tracking (the marker, the words just said, finding the ayah), on the
streaming model's sounds; phrases are cut at pauses by vad.py's loudness rule, with the model's own sounds standing
in for silero. One more: when the place is unsure, or the last seconds were heard too unclearly, the whole phrase is
read on from where the reciter was (locate.py's read_on).
"""
import bisect
import math
from collections import namedtuple
from dataclasses import dataclass

import edlib

from ..locate import FWD

SR = 16000
FRAME = 512  # 32 ms, as vad.py
PAUSE_S = 0.45  # a silence this long ends the phrase (vad.py)
LOUD_DB = 12  # vad.py's loudness rule: this much over the room's noise floor starts voice...
KEEP_DB = 8  # ...and voice goes on while this much over it...
RANGE_DB = 25  # ...if also within this much of the loud parts
FLOOR_GAP_DB = 20
LEVELS_S = 15
SETTLE_S = 0.6  # the model writes a sound up to this long after it is said: later audio may still hide some
RESTART_S = 1.0  # in a silence this long the model may start afresh (its training pieces start after a pause)
MAX_S = 25  # longer phrases are cut at their longest gap between sounds (vad.py)
MIN_S = 0.6  # live: a phrase shorter than this is not looked at yet (session.interim)
LIVE_S = 4  # live: the last seconds placed near where the reciter was, then TAIL_S if that was not sure
TAIL_S = 8
FIND_EVERY_S = 0.6  # live, place unknown (or lost): how often the whole Quran is searched
READ_ON = 0.5  # live: unsure, or heard too unclearly in the last seconds: the phrase read on from where the reciter
# was, when it fits at least this well (1 - edits per heard sound)
LOST_S = 1.5  # live: the place not found near the reciter for this long, the whole Quran is searched as they speak
BACK_S = 0.2  # following: voice back this long after a pause (not a click) moves the marker to the next word
ELSEWHERE_SOUNDS = 20  # another surah is offered only for a phrase this long...
ELSEWHERE_WORDS = 3  # ...placed there over this many words (a word or two fit many places)
NEW_N = 14  # live: the newest sounds of the phrase, this many, are judged on their own...
NEW_MIN = 8  # ...once the phrase has this many
BACK_WORDS = 10  # ...against the words up to this many before the marker: said again (the reciter went back),
BACK_MARGIN = 4  # when they fit there better by this many sounds than where the phrase goes on,
BACK_MIN = 6  # and at least this well
HOLD = 0.25  # and the marker stays when under this share of them fits where it would go: other words are being said
FAR = 120  # live: a place more than this many sounds further on than the reciter was (some 15 words)...
FAR_SOUNDS = 16  # ...is only believed from this many sounds heard: a few sounds fit many places
TRIM_BELOW = 0.9  # a phrase placed with a fit under this is looked at again: does its end fit the words too?
TRIM_SOUNDS = 8  # its end, from this many sounds, that does not: other words were said (not placed, not shown said)
TRIM_FIT = 0.6  # ...unless they fit, this well, the words further on in the phrase (words left out between)
LEAD_IN = 10  # what else was said is searched with this many sounds before it (the words that led there)
SAID_FIT = 0.25  # the isti'adha or the basmala said: at most this share of their sounds misheard...
SAID_START = 0.4  # ...or of their start being said (the place known, and the next words fitting it worse)
TEXT_SLACK = 12  # ...the next words: from at most this many sounds on (a word that was not placed)
FIRST_SOUNDS = 8  # live: a recitation's first words from this many sounds (it may begin with the isti'adha)
NEAR_SOUNDS = 14  # the place unknown, the pages in view given: a place on them from this many sounds (two words are
# often on a page twice: وإذا قيل لهم in 2:10 and 2:12)...
AWAY_SOUNDS = 25  # ...off them only from this many (a few words fit many places in the Quran, and the reader most
# likely recites what they look at), and only when it fits better than the best place on them by
NEAR_MARGIN = 0.1  # this much (a refrain said on the page: not its look-alike in another surah)
FIRST_LEAD = 3  # the place unknown: a place only when it fits this many sounds better than the next best (a few words
# can fit two places a sound apart: الٓمٓ ذلك in 2:1 and الٓمٓ اللّه in 3:1)
NEAR_BEAT = 2  # ...and a place on the pages in view waits while one elsewhere fits this many sounds better (the reader
# reciting another page)
INF = math.inf

Token = namedtuple("Token", "c t")  # a sound (its character) and when it was heard (seconds from the start)


@dataclass(frozen=True)
class TrackOptions:
    find: bool  # search the whole Quran while the place is unknown (else wait for the page to give the place)
    jumps: bool  # following: move the marker to the next word as the voice comes back after a pause
    pieces: bool  # send each placed phrase (as the server's "piece" messages)
    places: bool  # send where it heard the reciter ("place" messages, for the server)


ALONE = TrackOptions(find=True, jumps=True, pieces=True, places=False)  # following and finding, all here
MEMORIZE = TrackOptions(find=True, jumps=False, pieces=False, places=True)  # the judge judges each phrase


def js_round3(x):
    """Math.round(x * 1000) / 1000, as the other two copies round times: halves go up."""
    y = x * 1000
    f = math.floor(y)
    return (f + 1 if y - f >= 0.5 else f) / 1000


class Loudness:
    """vad.py's loudness rule over the room's noise floor, frame by frame: when the voice is on, and the pauses (at
    least PAUSE_S without voice) of the last seconds."""

    def __init__(self):
        self.last_voice_t = -INF  # end of the last frame that was voice, in seconds of the recording
        self.back_at = -INF  # when the voice last came back after a pause
        self.pauses = []  # recent pauses [start, end], the last one maybe still going on (end = inf)
        self.quiet_run = 0  # frames without voice just before this one
        self.levels = []  # the last LEVELS_S of frame levels, in order
        self.sorted = []  # the same, sorted
        self.rest = []
        self.speaking = False
        self.n = 0

    def feed(self, pcm):
        audio = self.rest + [float(x) for x in pcm]  # float32 samples, as exact doubles (as JavaScript reads them)
        whole = len(audio) - len(audio) % FRAME
        self.rest = audio[whole:]
        keep = round(LEVELS_S * SR / FRAME)
        for k in range(0, whole, FRAME):
            s = 0.0
            for x in audio[k:k + FRAME]:
                s += x * x
            db = 10 * math.log10(s / FRAME + 1e-10)
            self.levels.append(db)
            bisect.insort(self.sorted, db)
            if len(self.levels) > keep:
                old = self.levels.pop(0)
                del self.sorted[bisect.bisect_left(self.sorted, old)]
            peak = self.pct(90)
            floor = min(self.pct(5), peak - FLOOR_GAP_DB)
            start = db > max(floor + LOUD_DB, peak - RANGE_DB)
            goes_on = db > max(floor + KEEP_DB, peak - RANGE_DB)
            self.speaking = start or (self.speaking and goes_on)
            t = self.n * FRAME / SR  # this frame's start
            if self.speaking:
                if self.quiet_run * FRAME / SR >= PAUSE_S:
                    self.back_at = t
                    self.pauses[-1][1] = t
                self.quiet_run = 0
                self.last_voice_t = t + FRAME / SR
            else:
                self.quiet_run += 1
                if PAUSE_S * SR <= self.quiet_run * FRAME < PAUSE_S * SR + FRAME:
                    self.pauses.append([t + FRAME / SR - self.quiet_run * FRAME / SR, INF])  # a pause just long enough
            self.n += 1
        if len(self.pauses) > 50:
            self.pauses = self.pauses[-50:]

    def pct(self, p):
        x = p / 100 * (len(self.sorted) - 1)
        lo = math.floor(x)
        s = self.sorted
        return s[lo] + (s[min(lo + 1, len(s) - 1)] - s[lo]) * (x - lo)

    def pause_between(self, a, b):
        """A pause between the sounds heard at seconds a and b: quiet from after a until b? (The model may place a
        sound a little before or after its loudness ends, hence the slack at a; it often hears a soft first sound,
        such as ذ, before it is loud, so the quiet ends at b.)"""
        return any(s >= a - 0.25 and s < b and min(e, b + 0.1) - max(s, a - 0.25) >= PAUSE_S for s, e in self.pauses)


class Tracker:
    def __init__(self, sounds, locator, sura, ayah):
        self.s, self.loc = sounds, locator
        self.sura, self.ayah = sura, ayah  # of every word (ayah 0: basmala)
        self.opts = ALONE
        self.pos = None  # sound position where the reciter was (end of the last phrase placed)
        self.last_word = None  # the last word heard (sure)
        self.shown = None  # the last word the marker showed
        self.guessed = None  # following: the word the marker jumped to as the voice came back
        self.guessed_at = -INF  # ...for the voice that came back at this second
        self.back = []  # did the reciter go back after each guess?
        self.recent = []  # sounds of the last unplaced phrases, searched together with the next one
        self.home = None  # the reciter's surah: searched first when the place is lost
        self.within = None  # sounds [lo, hi): a lesson's ayahs, the only ones searched
        self.near = None  # sounds [lo, hi): the pages in view, searched first while the place is unknown
        self.settled = False  # a phrase was placed (or the place picked): another surah is only offered from now on
        self.piece = []  # the phrase being said
        self.piece_t0 = 0.0
        self.loud = Loudness()
        self.last_token_t = -INF
        self.heard_s = 0.0
        self.next_find = 0.0
        self.known_at = 0.0  # when the place was last known (heard near the reciter, placed, or given)
        self.since = 0.0  # sounds said before this second are not taken (said before the app sent the reciter on)
        self.offered = False  # another surah offered in this phrase already
        self.sent = ""  # the last place sent to the server
        b0 = next((w for w in range(sounds.n_words) if sounds.is_basmala[w]), None)
        b1 = b0
        while b0 is not None and b1 + 1 < sounds.n_words and sounds.is_basmala[b1 + 1]:
            b1 += 1
        self.basmala = sounds.stream[sounds.word_start[b0]:sounds.after(b1)] if b0 is not None else ""  # its sounds

    def start(self, word, opts, within=None, near=None):
        """A new recitation, from word `word` (None: the place is unknown). `within`: a lesson's first and last word,
        all that is searched (the reciter is taken nowhere else). `near`: the first and last word of the pages in view,
        where the reciter is looked for first."""
        self.opts = opts
        self.within = (self.s.word_start[within[0]], self.s.after(within[1])) if within is not None else None
        self.near = (self.s.word_start[near[0]], self.s.after(near[1])) if near is not None and within is None else None
        if within is not None and word is not None:
            word = min(max(word, within[0]), within[1])
        self.piece = []
        self.loud = Loudness()
        self.last_token_t = -INF
        self.heard_s = self.next_find = self.known_at = self.since = 0.0
        self.offered = False
        self.sent = ""
        self.guessed_at = -INF
        self.back = []
        self.at(word)
        self.settled = False  # each recitation's first phrase may be anywhere in the Quran

    def at(self, w):
        """The reciter is about to say word w (picked on the page, or found)."""
        if w is not None:
            w = min(max(w, 0), self.s.n_words - 1)
        self.pos = self.s.word_start[w] if w is not None else None
        self.last_word = self.shown = w - 1 if w is not None else None
        self.recent = []
        self.guessed = None
        self.home = self.sura[w] if w is not None else None
        self.settled = w is not None
        self.known_at = self.heard_s

    def seek(self, w):
        """The app sends the reciter to word w as they recite (a lesson's pass again from its first word, another surah
        taken): what they said before it (the phrase being said, and its sounds the model writes only after now) is not
        heard again as said from there."""
        self.at(w)
        self.piece = []
        self.since = self.heard_s

    def update(self, pcm, tokens, heard_s):
        """New audio, and the sounds the model wrote meanwhile; heard_s: seconds of audio given to the model so far.
        A phrase ends at a pause: two sounds (or the last sound and what the model has surely written up to now) at
        least PAUSE_S apart with that much quiet between them (a long madd is loud, so it does not end a phrase)."""
        self.heard_s = heard_s
        self.loud.feed(pcm)
        out = self.voice_back()
        for tok in tokens:
            if tok.t < self.since:
                continue  # said before the reciter was sent on (seek)
            last = self.piece[-1] if self.piece else None
            if last is not None and self.loud.pause_between(last.t, tok.t):
                out += self.finish(len(self.piece))
            if not self.piece:
                self.piece_t0 = max(0, tok.t - 0.3)
            self.piece.append(tok)
            self.last_token_t = tok.t
        if not self.piece:
            return out
        last = self.piece[-1]
        settled = heard_s - SETTLE_S  # every sound said before this is written by now
        if settled - last.t >= PAUSE_S and self.loud.pause_between(last.t, settled):
            return out + self.finish(len(self.piece))
        if last.t - self.piece_t0 > MAX_S:
            out += self.finish(self.longest_gap())
        if tokens and self.piece:
            out += self.live()
        return out

    def voice_back(self):
        """session.voice_back: following, once the voice has been back for BACK_S after a pause, the reciter is most
        likely at the word after the last one said, so the marker goes there at once, shown as a guess until the model
        hears it. Not for a reciter who went back after 2 of their last 4 pauses."""
        at = self.loud.back_at
        if not self.opts.jumps or at <= self.guessed_at or self.heard_s - at < BACK_S:
            return []
        self.guessed_at = at
        w = self.shown if self.shown is not None else self.last_word  # the phrase before the pause is placed later
        if w is None or w + 1 >= self.s.n_words or sum(self.back[-4:]) >= 2:
            return []
        if self.within is not None and self.s.word_start[w + 1] >= self.within[1]:
            return []  # the lesson's end
        self.guessed = w + 1
        return [{"type": "interim", "next": w + 1}]

    def stop(self):
        """The recitation ended (after the model's last sounds were given to update)."""
        return self.finish(len(self.piece)) if self.piece else []

    def can_restart(self):
        """Can the model start afresh now? Nothing pending, and a long silence up to the very last audio."""
        return (not self.piece and self.heard_s - self.loud.last_voice_t >= RESTART_S
                and self.heard_s - SETTLE_S - self.last_token_t >= RESTART_S)

    @staticmethod
    def codes(toks):
        return "".join(t.c for t in toks)

    def longest_gap(self):
        """Where to cut a phrase longer than MAX_S: at the longest gap between two sounds in its second half."""
        p = self.piece
        best, gap = len(p), -1
        for i in range(max(1, len(p) >> 1), len(p)):
            if p[i].t - p[i - 1].t > gap:
                gap = p[i].t - p[i - 1].t
                best = i
        return best

    def candidate(self, p):
        return {"w0": p.w0, "w1": p.w1, "sura": self.sura[p.w0], "ayah": self.ayah[p.w0], "ayah_end": self.ayah[p.w1],
                "score": p.score}

    def place(self, w0, w1, found=False):
        """For the server (memorize): where the device heard the reciter, when it changed."""
        if not self.opts.places or (not found and self.sent == f"{w0}-{w1}"):
            return []
        self.sent = f"{w0}-{w1}"
        return [{"type": "place", "t": js_round3(self.heard_s), "w0": w0, "w1": w1, **({"found": found} if found else {})}]

    def live(self):
        """session.interim: the marker while the reciter speaks, or the likely ayahs while the place is unknown; the
        place not found near the reciter for LOST_S (another surah, or a wrong place picked), the whole Quran is
        searched. When the place near the reciter is unsure, or their last seconds were heard too unclearly (a room's
        echo, noise), the whole phrase is read on from where they were (Locator.read_on), so the marker goes on with
        them."""
        now = self.heard_s
        if now - self.piece_t0 < MIN_S:
            return []
        if self.pos is not None:
            # the isti'adha and the basmala said before the words: not followed (their words are also the Quran's)
            k = self.before(self.codes(self.piece), True)[0]
            if k < 0:
                self.known_at = now  # being said: the place is not lost
                return []
            piece = self.piece[k:]
            if not self.settled and len(piece) < FIRST_SOUNDS:
                return []
            p, q = None, ""
            for secs in (LIVE_S, TAIL_S):
                tail = [t for t in piece if t.t >= now - secs]
                q = self.codes(tail)
                p = self.loc.follow(q, self.pos, self.within) if len(q) >= 4 else None
                if (p is not None and p.score >= 0.55 and not p.maybe) or len(tail) == len(piece):
                    break
            if p is None or p.score < 0.55 or p.maybe:
                every = self.codes(piece)
                r = self.loc.read_on(every, self.pos, self.within) if len(every) >= 4 else None
                if r is not None and r.score >= READ_ON:
                    new = self.newest(piece, r.w1)
                    if new == "other":
                        return self.search(now) if now - self.known_at >= LOST_S else []
                    self.known_at = now
                    if new is not None:
                        return self.went_back(new)
                    if self.basmala_aside(r):
                        return []
                    self.shown = self.last_word = r.w1
                    skipped = self.loc.skipped(every, r.w0, r.w1)
                    return [{"type": "interim", "word": r.w1, "said": [r.w0, r.w1],
                             **({"skipped": skipped} if skipped else {})}, *self.place(r.w0, r.w1)]
            if p is None or p.score < 0.55:
                return self.search(now) if now - self.known_at >= LOST_S else []
            if len(q) < FAR_SOUNDS and self.s.word_start[p.w0] - self.pos > FAR:
                return []  # a few sounds, far on from the reciter: not believed yet
            new = self.newest(piece, p.w1)
            if new == "other":
                return self.search(now) if now - self.known_at >= LOST_S else []
            self.known_at = now
            if new is not None:
                return self.went_back(new)
            if self.basmala_aside(p):
                return []
            self.shown = p.w1
            # "said": the words just recited, shown at once in memorize mode; only when the place is sure
            if p.maybe:
                return [{"type": "interim", "word": p.w1, "said": None}]
            skipped = self.loc.skipped(q, p.w0, p.w1)
            self.last_word = p.w1
            return [{"type": "interim", "word": p.w1, "said": [p.w0, p.w1], **({"skipped": skipped} if skipped else {})},
                    *self.place(p.w0, p.w1)]
        return self.search(now)

    def newest(self, piece, w1):
        """The phrase's newest sounds judged on their own, the marker about to go to word w1 (where the last seconds
        as a whole fit). None: they are w1's words (or too few to tell). A word: the one they end in, before w1:
        the reciter went back and says words again; the last seconds still fit further on as a whole, by what was
        said before going back. "other": they fit neither: other words are being said (an ayah that goes on
        otherwise than this one), the marker stays."""
        if len(piece) < NEW_MIN:
            return None
        s = self.s
        q = self.codes(piece[-NEW_N:])
        first, last = (s.tok_word[self.within[0]], s.tok_word[self.within[1] - 1]) if self.within else (0, s.n_words - 1)
        lo, mid, hi = s.word_start[max(first, w1 - BACK_WORDS)], s.word_start[w1], s.after(min(last, w1 + 1))
        fit = self.loc.ends(q, lo, hi)
        here = max(fit[mid - lo + 1:])  # ending in word w1, or in the one after it
        back, at = 0, 0
        for j in range(1, mid - lo + 1):  # ending before w1: the nearest of the best
            if fit[j] >= back:
                back, at = fit[j], j
        if back >= BACK_MIN and back >= here + BACK_MARGIN:
            return s.tok_word[lo + at - 1]
        return "other" if here < HOLD * len(q) else None

    def went_back(self, w):
        """The reciter went back and is saying word w again: the marker is there."""
        self.shown = self.last_word = w
        return [{"type": "interim", "word": w, "said": [w, w]}, *self.place(w, w)]

    def unfit_end(self, q, place):
        """The end of a phrase that is not the words it was placed on, though its start is: other words were said
        from there (an ayah that begins like this one and goes on otherwise). (The last word that is, the sounds
        of q up to there); None when the whole phrase is these words, or when its end is the words further on in
        them (words left out between: skipped, not other words)."""
        s = self.s
        i, j = self.loc.fits_until(q, place.w0, place.w1)
        if len(q) - i < TRIM_SOUNDS or not j:
            return None
        at = s.word_start[place.w0] + j  # the first sound of the stream not said
        w = s.tok_word[at - 1]
        if 2 * (at - s.word_start[w]) < len(s.words[w]):
            w -= 1  # less than half of it said
        if w < place.w0 or w >= place.w1:
            return None
        rest, lo, hi = q[i:], s.word_start[w + 1], s.after(place.w1)
        if hi - lo >= len(rest) // 2 and 1 - self.loc._hw(rest, lo, hi)[0] / len(rest) >= TRIM_FIT:
            return None
        return w, i

    def search(self, now):
        """The whole Quran searched as the reciter speaks: the place unknown, or lost (not heard near the reciter).
        Found in the reciter's surah (or before any phrase was placed): there at once, the marker follows from now on,
        no pause needed; in another surah: offered (once a phrase)."""
        if not self.opts.find or now < self.next_find:
            return []
        self.next_find = now + FIND_EVERY_S
        q = self.codes(t for t in self.piece if t.t >= now - TAIL_S)
        if len(q) < 10:
            return []
        k = self.before(q, True)[0]
        if k < 0:
            return []  # the isti'adha (or the basmala) being said
        q = q[k:]
        if len(q) < 10:
            return []
        home = self.home if self.pos is not None else None
        found, cands = self.find(q, only=home) if home is not None else (None, [])
        if found and not self.has_ayah(found):
            found = None  # a basmala: tells nothing about the place
        if found is None:
            far, others = self.find(q, skip=home) if home is not None else self.find_first(q)
            found = far if far and self.has_ayah(far) else None
            cands = sorted(cands + others, key=lambda c: -c.score)[:5]
        if found is None:
            return [{"type": "interim", "candidates": [self.candidate(c) for c in cands]}] if self.pos is None else []
        if self.settled and self.sura[found.w0] != home:
            if self.offered or len(q) < ELSEWHERE_SOUNDS or found.w1 - found.w0 + 1 < ELSEWHERE_WORDS:
                return []
            self.offered = True
            return [{"type": "interim", "elsewhere": self.candidate(found)}]
        if self.settled and self.pos is not None and abs(self.s.word_start[found.w0] - self.pos) <= FWD:
            # where the reciter was all along (heard unclearly for a moment): no news
            self.known_at = now
            self.last_word = self.shown = found.w1
            return [{"type": "interim", "word": found.w1, "said": [found.w0, found.w1]}, *self.place(found.w0, found.w1)]
        self.at(found.w0)
        self.last_word = self.shown = found.w1
        return [{"type": "interim", "word": found.w1, "said": [found.w0, found.w1], "found": True},
                *self.place(found.w0, found.w1, True)]

    def find(self, q, only=None, skip=None, within=None, min_sounds=0, lead=0):
        """find_in, and again without a و and its vowel at the start of the phrase when that fits better: the model often
        writes one that was not said as a phrase begins (يا أيها heard as wa-ya ayyuha)."""
        full = self.find_in(q, only, skip, within, min_sounds, lead)
        if full[0] is not None or not self.lead_w(q):
            return full
        rest = self.find_in(q[2:], only, skip, within, min_sounds, lead)
        better = bool(rest[1]) and (not full[1] or rest[1][0].score > full[1][0].score)
        return rest if rest[0] is not None or better else full

    def lead_w(self, q):
        """The phrase starts with a و and a short vowel, and goes on past them."""
        return len(q) > 6 and q[0] == self.s.code("w") and any(q[1] == self.s.code(v) for v in "aiu")

    def find_in(self, q, only=None, skip=None, within=None, min_sounds=0, lead=0):
        """session.find: a clear place in the whole Quran (only in surah `only`, or in all but surah `skip`, or within
        sounds `within`; a lesson's own range wins), from `min_sounds` heard, fitting `lead` sounds better than the next
        best place, else with the phrases just before it."""
        within = self.within if self.within is not None else within
        cands = self.loc.candidates(q, 5, only=only, skip=skip, within=within)
        if len(q) >= min_sounds and self.clear_by(cands, len(q), lead):
            return cands[0], cands
        if self.recent:
            ctx = "".join(self.recent) + q
            wide = self.loc.candidates(ctx, 5, only=only, skip=skip, within=within)
            if len(ctx) >= min_sounds and self.clear_by(wide, len(ctx), lead):
                return self.loc.follow(q, self.s.word_start[wide[0].w0], within), wide
        return None, cands

    def clear_by(self, cands, n, lead):
        """Locator.clear, and the best place fits `lead` sounds better than the next (the candidates come best first)."""
        return self.loc.clear(cands, n) and (len(cands) < 2 or (cands[0].score - cands[1].score) * n >= lead - 0.05)

    def find_first(self, q):
        """The place unknown: a place that fits FIRST_LEAD sounds better than any other; the pages in view first (from
        NEAR_SOUNDS, unless a place elsewhere fits NEAR_BEAT sounds better); elsewhere in the Quran only from
        AWAY_SOUNDS, and when it fits clearly better than the best place on them. No pages given: the whole Quran."""
        if self.near is None:
            return self.find(q, lead=FIRST_LEAD)
        here, mine = self.find(q, within=self.near, min_sounds=NEAR_SOUNDS, lead=FIRST_LEAD)
        if here is not None and not self.better_elsewhere(q, here):
            return here, mine
        far, others = self.find(q, min_sounds=AWAY_SOUNDS, lead=FIRST_LEAD)
        if far is not None and mine and mine[0].score > far.score - NEAR_MARGIN:
            far = None
        both = mine + [o for o in others if not any(m.w0 <= o.w1 and o.w0 <= m.w1 for m in mine)]
        return far, sorted(both, key=lambda c: -c.score)

    def better_elsewhere(self, q, here):
        """A place off `here` fits the phrase NEAR_BEAT sounds better."""
        for o in self.loc.candidates(q, 5, within=self.within):
            if o.w1 < here.w0 or o.w0 > here.w1:
                return (o.score - here.score) * len(q) >= NEAR_BEAT - 0.05
        return False

    def before(self, q, going):
        """How many of the phrase's first sounds are the isti'adha, the basmala, or both, said before the words the
        reciter is about to say, and which came first; -1 (`going`: the phrase still being said): it may be one of
        them, its start heard so far. The place unknown: the isti'adha only (a basmala then tells where the reciter
        starts)."""
        ist = self.said(q, 0, self.s.istiadha, going)
        if ist < 0:
            return -1, "istiadha"
        if self.pos is None:
            return ist, "istiadha" if ist else None
        bas = self.said(q, ist, self.basmala, going)
        if bas < 0:
            return -1, "istiadha" if ist else "basmala"
        return (bas, "istiadha" if ist else "basmala") if bas else (ist, "istiadha" if ist else None)

    def said(self, q, frm, said, going):
        """The sounds of q from `frm` on as `said` (the isti'adha, or the basmala): said whole, where it ends in q; only
        its start so far (`going`): -1; else 0. Not when the words the reciter is about to say fit them as well (أعوذ
        بالله in 2:66, فاستعذ بالله in 16:98, the basmala in 27:30 or at the start of a surah)."""
        rest = q[frm:]
        if not said or not rest:
            return 0
        if len(rest) >= 0.7 * len(said):
            text = rest[:len(said) + 6]
            m = edlib.align(said, text, mode="HW", task="locations")
            d, (a, b) = m["editDistance"], m["locations"][0]
            if d <= SAID_FIT * len(said) and a is not None and a <= 3:
                return 0 if self.is_text(rest[a:b + 1], d) else frm + b + 1
        if not going:
            return 0
        # its start: also without a و (and its vowel) first, the model often hears one as a phrase begins
        code = self.s.code
        lead = 0 if rest[0] != code("w") else 2 if len(rest) > 1 and any(rest[1] == code(v) for v in "aiu") else 1
        parts = [rest, rest[lead:]] if lead and len(rest) > lead else [rest]
        fit = SAID_FIT if self.pos is None else SAID_START
        for part in parts:
            m = edlib.align(part, said, mode="HW", task="locations")
            d, a = m["editDistance"], m["locations"][0][0]
            if d <= fit * len(part) and a is not None and a <= 3 and not self.is_text(part, d):
                return -1
        return 0

    def is_text(self, part, d):
        """Do the words the reciter is about to say fit these sounds as well (at most d edits), from their first
        sounds?"""
        if self.pos is None:
            return False
        slack = min(TEXT_SLACK, len(part))
        hi = min(len(self.s.stream), self.pos + len(part) + slack)
        if hi <= self.pos:
            return False
        m = edlib.align(part, self.s.stream[self.pos:hi], mode="HW", task="locations")
        a = m["locations"][0][0]
        return m["editDistance"] <= d and a is not None and a <= slack

    def finish(self, up_to):
        """A phrase ended (session.final + judge, placing only: the judge judges the words)."""
        toks = self.piece[:up_to]
        self.piece = self.piece[up_to:]
        self.offered = False
        t0 = self.piece_t0
        t1 = toks[-1].t + 0.3
        if self.piece:
            self.piece_t0 = max(t1, self.piece[0].t - 0.3)
        heard = self.codes(toks)
        msg = {"type": "piece", "t0": js_round3(t0), "t1": js_round3(t1), "heard": self.s.to_arabic(heard)}
        # the isti'adha and the basmala said before the words: not placed (only the words after them)
        k, special = self.before(heard, False)
        if special:
            msg["special"] = special
        heard = heard[k:]
        out = []
        if len(heard) >= 4:
            p = self.judge(heard, msg)
            if p:
                out += self.place(p.w0, p.w1)
        return [msg, *out] if self.opts.pieces else out

    def judge(self, q, msg):
        place = self.loc.follow(q, self.pos, self.within) if self.pos is not None else None
        if (place is None or place.score < 0.6) and not self.opts.find:
            if place is not None and (place.score < 0.45 or len(q) < 12):
                place = None  # the page will give the place
        elif place is None or place.score < 0.6:
            # unknown or lost: the rest of the reciter's surah, then the rest of the Quran
            home = self.home
            found, cands = self.find(q, only=home) if home is not None else (None, [])
            if found and not self.has_ayah(found):
                found = None  # a basmala: tells nothing about the place
            if found is None:
                found, others = self.find(q, skip=home) if home is not None else self.find_first(q)
                cands = sorted(cands + others, key=lambda c: -c.score)[:5]
            msg["candidates"] = [self.candidate(c) for c in cands]
            if found and (place is None or found.score >= place.score + 0.15):
                if self.settled and self.sura[found.w0] != home:
                    # another surah: the reader is asked before going there (for a phrase long enough to tell)
                    if len(q) >= ELSEWHERE_SOUNDS and found.w1 - found.w0 + 1 >= ELSEWHERE_WORDS:
                        msg["elsewhere"] = self.candidate(found)
                    place = None
                else:
                    place = found
                    msg["found"] = True
            elif cands and cands[0].score >= 0.7 and not self.has_ayah(cands[0]):
                place = None  # said before any surah: tells nothing about the place
                msg["special"] = "basmala"
            elif place is not None and (place.score < 0.45 or len(q) < 12):
                place = None  # a short piece that fits this badly is noise (humming, a cough), not recitation
        if place is not None and self.basmala_aside(place):
            place = None
            msg["special"] = "basmala"
        if place is not None and place.score < TRIM_BELOW:
            cut = self.unfit_end(q, place)
            if cut:
                # the phrase ends in other words: they are not placed; where they are said is offered to the reader
                # (searched with the words that led there, which both places share)
                whole = place
                place = place._replace(w1=cut[0])
                other = q[max(0, cut[1] - LEAD_IN):]
                if self.opts.find and len(other) >= ELSEWHERE_SOUNDS and "elsewhere" not in msg:
                    found = self.find(other)[0]
                    if (found and self.has_ayah(found) and found.w1 - found.w0 + 1 >= ELSEWHERE_WORDS
                            and (found.w1 < whole.w0 or found.w0 > whole.w1 + BACK_WORDS)):
                        msg["elsewhere"] = self.candidate(found)
        if place is None:
            if msg.get("special") != "basmala" or self.pos is None:
                self.recent = (self.recent + [q])[-2:]
            return None
        self.recent = []
        w0, w1 = place.w0, place.w1
        if self.guessed is not None and msg["t0"] >= self.guessed_at - 0.5:
            # the marker jumped ahead as this phrase started: did the reciter go back instead? (The phrase before the
            # pause is often placed only just after the jump: it does not count.)
            self.back.append(w0 < self.guessed)
            self.guessed = None
        # When each word was said, spread over the phrase by its sounds (only shown, never judged).
        first = self.s.word_start[w0]
        total = self.s.after(w1) - first
        t0, t1 = msg["t0"], msg["t1"]

        def at(k):
            return js_round3(t0 + (t1 - t0) * (k - first) / total)

        skipped = self.loc.skipped(q, w0, w1)
        msg["words"] = [{"w": w, "v": "ok", "t0": at(self.s.word_start[w]), "t1": at(self.s.after(w))}
                        for w in range(w0, w1 + 1) if w not in skipped]
        msg.update(w0=w0, w1=w1, score=place.score, extras=[])
        if skipped:
            msg["skipped"] = skipped
        self.pos = self.s.after(w1)
        self.last_word = w1
        self.known_at = self.heard_s
        self.home = self.sura[w1]
        self.settled = True
        if self.shown is None or self.shown < w1 or self.shown > w1 + 40:
            self.shown = w1
        return place

    def has_ayah(self, p):
        return any(not self.s.is_basmala[w] for w in range(p.w0, p.w1 + 1))

    def basmala_aside(self, p):
        """Basmala words only, away from where the reciter is (neither the next words to say nor just before them): the
        basmala said, by habit, before reciting from inside a surah. It places nothing and the marker stays, rather
        than going to the next surah's basmala (at the end of a surah) or back to this one's. The basmala of a surah
        the reciter starts, or reads on into from the end of the one before, is where they are: followed as any
        words."""
        if self.has_ayah(p):
            return False
        if self.pos is None or self.pos >= len(self.s.stream):
            return True
        w = self.s.tok_word[self.pos]
        return p.w0 != w and p.w1 + 1 != w
