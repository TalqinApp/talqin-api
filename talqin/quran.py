"""The Quran for the site: every word with its display text and its expected sounds in the model's alphabet.

Each riwayah has its own (riwayat/): its Mushaf text, and the index built from it (data/<riwayah>/index.json), once,
with the phonemizer, one ayah at a time (ibtidaa at the ayah start, waqf at its end, as most recitation is paced). It
takes a few minutes and runs by itself on the first start of the server, or by hand:  python -m talqin.quran [riwayah]

At run time the words of the whole Quran form one sound stream (basmala before every surah but 9), searched
by locate.py; forms() phonemizes the exact stretch a person recited (with their own stops) for checker.py.
"""
import json
import sys
import unicodedata
from functools import lru_cache

from quranic_phonemizer import Phonemizer, available_variants

from .labels import fold_token, labels, piece_ref
from .riwayat import ALL, served

VOWELS = {"a", "a:", "i", "i:", "u", "u:"}


def split_words(text):
    """The words of an ayah as shown: split at spaces, with standalone marks (ۖ, ۞) joined to the previous word
    (to the next one at the ayah start)."""
    words, lead = [], ""
    for tok in text.split():
        if all(unicodedata.category(c)[0] in "MPSC" for c in tok):
            if words:
                words[-1] += " " + tok
            else:
                lead += tok + " "
        else:
            words.append(lead + tok)
            lead = ""
    return words


def word_tokens(res):
    """The model's sounds for every word of one phonemizer result, in order: [(ref, text, [sounds])]."""
    occ = {o.id: o.rule_id.value for o in res.rule_occurrences}
    out = {w.id: (w.ref, w.text, []) for w in res.words}
    for s in res.sounds:
        out[s.word_id][2].extend(fold_token(s.token, {occ[i] for i in s.rule_occurrence_ids}))
    return list(out.values())


def build(riwayah):
    reader = Phonemizer(riwayah=riwayah.phonemizer)
    basmala_res = Phonemizer(riwayah=riwayah.basmala_from).analyse("1:1")
    basmala = [toks for _, _, toks in word_tokens(basmala_res)]
    assert sum(basmala, []) == labels(basmala_res)[1]  # the basmala the model was trained on
    words, surahs, markers, fallback = [], {}, {}, 0
    for row in json.load(open(riwayah.text_path, encoding="utf-8")):
        s, a = row["sura_no"], row["aya_no"]
        if s not in surahs:
            surahs[s] = [s, row["sura_name_ar"].strip(), 0]
            if s != 9:
                for k, (text, toks) in enumerate(zip(riwayah.basmala_text.split(), basmala), 1):
                    words.append([text, s, 0, f"basmala:{s}:{k}", " ".join(toks)])
        surahs[s][2] = a
        markers[f"{s}:{a}"] = row["aya_no_marker"]
        shown = split_words(row["aya_text"])
        got = word_tokens(reader.analyse(f"{s}:{a}"))
        same = int(got[-1][0].split("-")[-1].split(":")[2]) == len(shown)  # same word count as the text shown
        fallback += not same
        for ref, text, toks in got:
            if same:
                nums = [int(r.split(":")[2]) for r in ref.split("-")]  # 72:16:1-72:16:2: two words read as one
                text = " ".join(shown[nums[0] - 1:nums[-1]])
            words.append([text, s, a, ref, " ".join(toks)])
        if a == 1:
            print(f"surah {s}: {len(words)} words so far", flush=True)
    index = riwayah.index_path
    index.parent.mkdir(parents=True, exist_ok=True)
    json.dump({"surahs": list(surahs.values()), "markers": markers, "words": words,
               "istiadha": [list(x) for x in riwayah.istiadha]}, open(index, "w", encoding="utf-8"), ensure_ascii=False)
    print(f"saved {index}: {len(words)} words, {fallback} ayahs shown with the phonemizer's own text")


class Quran:
    """One riwayah's index in memory, the sound stream, and the phonemizer for exact expected sounds."""

    def __init__(self, vocab, riwayah=None):
        self.riwayah = r = riwayah or served()[0]
        if not r.index_path.exists():
            build(r)
        d = json.load(open(r.index_path, encoding="utf-8"))
        self.surahs, self.markers, self.istiadha = d["surahs"], d["markers"], d["istiadha"]
        self.text, self.sura, self.ayah, self.ref, toks = (list(x) for x in zip(*d["words"]))
        self.toks = [t.split() for t in toks]
        # One character per sound, for edlib: plain ASCII (from the space on), which edlib reads as it is; any other
        # character it first maps one by one in Python, which made the whole-Quran search 14 times slower.
        base = 0x20 if max(vocab.values()) < 0x60 else 0x100
        self.char = {t: chr(base + i) for t, i in vocab.items()}
        unknown = {t for ts in self.toks for t in ts} - set(self.char)
        assert not unknown, f"sounds the model does not know: {unknown}"
        chars, self.tok_word, self.word_start = [], [], []
        for w, ts in enumerate(self.toks):
            self.word_start.append(len(chars))
            chars += [self.char[t] for t in ts]
            self.tok_word += [w] * len(ts)
        self.stream = "".join(chars)
        self.first_word = {}  # (sura, ayah) -> first word; ayah 0 = basmala
        for w, key in enumerate(zip(self.sura, self.ayah)):
            self.first_word.setdefault(key, w)
        self.stop_after = {w for w, t in enumerate(self.text) if any(c in t for c in r.stop_signs)}  # Mushaf stop signs
        self.reader = Phonemizer(riwayah=r.phonemizer)
        self.options = available_variants(r.phonemizer)
        self.alt_readers = {}

    def encode(self, tokens):
        return "".join(self.char[t] for t in tokens)

    def runs(self, w0, w1):
        """Split words w0..w1 where the phonemizer cannot read on: basmala words, another surah."""
        out, a = [], w0
        for w in range(w0 + 1, w1 + 2):
            if w > w1 or (self.ayah[w] == 0) != (self.ayah[a] == 0) or self.sura[w] != self.sura[a]:
                out.append((a, w - 1))
                a = w
        return out

    def _joins(self, w, v):
        return 0 <= w and v < len(self.ref) and self.ayah[w] and self.ayah[v] and self.sura[w] == self.sura[v]

    def _read(self, a, b, before=False, after=False, stops=(), variant=None):
        """Per-word sounds of ayah words a..b read as one stretch; before/after: read on from the word before a /
        into the word after b (wasl at that edge instead of ibtidaa / waqf); variant: (id, option) of a khilaf
        option of the riwayah to read instead of the default one. Also returns the riwayah's options that apply in
        the stretch: (variant id, active, the option read)."""
        lo = a - 1 if before and self._joins(a - 1, a) else a
        hi = b + 1 if after and self._joins(b, b + 1) else b
        stop_refs = tuple(self.ref[w].split("-")[-1] for w in stops if a <= w < b)
        words, options = self._phonemize(lo, hi, stop_refs, variant)
        return [list(t) for t in words[a - lo:b - lo + 1]], options

    @lru_cache(maxsize=8192)
    def _phonemize(self, lo, hi, stop_refs, variant):
        """The phonemizer's reading of words lo..hi, kept: forms() needs the same reading several times (the plain
        one for each way of joining the edges, again once the reciter's stops are known), at ~12 ms each. Only the
        sounds and the options are kept, as a whole result takes about 1 MB."""
        reader = self.reader if variant is None else self._alt(*variant)
        res = reader.analyse(piece_ref(self.ref[lo], self.ref[hi]), stop_refs=list(stop_refs))
        got = word_tokens(res)
        assert [r for r, _, _ in got] == self.ref[lo:hi + 1], (self.ref[lo], self.ref[hi])
        options = tuple((o["variant_id"], o["active"], o["selected"]) for o in res.variant_occurrences())
        return tuple(tuple(t) for _, _, t in got), options

    def _alt(self, vid, opt):
        if (vid, opt) not in self.alt_readers:
            self.alt_readers[vid, opt] = Phonemizer(riwayah=self.riwayah.phonemizer, variants={vid: opt})
        return self.alt_readers[vid, opt]

    @lru_cache(maxsize=4096)
    def forms(self, w0, w1, stops=()):
        """Every way words w0..w1 may correctly sound when recited as one stretch, each a list of per-word
        tokens. First the default (ibtidaa at w0, waqf at w1); then read on at either edge (the voice detector
        heard a pause the reciter did not make); with waqf/ibtidaa around `stops` (words followed by a short
        pause) and at the ayah ends inside the stretch; joined to a basmala said in the same breath; and every
        khilaf option of the riwayah that sounds different."""
        runs = self.runs(w0, w1)

        def whole(ayah_read, basmala_join=False):
            seq = []
            for i, (a, b) in enumerate(runs):
                if self.ayah[a] == 0:
                    seq += [list(self.toks[w]) for w in range(a, b + 1)]
                    continue
                part = ayah_read(i, a, b)
                if basmala_join and i and self.ayah[runs[i - 1][0]] == 0 and part[0][:1] == ["ʔ"] \
                        and self.text[a].startswith("ا") and part[0][1:2] and part[0][1] in VOWELS:
                    seq[-1] = seq[-1] + ["i"]  # ...الرَّحِيمِ اِ۬لْحَمْدُ: hamzat wasl dropped, the basmala keeps its kasra
                    part = [part[0][2:]] + part[1:]
                seq += part
            return seq

        last = len(runs) - 1
        out = [whole(lambda i, a, b: self._read(a, b)[0]),
               whole(lambda i, a, b: self._read(a, b, before=i == 0)[0]),
               whole(lambda i, a, b: self._read(a, b, after=i == last)[0]),
               whole(lambda i, a, b: self._read(a, b)[0], basmala_join=True)]
        ends = tuple(w for w in range(w0, w1) if self.ayah[w + 1] != self.ayah[w])  # reciters mostly stop there
        for st in sorted({tuple(stops), ends, tuple(sorted(set(stops) | set(ends)))} - {()}):
            out.append(whole(lambda i, a, b: self._read(a, b, stops=st)[0]))
        for a, b in runs:
            if self.ayah[a] == 0:
                continue
            for vid, active, selected in self._read(a, b)[1]:
                if not active or self._same_sounds(vid):
                    continue
                for opt in self.options[vid]["options"]:
                    if opt != selected:
                        alt = self._read(a, b, variant=(vid, opt))[0]
                        seq = list(out[0])
                        seq[a - w0:b - w0 + 1] = alt
                        out.append(seq)
        unique = []
        for seq in out:
            if seq not in unique:
                unique.append(seq)
        return unique

    @lru_cache(maxsize=4096)
    def ways(self, w):
        """How word w may correctly sound: {tokens: contexts}, a context being (read on from the word before, read on
        into the word after), or "option" for another option of the riwayah that sounds different. Empty for basmala
        words."""
        if self.ayah[w] == 0:
            return {}
        out = {}
        for before in (False, True) if self._joins(w - 1, w) else (False,):
            for after in (False, True) if self._joins(w, w + 1) else (False,):
                toks, options = self._read(w, w, before=before, after=after)
                out.setdefault(tuple(toks[0]), set()).add((before, after))
        for vid, active, selected in options:  # of the last read: reading on at both sides where it can
            if not active or self._same_sounds(vid):
                continue
            for opt in self.options[vid]["options"]:
                if opt != selected:
                    toks = self._read(w, w, before=before, after=after, variant=(vid, opt))[0]
                    out.setdefault(tuple(toks[0]), set()).add("option")
        return out

    def _same_sounds(self, vid):
        """Does khilaf selector vid only choose between shades the model does not hear apart (labels.py)?"""
        return vid in self.riwayah.fold_safe or vid.startswith(self.riwayah.fold_safe_prefix)

    def display(self):
        """What the page needs to show the text: surahs, ayah markers, Mushaf page and juz of every ayah, every word."""
        pages = {f"{r['sura_no']}:{r['aya_no']}": [int(r["page"].split("-")[0]), r["jozz"]]  # "85-86": on its first page
                 for r in json.load(open(self.riwayah.text_path, encoding="utf-8"))}
        return {"surahs": self.surahs, "markers": self.markers, "pages": pages,
                "words": [[t, s, a] for t, s, a in zip(self.text, self.sura, self.ayah)],
                "istiadha": [t for t, _ in self.istiadha]}


assert split_words("ذَٰلِكَ اَ۬لْكِتَٰبُ ۖ لَا") == ["ذَٰلِكَ", "اَ۬لْكِتَٰبُ ۖ", "لَا"]
assert split_words("۞ وَيَدْعُ اُ۬لِانسَٰنُ") == ["۞ وَيَدْعُ", "اُ۬لِانسَٰنُ"]

if __name__ == "__main__":
    for rid in sys.argv[1:] or [r.id for r in served()]:
        build(ALL[rid])
