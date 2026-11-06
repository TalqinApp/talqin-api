"""Where in the Quran: finds what was heard in the whole-Quran sound stream built by quran.py."""
import re
from collections import Counter, namedtuple

import edlib

BACK, FWD = 600, 600  # follow window, in sounds around where the reciter was (about 80 words each way)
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

    def words(self, q, a, b):
        """Place of the words heard as q, found at sounds a..b of the stream."""
        hits = Counter(self.q.tok_word[a:b + 1])
        ws = [w for w in sorted(hits) if 2 * hits[w] >= len(self.q.toks[w])] or sorted(hits)
        best = None
        # The alignment may stop a sound short of an edge word or borrow one from a neighbour: keep the
        # word range whose sounds fit what was heard best (see fit; the found one wins ties).
        for x0, x1 in [(ws[0], ws[-1])] + [(ws[0] + i, ws[-1] + j) for i in (-1, 0, 1) for j in (-1, 0, 1)]:
            if 0 <= x0 <= x1 < len(self.q.toks):
                t = self.q.stream[self.q.word_start[x0]:self.q.word_start[x1] + len(self.q.toks[x1])]
                d, s = fit(q, t)
                if best is None or s > best[1]:
                    best = (d, s, x0, x1)
        return Place(round(1 - best[0] / len(q), 3), best[2], best[3])

    def candidates(self, q, k=5, only=None, skip=None):
        """The k best places in the whole Quran (only in surah `only`, or in all but surah `skip`, when given), best
        first, without overlaps."""
        found = []
        for s, (lo, hi) in enumerate(self.spans, 1):
            if (only is not None and s != only) or s == skip:
                continue
            d, locs = self._hw(q, lo, hi)
            found += [(d, a, b) for a, b in locs[:6]]
        out = []
        for d, a, b in sorted(found)[:4 * k]:
            p = self.words(q, a, b)
            if not any(p.w0 <= o.w1 and o.w0 <= p.w1 for o in out):
                out.append(p)
        return sorted(out, key=lambda p: -p.score)[:k]

    def follow(self, q, pos):
        """Place of q when the reciter was last at sound `pos`: reading on wins unless going back fits clearly
        better (a repeat), because nearby ayahs share phrases. Among places that fit exactly as well, the
        nearest to `pos` (repeating what was just said beats the next copy of it: فَبِأَيِّ ءَالَآءِ رَبِّكُمَا
        in ar-Rahman). When other places fit as well or nearly (وَمِن شَرِّ starts 113:3, 113:4 and 113:5),
        `maybe` lists them for the log; the live marker takes the nearest and corrects itself when a word
        tells them apart."""
        lo, hi = max(0, pos - BACK), min(len(self.q.stream), pos + FWD + 3 * len(q))
        full = self._hw(q, lo, hi)
        fs = max(lo, pos - 2)
        fwd = self._hw(q, fs, hi) if fs < hi - len(q) // 2 else full
        # Same end but a better start: the reciter went back a word or two after the pause.
        back = full[1][0][1] == fwd[1][0][1] and full[0] < fwd[0]
        d, locs = fwd if fwd[0] <= full[0] + 0.1 * len(q) and not back else full
        if d == full[0]:
            locs = full[1]
        def near(loc):  # sounds between pos and the place; reading on first when equal
            return max(loc[0] - pos, pos - 1 - loc[1], 0), loc[0] < pos

        a, b = min(locs, key=near)
        alike = locs + (full[1][:1] if d > full[0] else [])  # a place back fits a bit better: not sure either
        ends = list(dict.fromkeys(self.q.tok_word[e] for _, e in sorted(alike, key=near)))
        return self.words(q, a, b)._replace(maybe=tuple(ends[:3]) if len(ends) > 1 else ())

    def clear(self, cands, n):
        """Is the best candidate a clear answer: a long enough piece and a good fit with nothing close, or a
        long piece heard sound for sound where every other place differs (الحمد لله رب العالمين is 1:1; the
        five وَالحمد لله رب العالمين are one sound off, so 96% against 100%)?"""
        if not cands or n < 10 or cands[0].score < 0.7:
            return False
        return len(cands) == 1 or cands[0].score - cands[1].score >= 0.08 or (
            cands[0].score == 1 and cands[1].score < 1 and n >= 15)
