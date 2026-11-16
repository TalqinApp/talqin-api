"""Where in the Quran: finds what was heard in the whole-Quran sound stream built by quran.py."""
import re
from collections import Counter, namedtuple

import edlib
import numpy as np

BACK, FWD = 600, 600  # follow window, in sounds around where the reciter was (about 80 words each way)
JUMP = 3  # going back to a word's start to say it again counts as this many wrong sounds: a stutter or one very short
# word heard twice is not a repeat, a word of four sounds or more said again is
BACK_BY = 2  # reading on may fit worse than going back by this many sounds when they are the phrase's first ones...
LEAD = 2  # ...these: a phrase's first sounds are said as after a stop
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
        # Going back only when it fits clearly better: by more than a tenth of the sounds. Reading on also wins when
        # it fits worse by up to BACK_BY sounds that are the phrase's first ones, said as after a stop (أَلَا where
        # the index reads on وَلَا, which is how the ayah before begins): without them it fits as well. A sound
        # or two wrong further in (غَاسِقٍ said again after وَمِن شَرِّ, where reading on is حَاسِدٍ) is a repeat.
        on = fwd[0] <= full[0] + 0.1 * len(q)
        if not on and fwd[0] <= full[0] + BACK_BY:  # (under six sounds: too few to tell a repeat, reading on)
            on = len(q) < 2 * LEAD + 2 or self._hw(q[LEAD:], fs, hi)[0] <= full[0] + 0.1 * len(q)
        d, locs = fwd if on and not back else full
        if d == full[0]:
            locs = full[1]
        def near(loc):  # sounds between pos and the place; reading on first when equal
            return max(loc[0] - pos, pos - 1 - loc[1], 0), loc[0] < pos

        a, b = min(locs, key=near)
        alike = locs + (full[1][:1] if d > full[0] else [])  # a place back fits a bit better: not sure either
        ends = list(dict.fromkeys(self.q.tok_word[e] for _, e in sorted(alike, key=near)))
        return self.words(q, a, b, within)._replace(maybe=tuple(ends[:3]) if len(ends) > 1 else ())

    def ends(self, q, lo, hi):
        """The last sounds of q judged on their own against sounds [lo, hi) of the stream: for each place there (and
        before its first sound), how well they fit the text ending at it: sounds matched minus sounds wrong (heard
        or of the text), over as many of q's last sounds as fit best (0: none). A list of hi - lo + 1 numbers. Where
        the reciter is now shows in what they said last, whatever came before it in the phrase (words said again,
        the start of an ayah that begins like another one)."""
        t = self.q.stream[lo:hi]
        row = [0] * (len(t) + 1)
        for c in q:
            diag = 0
            for j in range(1, len(row)):
                up = row[j]
                best = diag + (1 if c == t[j - 1] else -1)
                if up - 1 > best:
                    best = up - 1
                if row[j - 1] - 1 > best:
                    best = row[j - 1] - 1
                row[j] = best if best > 0 else 0
                diag = up
        return row

    def fits_until(self, q, w0, w1):
        """How far q fits words w0..w1 from their start: (sounds of q, sounds of the words) where the fit is at its
        best (sounds matched minus sounds wrong; the furthest such point). What q says after it is not these
        words."""
        t = self.q.stream[self.q.word_start[w0]:self.q.word_start[w1] + len(self.q.toks[w1])]
        row = [-j for j in range(len(t) + 1)]
        best, bi, bj = 0, 0, 0
        for i, c in enumerate(q, 1):
            diag, row[0] = row[0], -i
            for j in range(1, len(row)):
                up = row[j]
                v = diag + (1 if c == t[j - 1] else -1)
                if up - 1 > v:
                    v = up - 1
                if row[j - 1] - 1 > v:
                    v = row[j - 1] - 1
                row[j] = v
                diag = up
                if v >= best:
                    best, bi, bj = v, i, j
        return bi, bj

    def passes(self, q, w0, w1, pad=3):
        """q as words read more than once: the reciter went back to the start of an earlier word and read on from
        there again (a repeat, a correction), once or several times, with no pause long enough to end the phrase.
        ([(first heard sound, end heard sound, first word, last word)], edits): one entry per pass, in the order said,
        and the wrong sounds left once the going back is taken out. None when q is read straight through.

        One alignment of q with the words around w0..w1 (where q was placed as if read straight through), in which
        going back to a word's start costs JUMP. Each pass is then a phrase of its own for the checker; a word
        started and left before going back is not one of its words."""
        Q = self.q
        a, b = max(0, w0 - pad), min(len(Q.toks) - 1, w1 + pad)
        base = Q.word_start[a]
        t = Q.stream[base:Q.word_start[b] + len(Q.toks[b])]
        n, m = len(q), len(t)
        if n < 8 or not m:
            return None
        qa, ta = (np.frombuffer(x.encode("utf-32-le"), np.uint32) for x in (q, t))
        starts = np.zeros(m + 1, bool)
        starts[[Q.word_start[w] - base for w in range(a, b + 1)]] = True
        # Costs in 256ths of a sound, so that ties go one way: reading straight on rather than going back when both
        # fit as well (16 more for going back), and a sound heard at the turn given to the word before it rather
        # than put before the word gone back to (1 more there: a word said as at a stop, اَ۬لصَّلَوٰهْ, keeps its last sound)
        one, turn = 256, JUMP * 256 + 16
        ar = np.arange(m + 1) * one
        extra = one + starts  # a sound heard that is not in the text
        D = np.zeros((n + 1, m + 1), np.int32)  # the cost to hear q[:i] ending at sound j of t (from anywhere in t)
        jumps = {}  # (i, j) -> (the sound gone back from, the cost there)
        for i in range(1, n + 1):
            prev = D[i - 1]
            row = prev + extra
            row[1:] = np.minimum(row[1:], prev[:-1] + (ta != qa[i - 1]) * one)
            row = np.minimum.accumulate(row - ar) + ar  # sounds of the text not heard
            back = np.full(m + 1, (n + m + 8) * one, np.int64)
            back[:-1] = np.minimum.accumulate(row[::-1])[::-1][1:] + turn  # from the best later sound
            better = np.flatnonzero(starts & (back < row))
            if len(better):
                for j in better:
                    jumps[i, int(j)] = (int(j) + 1 + int(np.argmin(row[j + 1:])), int(back[j]))
                    row[j] = back[j]
                row = np.minimum.accumulate(row - ar) + ar
            D[i] = row
        i, j = n, int(np.argmin(D[n]))
        edits, out, h1, r1 = int(D[n, j]) // one, [], n, j
        for _ in range(4 * (n + m) + 8):
            if i == 0:
                break
            d = D[i, j]
            if j and d == D[i - 1, j - 1] + (ta[j - 1] != qa[i - 1]) * one:
                i, j = i - 1, j - 1
            elif d == D[i - 1, j] + extra[j]:
                i -= 1
            elif (i, j) in jumps and d == jumps[i, j][1]:
                out.append((i, h1, j, r1))
                h1, j = i, jumps[i, j][0]
                r1 = j
            elif j and d == D[i, j - 1] + one:
                j -= 1
            else:
                return None
        else:
            return None
        out.append((0, h1, j, r1))
        if len(out) < 2:
            return None
        out.reverse()
        found = []
        for k, (h0, h1, r0, r1) in enumerate(out):
            if r1 <= r0:
                continue
            x0, x1 = Q.tok_word[base + r0], Q.tok_word[base + r1 - 1]
            if k == 0 and 2 * (Q.word_start[x0] + len(Q.toks[x0]) - base - r0) < len(Q.toks[x0]):
                x0 += 1  # less than half of the first word heard
            done = base + r1 - Q.word_start[x1]  # sounds of the last word reached
            if done < len(Q.toks[x1]) and (k < len(out) - 1 or 2 * done < len(Q.toks[x1])):
                x1 -= 1  # left before its end (the last pass: less than half of it heard)
            if x0 <= x1:
                found.append((h0, h1, x0, x1))
        return (found, edits) if len(found) > 1 else None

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
