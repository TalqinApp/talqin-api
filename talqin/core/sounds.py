"""The Quran as the devices search it, read from the server's own sounds.json (what /v1/riwayat/{id}/sounds sends):
the same one-character-per-sound stream, for the Python copy of the device's tracker (tracker.py). The Python copy of
packages/tracker/src/sounds.ts, on characters (as locate.py searches) rather than numbers."""
import unicodedata

from ..locate import Locator


class Sounds:
    def __init__(self, data):
        self.data = data
        self.chars = data["chars"]  # sound -> its one character
        self.sound = {c: s for s, c in data["chars"].items()}  # character -> sound
        self.words = data["words"]  # every word's sounds, as characters
        self.n_words = len(self.words)
        self.word_start, self.tok_word, at = [], [], 0
        for w, chars in enumerate(self.words):
            self.word_start.append(at)
            self.tok_word += [w] * len(chars)
            at += len(chars)
        self.stream = "".join(self.words)
        self.toks = self.words  # locate.py only counts a word's sounds
        self.spans = [tuple(s) for s in data["spans"]]  # each surah's stretch of the stream
        self.is_basmala = [False] * self.n_words
        for w in data["basmala"]:
            self.is_basmala[w] = True
        self.istiadha = data["istiadha"]
        self.version = data["version"]

    def code(self, token):
        """The model's sound (as tokens.txt writes it) as a character; None for a sound the index does not know."""
        return self.chars.get(token)

    def after(self, w):
        """The end of word w in the stream (where the reciter is once they said it)."""
        return self.word_start[w] + len(self.words[w])

    def to_arabic(self, codes):
        """Sounds written as plain Arabic letters with harakat (checker.py's to_arabic), to show what was heard."""
        a = self.data["arabic"]
        letters, haraka, long, shadda, sukun = a["letters"], a["haraka"], a["long"], a["shadda"], a["sukun"]
        toks = [self.sound[c] for c in codes]

        def vowel(t):
            return t in long or t in haraka

        def base(t):
            half = t[:len(t) >> 1]
            return half if half + half == t else t

        out = ""
        for i, t in enumerate(toks):
            if vowel(t):
                if not out or vowel(toks[i - 1]):
                    out += "ا"  # a vowel with no consonant before it
                out += haraka[t[0]] + long.get(t, "")
            else:
                out += letters.get(base(t), "") + (shadda if base(t) != t else "")
                if i + 1 == len(toks) or not vowel(toks[i + 1]):
                    out += sukun
        return unicodedata.normalize("NFC", out)


class SoundsLocator(Locator):
    """locate.py's own search, on these sounds (so the answers are the reference ones)."""

    def __init__(self, sounds):  # noqa: super().__init__ builds the spans from the Quran index, which sounds.json has
        self.q = sounds
        self.spans = sounds.spans
