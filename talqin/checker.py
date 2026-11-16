"""The teacher: a verdict for every word of one recited piece, from what the model heard and where it is.

Verdicts: ok, tashkeel (only vowels or shadda differ), letter, missing (nothing heard for the word), unsure
(a tashkeel/letter difference heard with low confidence, or a word that is right only if the reciter stopped at
a Mushaf stop sign where neither a pause nor the stop's own sounds were heard), plus extra words between words.
A word is ok if it sounds like ANY correct form of it (quran.forms: waqf/wasl at the edges and at the
reciter's stops, basmala joined, the riwayah's khilaf options). A flagged word also gets every correct way of saying it.
"""
import re
import unicodedata

import edlib

from .quran import VOWELS

UNSURE = 80  # % confidence under which a difference is only "unsure" (about half of the false alarms fall under it)
GAP_S = 0.25  # two sounds this far apart: the reciter stopped between them, however short the silence (a breath or
# the room's echo fills it for the pause detector). Not after a long vowel (a madd is held up to a second) nor
# before a doubled sound (a shadda and its ghunna are held too) ...
GAP_NASAL_S = 0.6  # ... and only this far apart after ن or م (held before the next letter: ikhfa, idgham)
HELD_S = 0.5  # two sounds of a word this far apart with the long vowel between them unwritten: it was held (a long
# madd, ءَآنذَرْتَهُمْ: the model writes nothing while a vowel goes on and on), not left out
SHORT = ("a", "i", "u")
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


def check(quran, heard, conf, times, w0, forms, t_end, maybe=()):
    """Verdicts for the words w0.. of `forms` (quran.forms), heard as tokens with confidences and times.
    maybe: [(s, forms with a stop after word s)] for Mushaf stop signs where no pause was heard: the two words around
    one both said as with a stop there are right (the stop is heard in the words themselves); only one of them, it
    is "unsure", with a note.
    Returns (words, extras): one dict per word {w, v, t0, t1 (+ kind, exp, got, conf, why if flagged)}
    and {after, got, t0, t1} for every extra word (after = the word before it)."""
    hyp = quran.encode(heard)
    every = list(forms) + [f for _, fs in maybe for f in fs]
    flat = [[t for ws in f for t in ws] for f in every]
    best = min(range(len(every)), key=lambda i: edlib.align(hyp, quran.encode(flat[i]))["editDistance"])
    ref, ref_toks = every[best], flat[best]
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
    if_stop = [{} for _ in range(n)]  # sounds right only with an unheard Mushaf stop -> the word that stop follows
    for s, fs in maybe:
        for f in fs:
            for k in range(n):
                if tuple(f[k]) not in ok[k]:
                    if_stop[k].setdefault(tuple(f[k]), s)

    for k in range(n):  # the basmala read on into the surah keeps its last kasra (اِ۬لرَّحِيمِ أَلَٓمِّٓ): right too
        w = w0 + k
        if quran.ayah[w] == 0 and w + 1 < len(quran.ayah) and quran.ayah[w + 1] != 0:
            joined = tuple(ok[k][0]) + ("i",)
            if joined not in ok[k]:
                ok[k].append(joined)

    def fits(k, toks):
        return tuple(toks) in ok[k] or tuple(toks) in if_stop[k]

    extras = []
    for k, idx in sorted(gaps.items()):  # attach to the word it completes, else an extra word, else the word before
        toks = [heard[i] for i in idx]
        before = [heard[i] for i in got[k]] if k >= 0 else None
        after = [heard[i] for i in got[k + 1]] if k + 1 < n else None
        if before is not None and fits(k, before + toks):
            got[k] += idx
        elif after is not None and fits(k + 1, toks + after):
            got[k + 1] = idx + got[k + 1]
        elif (len(idx) == 1 and toks[0] in SHORT and conf[idx[0]] < UNSURE and (before is None or fits(k, before))
              and (after is None or fits(k + 1, after))):
            continue  # one short vowel the model is not sure of, between two words that are right without it: the
            # voice let go at a breath or a short stop (اَ۬لْمُتَّقِينَ | اَ۬لذِينَ), not a sound of the recitation
        elif len(idx) >= EXTRA or before is None and after is None:
            extras.append({"after": w0 + k, "got": to_arabic(toks), "t0": times[idx[0]], "t1": times[idx[-1]] + 0.3})
        elif before is not None and (after is None or toks[0] != "ʔ"):  # a hamza starts the next word (no naql)
            got[k] += idx
        else:
            got[k + 1] = idx + got[k + 1]
    # One sound heard for two: a word ends and the next one starts with the same sound (a stop and a fresh start,
    # اَ۬لسُّفَهَآءْ | ءَلَآ), and with a short pause the model writes it once. It counts for both words when the two then
    # sound like one same correct reading (not each word right in a different one).
    pairs = [{(tuple(f[k]), tuple(f[k + 1])) for f in every} for k in range(n - 1)]
    for k in range(n - 1):
        a, b = tuple(heard[i] for i in got[k]), tuple(heard[i] for i in got[k + 1])
        if not a or not b or (a, b) in pairs[k]:
            continue
        if (a, a[-1:] + b) in pairs[k]:
            got[k + 1] = got[k][-1:] + got[k + 1]
        elif (a + b[:1], b) in pairs[k]:
            got[k] = got[k] + got[k + 1][:1]
    for k in range(n):
        # a word's last short vowel written twice (يَشْعُرُونَ heard n a a before a breath): said once, let go slowly
        h = [heard[i] for i in got[k]]
        if len(h) >= 2 and h[-1] == h[-2] and h[-1] in SHORT and not fits(k, h) and fits(k, h[:-1]):
            got[k] = got[k][:-1]

    def held(k, h):
        """h is a correct form of word k but for one long vowel inside it, unwritten where its neighbours were heard
        HELD_S apart or more: held, not left out."""
        for e in ok[k]:
            if len(e) != len(h) + 1:
                continue
            for p in range(1, len(h)):
                if e[p] in LONG and list(e[:p]) + list(e[p + 1:]) == h \
                        and times[got[k][p]] - times[got[k][p - 1]] >= HELD_S:
                    return True
        return False

    stop_pairs = {st: {(tuple(f[st - w0]), tuple(f[st + 1 - w0])) for f in fs} for st, fs in maybe}

    def stopped_at(st):
        """The words around the stop sign after word st were both said as with a stop there."""
        a, b = st - w0, st + 1 - w0
        return (tuple(heard[i] for i in got[a]), tuple(heard[i] for i in got[b])) in stop_pairs[st]

    starts = [times[g[0]] if g else None for g in got]
    words = []
    for k in range(n):
        t0 = starts[k] if starts[k] is not None else next((s for s in starts[k:] if s is not None), t_end)
        t1 = next((s for s in starts[k + 1:] if s is not None), t_end)
        h = [heard[i] for i in got[k]]
        word = {"w": w0 + k, "v": "ok", "t0": t0, "t1": t1}
        if got[k]:
            word["_heard"] = list(got[k])  # for stops_of: which of the heard sounds are this word's
        if tuple(h) in if_stop[k] and stopped_at(if_stop[k][tuple(h)]):
            pass  # the word before a Mushaf stop sign said as at a stop and the one after it as after one: the stop
            # is heard in the two words themselves, however short its silence
        elif tuple(h) in if_stop[k]:  # only one of the two: right if they stopped there, and no stop was heard
            word.update(v="unsure", kind="unsure", exp=to_arabic(h), got=to_arabic(h),
                        conf=min((conf[i] for i in got[k]), default=100), why=stop_note(quran, w0 + k, if_stop[k][tuple(h)]))
        elif tuple(h) not in ok[k] and held(k, h):
            pass  # a long vowel held
        elif tuple(h) not in ok[k]:
            exp = min(ok[k], key=lambda e: edlib.align(quran.encode(h), quran.encode(e))["editDistance"] if h else len(e))
            kind = "missing" if not h else kind_of(list(exp), h)
            c = min((conf[i] for i in got[k]), default=100)
            word.update(v=kind if kind == "missing" or c >= UNSURE else "unsure", kind=kind,
                        exp=to_arabic(list(exp)), got=to_arabic(h), conf=c)
            if dropped_madd(list(exp), h, quran.text[w0 + k]):
                word["why"] = DROPPED_MADD
        words.append(word)
    return words, extras


def stops_of(words, silences, w0, w1, heard=(), times=()):
    """Words the reciter may have stopped after: those followed by one of the piece's short inner silences, and those
    with a sound well apart from the one heard next (a stop too short, or too filled by a breath or an echo, for
    the pause detector to hear as silence). Before the stop is known, the sounds around it may be given to the wrong
    one of the two words (a word said as at a stop, then a hamza: وَيُقِيمُونْ | ءَلصَّلَوٰةَ), so a gap after a
    word's first sounds also counts for the word before."""
    out = set()
    for s0, _ in silences:
        before = [x["w"] for x in words if x["t0"] <= s0]
        if before and before[-1] < w1:
            out.add(before[-1])
    owner = {i: x for x in words for i in x.get("_heard", ())}
    for i in range(len(times) - 1):
        x = owner.get(i)
        if x is None or heard[i].endswith(":") or base(heard[i + 1]) != heard[i + 1]:
            continue
        if times[i + 1] - times[i] < (GAP_NASAL_S if base(heard[i]) in ("n", "m") else GAP_S):
            continue
        if x["w"] < w1:
            out.add(x["w"])
        if owner.get(i + 1) is x and i in x["_heard"][:2] and x["w"] > w0:
            out.add(x["w"] - 1)
    return tuple(sorted(out))


def verdicts(quran, heard, conf, times, w0, w1, silences, t_end):
    """A piece's verdicts as the app shows them: checked with the reciter's stops (the piece's short inner silences);
    then, if a word next to a Mushaf stop sign is flagged where no pause was heard, again with that stop allowed (a
    word said as at that stop is right). Flagged words get every correct way of saying them ("ways")."""
    words, extras = check(quran, heard, conf, times, w0, quran.forms(w0, w1), t_end)
    stops = stops_of(words, silences, w0, w1, heard, times)
    if stops:
        words, extras = check(quran, heard, conf, times, w0, quran.forms(w0, w1, stops), t_end)
    flagged = {x["w"] for x in words if x["v"] != "ok"}
    maybe = [s for s in range(w0, w1) if s in quran.stop_after and s not in stops and (s in flagged or s + 1 in flagged)
             and quran.ayah[s + 1] == quran.ayah[s]]  # at an ayah end a stop is always allowed already
    if maybe:
        words, extras = check(quran, heard, conf, times, w0, quran.forms(w0, w1, stops), t_end,
                              [(s, quran.forms(w0, w1, tuple(sorted({*stops, s})))) for s in maybe])
    for x in words:
        x.pop("_heard", None)
        ways = ways_of(quran, x["w"]) if x["v"] != "ok" else None
        if ways:
            x["ways"] = ways
    return words, extras


def verdicts_again(quran, heard, conf, times, passes, silences, t_end):
    """A piece in which the reciter went back and read on again (locate.passes): each pass is judged as a phrase of
    its own (it starts as after a stop), and each word by the last pass that said it: what was said again, or
    corrected, counts as it was said the last time. (first word, last word, words, extras)."""
    per = []
    for n, (h0, h1, a, b) in enumerate(passes):
        end = times[passes[n + 1][0]] if n + 1 < len(passes) else t_end
        inner = [(s0, s1) for s0, s1 in silences if times[h0] <= s0 and s1 <= end]
        per.append((a, b, *verdicts(quran, heard[h0:h1], conf[h0:h1], times[h0:h1], a, b, inner, end)))
    last = {w: n for n, (a, b, _, _) in enumerate(per) for w in range(a, b + 1)}
    w0, w1 = min(last), max(last)
    by_word = [{x["w"]: x for x in words} for _, _, words, _ in per]
    words = [by_word[last[w]][w] for w in range(w0, w1 + 1)]
    extras = [e for n, (a, _, _, ex) in enumerate(per) for e in ex
              if last.get(e["after"]) == n or (e["after"] == a - 1 and n == 0)]
    return w0, w1, words, extras


def plain(text):
    """A Mushaf word without its Quranic annotation signs (stop signs, small letters), for a note."""
    return re.sub("[ۖ-ۭ]", "", text)


def stop_note(quran, w, s):
    """Why word w is only "unsure": it is right if the reciter stopped at the stop sign after word s."""
    if w == s:
        return "صحيحة إن وقفتَ على هذه الكلمة، ولم نسمع وقفًا واضحًا بعدها."
    if w == s + 1:
        return f"صحيحة إن وقفتَ على «{plain(quran.text[s])}» ثم ابتدأتَ بها، ولم نسمع وقفًا واضحًا قبلها."
    return f"صحيحة إن وقفتَ على «{plain(quran.text[s])}»، ولم نسمع وقفًا واضحًا هناك."


def ways_of(quran, w):
    """Every correct way of saying word w, in Arabic letters, with when it applies: [{got, when}]; [] when there is
    only one. «وَلَا» after «السُّفَهَآءُ» read on, «ءَلَا» after a stop there."""
    found = quran.ways(w)
    if len(found) < 2:
        return []
    contexts = [c for cs in found.values() for c in cs if c != "option"]
    prev = plain(quran.text[w - 1]) if any(b for b, _ in contexts) else None
    nxt = plain(quran.text[w + 1]) if any(a for _, a in contexts) else None

    def side(cs, i, yes, no):  # what one side of the word says, when every context of this way agrees on it
        vals = {c[i] for c in cs}
        return yes if vals == {True} else no if vals == {False} else None

    out = []
    for toks, cs in found.items():
        cs = [c for c in cs if c != "option"]
        if not cs:
            when = quran.riwayah.other_way
        else:
            parts = [prev and side(cs, 0, f"بعد «{prev}» دون وقف", f"بعد الوقف على «{prev}»"),
                     nxt and side(cs, 1, f"قبل «{nxt}» دون وقف", "عند الوقف عليها")]
            when = "، ".join(p for p in parts if p) or "في كل الأحوال"
        out.append({"got": to_arabic(list(toks)), "when": when})
    return out


assert to_arabic("q a: l a".split()) == "قَالَ"
assert to_arabic("ʔ a ll a ð i: n a".split()) == unicodedata.normalize("NFC", "ءَلَّذِينَ")
assert to_arabic("r a ħ i: m".split()) == "رَحِيمْ"
assert kind_of(["q", "a:", "l", "a"], ["q", "a", "l", "a"]) == "tashkeel"
assert kind_of(["ll", "a"], ["l", "a"]) == "tashkeel" and kind_of(["q", "a"], ["k", "a"]) == "letter"
assert align("abc", "ac") == [(0, 0), (1, None), (2, 1)] and align("", "a") == [(None, 0)]
assert dropped_madd("x a l a q n a".split(), "x a l a q n a:".split(), "خَلَقْنَا")
assert not dropped_madd("q a: l a".split(), "q a: l a:".split(), "قَالَ")  # no madd letter written: a real slip
