"""The search (locate.py) where readers met it: a phrase started again after a stop, the first sounds said as one
starts (أَلَا with its hamza, as the ayah before begins, where the index reads on وَلَا) stays where the reciter
reads on, from its very first sounds; and the words left out of a phrase are found as skipped, while a phrase said
whole has none. On the server's own sound index (data/warsh/core/sounds.json, as the devices search it).

Run:  python -m pytest talqin/test_locate.py
"""
import json
from pathlib import Path

import pytest

from .core.sounds import Sounds
from .locate import Locator, distance

DATA = Path(__file__).resolve().parents[1] / "data" / "warsh" / "core"


class SoundsLocator(Locator):
    """locate.py's search on the server's sounds (as the devices search them)."""

    def __init__(self, sounds):  # noqa: super().__init__ builds the spans from the Quran index, which sounds.json has
        self.q = sounds
        self.spans = sounds.spans


@pytest.fixture(scope="module")
def index():
    s = Sounds(json.load(open(DATA / "sounds.json", encoding="utf-8")))
    words = json.load(open(DATA / "quran.json", encoding="utf-8"))["words"]
    return s, SoundsLocator(s), [(w[1], w[2]) for w in words]


def words_of(where, sura, ayah):
    return [w for w, x in enumerate(where) if x == (sura, ayah)]


def sounds_of(s, ws):
    return "".join(s.words[w] for w in ws)


def test_reads_on_after_a_stop(index):
    s, loc, where = index
    a11, a12 = words_of(where, 2, 11), words_of(where, 2, 12)
    k = a12.index(next(w for w in a12[1:] if s.words[w] != s.words[a11[0]] and s.words[w][1:] == s.words[a11[0]][1:]))
    # after "...كَمَآ ءَامَنَ اَ۬لسُّفَهَآءُۖ" (a stop): "أَلَا إِنَّهُمْ هُمُ اُ۬لسُّفَهَآءُ", the first word as ayah 11 begins it
    said = s.words[a11[0]] + sounds_of(s, a12[k + 1:k + 4])
    pos = s.word_start[a12[k]]
    for n in range(4, len(said) + 1):
        p = loc.follow(said[:n], pos)
        assert where[p.w1] == (2, 12), f"{n} sounds heard: placed at {where[p.w1]}"


def test_skipped_words(index):
    s, loc, where = index
    a12 = words_of(where, 2, 12)
    whole = sounds_of(s, a12)
    assert loc.skipped(whole, a12[0], a12[-1]) == []
    # a word of four sounds or more left out in the middle of the ayah: skipped; a short one is not (the model's miss)
    for w in a12[3:-3]:
        left = sounds_of(s, [x for x in a12 if x != w])
        p = loc.follow(left, s.word_start[a12[0]])
        assert (p.w0, p.w1) == (a12[0], a12[-1])
        got = loc.skipped(left, p.w0, p.w1)
        if len(s.words[w]) >= 4 and s.words[w] not in (s.words[w - 1], s.words[w + 1]):
            assert w in got, f"{w} left out, skipped {got}"
        assert all(x == w or s.words[x] == s.words[w] for x in got), f"{w} left out, skipped {got}"


def test_distance_is_edlibs():
    assert distance("waSarri", "waminSarri") == 3 and distance("", "ab") == 2 and distance("ab", "") == 2
