"""The teacher: a verdict for every word of one recited piece, from what the model heard and where it is.

Verdicts: ok, tashkeel (only vowels or shadda differ), letter, missing (nothing heard for the word), unsure
(a tashkeel/letter difference heard with low confidence), plus extra words between words.
A word is ok if it sounds like ANY correct form of it (quran.forms: waqf/wasl at the edges and at the
reciter's stops, basmala joined, Warsh khilaf options).
"""
import re
import unicodedata

import edlib

from .quran import VOWELS

UNSURE = 80  # % confidence under which a difference is only "unsure" (about half of the false alarms fall under it)
EXTRA = 3  # sounds between two words from which they are an extra word, not a slip of a neighbour
LETTER = {"b": "ب", "t": "ت", "θ": "ث", "ʒ": "ج", "ħ": "ح", "x": "خ", "d": "د", "ð": "ذ", "r": "ر", "z": "ز",
          "s": "س", "ʃ": "ش", "sˤ": "ص", "dˤ": "ض", "tˤ": "ط", "ðˤ": "ظ", "ʕ": "ع", "ɣ": "غ", "f": "ف", "q": "ق",
          "k": "ك", "l": "ل", "m": "م", "n": "ن", "h": "ه", "w": "و", "j": "ي", "ʔ": "ء"}
HARAKA = {"a": "َ", "i": "ِ", "u": "ُ"}
LONG = {"a:": "ا", "i:": "ي", "u:": "و"}
SHADDA, SUKUN = "ّ", "ْ"
# Why a word's correct sound differs from its spelling, for the common case readers ask about.
DROPPED_MADD = ("حرفُ المدّ في آخر الكلمة يُكتب ولا يُنطق في الوصل: الكلمة التالية تبدأ بساكن (التقاء الساكنين)، "
                "فيُقرأ قصيرًا. يُنطق ممدودًا فقط إذا وقفتَ على هذه الكلمة.")


def dropped_madd(exp, got, text):
    """The word ends in a madd letter the reader pronounced, though reading on drops it (خَلَقْنَا اَ۬لِانسَٰنَ
    is خَلَقْنَ لِّنسَٰنَ): only the last vowel differs, short in the text's sound, long in what was heard."""
    letters = re.sub(r"[^ء-يے]", "", text)
    return (len(got) == len(exp) and got[:-1] == exp[:-1] and got[-1] == exp[-1] + ":"
            and letters.endswith(("ا", "و", "ي", "ى", "ے")))


def base(tok):
    """'ll' -> 'l' (a doubled sound is the letter with shadda)."""
    half = tok[:len(tok) // 2]
    return half if half * 2 == tok else tok


def to_arabic(tokens):
    """Sounds written as plain Arabic letters with harakat, to show what was expected and what was heard."""
    out = []
    for i, t in enumerate(tokens):
        if t in VOWELS:
            if not out or tokens[i - 1] in VOWELS:
                out.append("ا")  # a vowel with no consonant before it
            out.append(HARAKA[t[0]] + LONG.get(t, ""))
        else:
            out.append(LETTER[base(t)] + (SHADDA if base(t) != t else ""))
            if i + 1 == len(tokens) or tokens[i + 1] not in VOWELS:
                out.append(SUKUN)
    return unicodedata.normalize("NFC", "".join(out))  # canonical mark order, as in the Quran text


def align(ref, hyp):
    """Edit-distance alignment of two strings as (ref index or None, hyp index or None) pairs."""
    if not ref or not hyp:
        return [(i, None) for i in range(len(ref))] + [(None, j) for j in range(len(hyp))]
    pairs, i, j = [], 0, 0
    for n, op in re.findall(r"(\d+)([=XID])", edlib.align(hyp, ref, task="path")["cigar"]):
        for _ in range(int(n)):
            if op in "=X":
                pairs.append((i, j))
                i, j = i + 1, j + 1
            elif op == "I":  # in what was heard, not in the text
                pairs.append((None, j))
                j += 1
            else:
                pairs.append((i, None))
                i += 1
    return pairs


def kind_of(exp, got):
    """'tashkeel' if only vowels or shadda differ, else 'letter'."""
    for i, j in align(exp, got):
        e, g = exp[i] if i is not None else None, got[j] if j is not None else None
        if e == g:
            continue
        if e is not None and g is not None and (e in VOWELS and g in VOWELS or base(e) == base(g)):
            continue
        if (e if e is not None else g) in VOWELS and (e is None or g is None):
            continue
        return "letter"
    return "tashkeel"


def check(quran, heard, conf, times, w0, forms, t_end):
    """Verdicts for the words w0.. of `forms` (quran.forms), heard as tokens with confidences and times.
    Returns (words, extras): one dict per word {w, v, t0, t1 (+ kind, exp, got, conf if flagged)}
    and {after, got, t0, t1} for every extra word (after = the word before it)."""
    hyp = quran.encode(heard)
    flat = [[t for ws in f for t in ws] for f in forms]
    best = min(range(len(forms)), key=lambda i: edlib.align(hyp, quran.encode(flat[i]))["editDistance"])
    ref, ref_toks = forms[best], flat[best]
    word_of = [k for k, ws in enumerate(ref) for _ in ws]
    n = len(ref)
    got = [[] for _ in range(n)]
    gaps, pending, cur = {}, [], -1
    for ri, hi in align(quran.encode(ref_toks), hyp):
        if ri is None:
            pending.append(hi)
            continue
        k = word_of[ri]
        if pending:  # sounds heard but not in the text: inside this word, or between two words
            if k == cur:
                got[k] += pending
            else:
                gaps[cur] = pending
            pending = []
        cur = k
        if hi is not None:
            got[k].append(hi)
    if pending:
        gaps[cur] = gaps.get(cur, []) + pending
    # In forms order (not a set): when two correct forms are equally close to what was heard, the one shown as
    # correct is always the same, the plain reading first.
    ok = [list(dict.fromkeys(tuple(f[k]) for f in forms)) for k in range(n)]
    extras = []
    for k, idx in sorted(gaps.items()):  # attach to the word it completes, else an extra word, else the word before
        toks = [heard[i] for i in idx]
        before = [heard[i] for i in got[k]] if k >= 0 else None
        after = [heard[i] for i in got[k + 1]] if k + 1 < n else None
        if before is not None and tuple(before + toks) in ok[k]:
            got[k] += idx
        elif after is not None and tuple(toks + after) in ok[k + 1]:
            got[k + 1] = idx + got[k + 1]
        elif len(idx) >= EXTRA or before is None and after is None:
            extras.append({"after": w0 + k, "got": to_arabic(toks), "t0": times[idx[0]], "t1": times[idx[-1]] + 0.3})
        elif before is not None and (after is None or toks[0] != "ʔ"):  # a hamza starts the next word (no naql)
            got[k] += idx
        else:
            got[k + 1] = idx + got[k + 1]
    starts = [times[g[0]] if g else None for g in got]
    words = []
    for k in range(n):
        t0 = starts[k] if starts[k] is not None else next((s for s in starts[k:] if s is not None), t_end)
        t1 = next((s for s in starts[k + 1:] if s is not None), t_end)
        h = [heard[i] for i in got[k]]
        word = {"w": w0 + k, "v": "ok", "t0": t0, "t1": t1}
        if tuple(h) not in ok[k]:
            exp = min(ok[k], key=lambda e: edlib.align(quran.encode(h), quran.encode(e))["editDistance"] if h else len(e))
            kind = "missing" if not h else kind_of(list(exp), h)
            c = min((conf[i] for i in got[k]), default=100)
            word.update(v=kind if kind == "missing" or c >= UNSURE else "unsure", kind=kind,
                        exp=to_arabic(list(exp)), got=to_arabic(h), conf=c)
            if dropped_madd(list(exp), h, quran.text[w0 + k]):
                word["why"] = DROPPED_MADD
        words.append(word)
    return words, extras


def stops_of(words, silences, w0, w1):
    """Words followed by one of the piece's short inner silences (the reciter may have stopped there)."""
    out = set()
    for s0, _ in silences:
        before = [x["w"] for x in words if x["t0"] <= s0]
        if before and before[-1] < w1:
            out.add(before[-1])
    return tuple(sorted(out))


assert to_arabic("q a: l a".split()) == "قَالَ"
assert to_arabic("ʔ a ll a ð i: n a".split()) == unicodedata.normalize("NFC", "ءَلَّذِينَ")
assert to_arabic("r a ħ i: m".split()) == "رَحِيمْ"
assert kind_of(["q", "a:", "l", "a"], ["q", "a", "l", "a"]) == "tashkeel"
assert kind_of(["ll", "a"], ["l", "a"]) == "tashkeel" and kind_of(["q", "a"], ["k", "a"]) == "letter"
assert align("abc", "ac") == [(0, 0), (1, None), (2, 1)] and align("", "a") == [(None, 0)]
assert dropped_madd("x a l a q n a".split(), "x a l a q n a:".split(), "خَلَقْنَا")
assert not dropped_madd("q a: l a".split(), "q a: l a:".split(), "قَالَ")  # no madd letter written: a real slip
