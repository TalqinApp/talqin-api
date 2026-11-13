"""Where in the Quran: finds what was heard in the whole-Quran sound stream built by quran.py."""
import re
from collections import Counter, namedtuple

import edlib

BACK, FWD = 600, 600  # follow window, in sounds around where the reciter was (about 80 words each way)
BACK_BY = 2  # going back must fit better than reading on by more than this many sounds (or a tenth of them)
SKIP_SOUNDS = 4  # words left out of a phrase count as skipped from this many sounds unheard (one short word unheard is
# as often the model's miss)
# score: 1 - edit distance per heard sound; maybe: when other places nearby fit as well (follow), the last
# word at each of them, nearest first (empty when the place is sure)
Place = namedtuple("Place", "score w0 w1 maybe", defaults=((),))


def fit(q, t):
    """(edit distance, sounds matched exactly - edit distance) of q against all of t. The second one ranks word
    ranges: by edit distance alone, a skipped word looks like a swapped one (وَمِنْ | غَاسِقٍ heard for
    وَمِنْ شَرِّ غَاسِقٍ fits the range starting at شَرِّ better: ومن "said as" شر is 3 edits, a left-out
    شر is 4), though only the range starting at وَمِنْ matches what was said sound for sound."""
    m = edlib.align(q, t, task="path")
    same = sum(int(n) for n, op in re.findall(r"(\d+)([=XID])", m["cigar"] or "") if op == "=")
    return m["editDistance"], same - m["editDistance"]


assert fit("wamin", "waminSarri") == (5, 0) and fit("wamin", "Sarri")[1] < 0  # left out beats swapped


def distance(q, t):
    """Edit distance of q against all of t (edlib's "NW")."""
    return edlib.align(q, t)["editDistance"] if q and t else max(len(q), len(t))


class Locator:
    def __init__(self, quran):
        self.q = quran
        self.spans = []  # (first sound, end sound) of each surah
        for s, _, _ in quran.surahs:
            w0 = quran.first_word.get((s, 0), quran.first_word[s, 1])
            self.spans.append(quran.word_start[w0])
        self.spans = list(zip(self.spans, self.spans[1:] + [len(quran.stream)]))

    def _hw(self, q, lo, hi):
        m = edlib.align(q, self.q.stream[lo:hi], mode="HW", task="locations")
        return m["editDistance"], [(lo + a, lo + b) for a, b in m["locations"]]

    def words(self, q, a, b, within=None):
        """Place of the words heard as q, found at sounds a..b of the stream (its words within sounds [within), if
        given)."""
        tw = self.q.tok_word
        first, last = (tw[within[0]], tw[within[1] - 1]) if within else (0, len(self.q.toks) - 1)
        hits = Counter(self.q.tok_word[a:b + 1])
        ws = [w for w in sorted(hits) if 2 * hits[w] >= len(self.q.toks[w])] or sorted(hits)
        best = None
        # The alignment may stop a sound short of an edge word or borrow one from a neighbour: keep the
        # word range whose sounds fit what was heard best (see fit; the found one wins ties).
        for x0, x1 in [(ws[0], ws[-1])] + [(ws[0] + i, ws[-1] + j) for i in (-1, 0, 1) for j in (-1, 0, 1)]:
            if first <= x0 <= x1 <= last:
                t = self.q.stream[self.q.word_start[x0]:self.q.word_start[x1] + len(self.q.toks[x1])]
                d, s = fit(q, t)
                if best is None or s > best[1]:
                    best = (d, s, x0, x1)
        return Place(round(1 - best[0] / len(q), 3), best[2], best[3])

    def candidates(self, q, k=5, only=None, skip=None, within=None):
        """The k best places in the whole Quran (only in surah `only`, or in all but surah `skip`, when given), best
        first, without overlaps. Only within sounds [within) when given (a lesson's ayahs)."""
        found = []
        for s, (lo, hi) in enumerate(self.spans, 1):
            if (only is not None and s != only) or s == skip:
                continue
            if within:
                lo, hi = max(lo, within[0]), min(hi, within[1])
                if lo >= hi:
                    continue
            d, locs = self._hw(q, lo, hi)
            found += [(d, a, b) for a, b in locs[:6]]
        out = []
        for d, a, b in sorted(found)[:4 * k]:
            p = self.words(q, a, b, within)
            if not any(p.w0 <= o.w1 and o.w0 <= p.w1 for o in out):
                out.append(p)
        return sorted(out, key=lambda p: -p.score)[:k]

    def read_on(self, q, pos, within=None):
        """Place of q read on from sound `pos`, where the reciter was (or from a word or two before it: said again
        after a breath): q lined up with the words from there, as far on as it goes (edlib's prefix mode, "SHW"; on
        a tie, the furthest end). A phrase that reads on fits it whatever other places share its words, so the live
        marker can follow while follow is unsure or hears too little in its last seconds. Only within sounds [within)
        when given (a lesson's ayahs). None at the end of the Quran (or of within)."""
        stream, tok_word, word_start = self.q.stream, self.q.tok_word, self.q.word_start
        lo, hi = within or (0, len(stream))
        if not q or pos >= hi:
            return None
        w = tok_word[pos]
        best = None  # edit distance, first sound, last sound
        for back in (0, 1, 2):
            if w - back < 0 or word_start[w - back] < lo:
                break
            start = word_start[w - back]
            m = edlib.align(q, stream[start:min(hi, start + 2 * len(q) + 12)], mode="SHW", task="locations")
            used = max(e for _, e in m["locations"]) + 1
            if best is None or m["editDistance"] < best[0]:  # going back must fit better
                best = (m["editDistance"], start, start + max(used, 1) - 1)
        if best is None:
            return None
        d, start, end = best
        w0, w1 = tok_word[start], tok_word[end]
        if w1 > w0 and 2 * (end - word_start[w1] + 1) < len(self.q.toks[w1]):
            w1 -= 1  # less than half of the last word heard yet
        return Place(round(1 - d / len(q), 3), w0, w1)

    def follow(self, q, pos, within=None):
        """Place of q when the reciter was last at sound `pos`: reading on wins unless going back fits clearly
        better (a repeat), because nearby ayahs share phrases. Among places that fit exactly as well, the
        nearest to `pos` (repeating what was just said beats the next copy of it: فَبِأَيِّ ءَالَآءِ رَبِّكُمَا
        in ar-Rahman). When other places fit as well or nearly (وَمِن شَرِّ starts 113:3, 113:4 and 113:5),
        `maybe` lists them for the log; the live marker takes the nearest and corrects itself when a word
        tells them apart. Only within sounds [within) when given (a lesson's ayahs: the reciter's place is inside
        them)."""
        start, end = within or (0, len(self.q.stream))
        lo, hi = max(start, pos - BACK), min(end, pos + FWD + 3 * len(q))
        full = self._hw(q, lo, hi)
        fs = max(lo, pos - 2)
        fwd = self._hw(q, fs, hi) if fs < hi - len(q) // 2 else full
        # Same end but a better start: the reciter went back a word or two after the pause.
        back = full[1][0][1] == fwd[1][0][1] and full[0] < fwd[0]
        # Going back only when it fits clearly better: by more than a tenth of the sounds, and more than BACK_BY (the
        # first sounds of a phrase are said as after a stop, أَلَا where the index reads on وَلَا, which is how the
        # ayah before begins)
        d, locs = fwd if fwd[0] <= full[0] + max(BACK_BY, 0.1 * len(q)) and not back else full
        if d == full[0]:
            locs = full[1]
        def near(loc):  # sounds between pos and the place; reading on first when equal
            return max(loc[0] - pos, pos - 1 - loc[1], 0), loc[0] < pos

        a, b = min(locs, key=near)
        alike = locs + (full[1][:1] if d > full[0] else [])  # a place back fits a bit better: not sure either
        ends = list(dict.fromkeys(self.q.tok_word[e] for _, e in sorted(alike, key=near)))
        return self.words(q, a, b, within)._replace(maybe=tuple(ends[:3]) if len(ends) > 1 else ())

    def skipped(self, q, w0, w1):
        """The words of w0..w1 that q leaves out, in runs of at least SKIP_SOUNDS sounds: words skipped. A word is
        left out when taking it out of the words lets q fit them better by (nearly) all its sounds: the best alignment
        needs at most one in eight of them (whichever of several equally good paths edlib takes, as when two words end
        alike: إِنَّهُمْ هُمُ). A run is checked whole the same way, its ends that do not hold left out of it. (On the
        model's predictions of 3,631 reviewed clips: no word wrongly skipped; one word taken out of a phrase found 59%
        of the time, the others mixed up with the words around it.)"""
        start, toks = self.q.word_start, self.q.toks
        base = start[w0]
        t = self.q.stream[base:start[w1] + len(toks[w1])]
        d = distance(q, t)

        def needed2(a, b):  # twice the sounds of words a..b the best alignment needs
            x, y = start[a] - base, start[b] + len(toks[b]) - base
            return distance(q, t[:x] + t[y:]) + (y - x) - d

        need = {}  # each word's own, for the runs
        out, run = [], []

        def done():
            # a run checked whole: while it does not hold, the end the alignment needs more goes (the last on a tie)
            while run:
                n = sum(len(toks[w]) for w in run)
                if n < SKIP_SOUNDS:
                    break
                if needed2(run[0], run[-1]) <= 2 * (n // 8):
                    out.extend(run)
                    break
                run.pop(0 if need[run[0]] > need[run[-1]] else -1)
            run.clear()

        for w in range(w0, w1 + 1):
            need[w] = needed2(w, w) if toks[w] else None
            if need[w] is not None and need[w] <= 2 * (len(toks[w]) // 8):
                run.append(w)
            else:
                done()
        done()
        return out

    def clear(self, cands, n):
        """Is the best candidate a clear answer: a long enough piece and a good fit with nothing close, or a
        long piece heard sound for sound where every other place differs (الحمد لله رب العالمين is 1:1; the
        five وَالحمد لله رب العالمين are one sound off, so 96% against 100%)?"""
        if not cands or n < 10 or cands[0].score < 0.7:
            return False
        return len(cands) == 1 or cands[0].score - cands[1].score >= 0.08 or (
            cands[0].score == 1 and cands[1].score < 1 and n >= 15)
