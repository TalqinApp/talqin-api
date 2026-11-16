"""Check the engine on a recording, without a browser: prints each piece (where it was found in the Quran and
the words it flagged) and counts the verdicts. It first checks, with no audio, that look-alike ayahs are
followed in the right order, and that a stop the pause detector missed at a Mushaf stop sign is not a mistake.

Run from the repo root (MODEL_DIR=<folder> for another model than the default riwayah's):
  python -m talqin.check                              the checks with no audio only
  python -m talqin.check recitation.flac              the engine finds the place, as when reciting freely
  python -m talqin.check recitation.flac --from 2:1   recite from memory, from surah 2, ayah 1
The recording can be wav, flac, ogg or mp3, at any sample rate.
"""
import argparse
import re
import time
from collections import Counter

import soundfile as sf
import torch
import torchaudio

from .asr import SR
from .checker import plain, verdicts, verdicts_again
from .locate import JUMP
from .session import Engine, Session


def run(engine, wav, word=None):
    """Feed audio like the page does for a file; return the piece messages."""
    out = []
    s = Session(engine, out.append)
    s.handle("control", {"type": "start", "source": "file", "word": word})
    for k in range(0, len(wav), SR):
        s.handle("audio", wav[k:k + SR])
    s.handle("control", {"type": "stop"})
    return [m for m in out if m["type"] == "piece"]


def show(engine, pieces):
    Q = engine.quran
    for m in pieces:
        where = f"{Q.sura[m['w0']]}:{Q.ayah[m['w0']]}:{Q.text[m['w0']]} .. {Q.ayah[m['w1']]}:{Q.text[m['w1']]}" \
            if "w0" in m else f"? {[(c['sura'], c['ayah'], c['score']) for c in m.get('candidates', [])[:3]]}"
        flags = [(Q.text[x["w"]], x["v"], x["exp"], x["got"], x["conf"]) for x in m.get("words", []) if x["v"] != "ok"]
        print(f"{m['t0']:7.2f}-{m['t1']:7.2f} {m.get('special', '')} {'FOUND ' if m.get('found') else ''}{where}"
              f" score {m.get('score')} flags {flags} extras {[e['got'] for e in m.get('extras', [])]}")


def following(engine):
    """Repeats among look-alike ayahs (no audio: the index's own sounds stand for what was heard)."""
    Q, L = engine.quran, engine.loc

    def heard(sura, ayah, words=None):
        ws = [w for w in range(len(Q.ref)) if Q.sura[w] == sura and Q.ayah[w] == ayah][:words]
        return Q.encode([t for w in ws for t in Q.toks[w]]), ws

    def end_of(sura, ayah):
        _, ws = heard(sura, ayah)
        return Q.word_start[ws[-1]] + len(Q.toks[ws[-1]])

    # al-Falaq: after 113:3, "وَمِن شَرِّ" alone could be 113:3 again, 113:4 or 113:5: all three are marked.
    q, _ = heard(113, 3, 2)
    p = L.follow(q, end_of(113, 3))
    assert set(p.maybe) == {Q.first_word[113, a] + 1 for a in (3, 4, 5)}, p
    q, ws = heard(113, 3, 3)  # "...غَاسِقٍ": a repeat of 113:3
    p = L.follow(q, end_of(113, 3))
    assert (p.w0, p.w1, p.maybe) == (ws[0], ws[-1], ()), p
    q, ws = heard(113, 4)  # reading on
    p = L.follow(q, end_of(113, 3))
    assert (p.w0, p.w1, p.maybe) == (ws[0], ws[-1], ()), p
    # ar-Rahman: the refrain said again right after itself is a repeat, not the next copy of it.
    refrain = Q.text[Q.first_word[55, 11]]  # فَبِأَيِّ (55:11 is its first time)
    refrains = [a for a in range(1, 80) if (55, a) in Q.first_word and Q.text[Q.first_word[55, a]] == refrain]
    first, second = refrains[:2]
    q, ws = heard(55, first)
    p = L.follow(q, end_of(55, first))
    assert (p.w0, p.w1) == (ws[0], ws[-1]), (p, first, second)
    p = L.follow(q, end_of(55, first - 1))  # reading on into the first refrain
    assert (p.w0, p.w1) == (ws[0], ws[-1]), p
    print(f"following look-alike ayahs: ok (ar-Rahman refrains at {refrains[:4]}...)")


def missed_stop(engine):
    """«اَ۬لسُّفَهَآءُۖ اَ۬لَآ» (Al-Baqara 12, a Mushaf stop sign; no audio: the expected sounds stand for what was heard).
    Read on, Warsh says «وَلَا»; after a stop there, «ءَلَا». Said with a stop the pause detector missed, the two hamzas
    heard as one: both words are right (the stop is heard in the words themselves). Read on with the hamza kept
    («اَ۬لسُّفَهَآءُ ءَلَا»), the second word is flagged."""
    Q = engine.quran
    ws = [w for w in range(len(Q.ref)) if Q.sura[w] == 2 and Q.ayah[w] == 12]
    w0, w1 = ws[0], ws[-1]
    s = next(w for w in ws if w in Q.stop_after and re.sub("[ً-ٰٟ]", "", plain(Q.text[w])) == "السفهاء")
    stop = next(f for f in Q.forms(w0, w1, (s,)) if f[s - w0][-1:] == ["ʔ"] and f[s + 1 - w0][:1] == ["ʔ"])
    on = Q.forms(w0, w1)[0]
    read_on = [t for x in on for t in x]
    stopped = [t for x in stop for t in x]
    k = sum(len(x) for x in stop[:s + 1 - w0])  # where the second hamza is: heard once
    merged = stopped[:k] + stopped[k + 1:]
    mixed = [t for x in on[:s + 1 - w0] + stop[s + 1 - w0:] for t in x]  # no stop, yet the word after as after one
    for heard, right in (read_on, True), (stopped, True), (merged, True), (mixed, False):
        words, _ = verdicts(Q, heard, [95] * len(heard), [0.1 * i for i in range(len(heard))], w0, w1, [], 9.0)
        flagged = {x["w"]: x for x in words if x["v"] != "ok"}
        assert bool(flagged) != right, (heard, flagged)
        if not right:
            assert {"وَلَا", "ءَلَا"} <= {y["got"] for y in flagged[s + 1]["ways"]}, flagged[s + 1]
    print("a stop missed at a Mushaf stop sign: ok («اَ۬لَآ» after «اَ۬لسُّفَهَآءُ» said as after a stop is right; read on "
          "with the hamza kept, flagged, both ways listed)")


def let_go(engine):
    """How a voice lets a word go at a breath, and a madd held long (no audio): a last short vowel written twice,
    a short vowel the model is not sure of between two right words, the basmala read on with its kasra, and a long
    vowel unwritten where its neighbours are far apart are all right; the same sounds heard surely, or with the
    neighbours close, are flagged as before."""
    Q = engine.quran

    def run(w0, w1, heard, conf=None, times=None):
        times = times or [round(0.1 * i, 3) for i in range(len(heard))]
        words, extras = verdicts(Q, heard, conf or [95] * len(heard), times, w0, w1, [], round(times[-1] + 0.3, 3))
        return [x["w"] for x in words if x["v"] != "ok"], extras

    w0 = Q.first_word[2, 10]
    w1 = w0 + 5
    form = [list(x) for x in Q.forms(w0, w1)[0]]
    k = next(i for i, x in enumerate(form[:-1]) if x[-1] in ("a", "i", "u"))  # a word ending in a short vowel
    at = sum(len(x) for x in form[:k + 1])
    flat = [t for x in form for t in x]
    twice = flat[:at] + [flat[at - 1]] + flat[at:]
    assert run(w0, w1, twice) == ([], []), run(w0, w1, twice)
    other = next(v for v in ("a", "i", "u") if v != flat[at - 1])
    stray = flat[:at] + [other] + flat[at:]
    unsure = [95] * at + [50] + [95] * (len(flat) - at)
    assert run(w0, w1, stray, unsure) == ([], []), run(w0, w1, stray, unsure)
    assert run(w0, w1, stray)[0], "a stray vowel heard surely is still flagged"
    b = Q.first_word[2, 0]  # the basmala, then الم ذلك
    heard = [t for x in Q.forms(b, b + 5)[0] for t in x]
    n = sum(len(Q.toks[w]) for w in range(b, b + 4))
    joined = heard[:n] + ["i"] + heard[n:]
    assert run(b, b + 5, joined) == ([], []), run(b, b + 5, joined)
    a = Q.first_word[2, 5]
    w = next(x for x in range(a, a + 12) if "ʔ a: n ð" in " ".join(Q.forms(a, a + 11)[0][x - a]))  # ءَآنذَرْتَهُمْ
    form = [list(x) for x in Q.forms(a, a + 11)[0]]
    p = sum(len(x) for x in form[:w - a]) + 1  # its long vowel
    flat = [t for x in form for t in x]
    gone = flat[:p] + flat[p + 1:]
    far = [round(0.1 * i + (0.8 if i >= p else 0), 3) for i in range(len(gone))]
    assert run(a, a + 11, gone, times=far) == ([], []), run(a, a + 11, gone, times=far)
    assert run(a, a + 11, gone)[0] == [w], "a long vowel left out with no time for it is still flagged"
    print("a word let go at a breath, the basmala read on, a madd held long: ok (right; heard surely or with no "
          "time for it, flagged)")


def judged(Q, L, heard, times, pos):
    """A phrase's verdicts as session.judge gives them when mistakes are checked: (first word, last word, words,
    extras, its passes or None). The phrase heard with full confidence and no inner silence."""
    q = Q.encode(heard)
    place = L.follow(q, pos)
    again = L.passes(q, place.w0, place.w1) if (1 - place.score) * len(q) > JUMP else None
    end = round(times[-1] + 0.3, 3)
    if again:
        return (*verdicts_again(Q, heard, [97] * len(heard), times, again[0], [], end), again[0])
    return (place.w0, place.w1, *verdicts(Q, heard, [97] * len(heard), times, place.w0, place.w1, [], end), None)


def repeats(engine):
    """Words said again inside a phrase (no audio: the correct sounds stand for what was heard): the reciter says
    words, goes back a few (as after a stop, or breaking off), and reads on. Every word is right, none is extra;
    a slip corrected on the way back is right too, a slip in what is said last is still flagged."""
    Q, L = engine.quran, engine.loc

    def said(w0, upto, back, w1, stopped, wrong=None):
        whole = Q.forms(w0, w1)[0]
        first = Q.forms(w0, upto)[0] if stopped else whole[:upto - w0 + 1]  # stopped there, or broke off reading on
        second = [list(x) for x in Q.forms(back, w1)[0]]
        first = [list(x) for x in first]
        if wrong:  # (which pass, word): its first consonant said as another one
            part, w = wrong
            toks = (first[w - w0] if part == 0 else second[w - back])
            k = next(i for i, t in enumerate(toks) if t not in ("a", "i", "u", "a:", "i:", "u:"))
            toks[k] = "k" if toks[k] != "k" else "q"
        heard = [t for x in first + second for t in x]
        return heard, [round(0.09 * i, 3) for i in range(len(heard))]

    cases = [((67, 1), 5, 3, 8), ((67, 2), 3, 2, 7), ((36, 19), 5, 2, 9), ((18, 1), 4, 4, 7), ((2, 2), 4, 2, 7),
             ((1, 2), 1, 0, 3), ((55, 1), 3, 1, 7), ((112, 1), 2, 1, 3)]
    for (s, a), upto, back, last in cases:
        w0 = Q.first_word[s, a]
        for stopped in (True, False):
            heard, times = said(w0, w0 + upto, w0 + back, w0 + last, stopped)
            a0, a1, words, extras, again = judged(Q, L, heard, times, Q.word_start[w0])
            flagged = [(Q.text[x["w"]], x["v"], x.get("got")) for x in words if x["v"] != "ok"]
            assert again and (a0, a1) == (w0, w0 + last) and not flagged and not extras, \
                ((s, a), stopped, again, a0 - w0, a1 - w0, flagged, extras)
    w0 = Q.first_word[67, 1]
    # a slip in the first pass, said right on the way back: right
    heard, times = said(w0, w0 + 5, w0 + 3, w0 + 8, True, wrong=(0, w0 + 4))
    _, _, words, extras, again = judged(Q, L, heard, times, Q.word_start[w0])
    assert again and not extras and all(x["v"] == "ok" for x in words), [x for x in words if x["v"] != "ok"]
    # a slip in the pass said last: flagged, and only that word
    heard, times = said(w0, w0 + 5, w0 + 3, w0 + 8, True, wrong=(1, w0 + 4))
    _, _, words, extras, again = judged(Q, L, heard, times, Q.word_start[w0])
    assert again and [x["w"] for x in words if x["v"] != "ok"] == [w0 + 4], [x for x in words if x["v"] != "ok"]
    # read straight through: no pass, as before
    for (s, a), _, _, last in cases:
        w0 = Q.first_word[s, a]
        heard = [t for x in Q.forms(w0, w0 + last)[0] for t in x]
        assert L.passes(Q.encode(heard), w0, w0 + last) is None, (s, a)
    print(f"words said again inside a phrase: ok ({2 * len(cases)} repeats all right, a corrected slip right, "
          "a slip said last flagged)")


def short_stops(engine):
    """A stop too short for the pause detector (no audio; no inner silence given): the word said as at a stop and
    the next one as after it, their sounds a little apart. Right when they are apart (the stop is heard in the
    sounds), a mistake as before when they follow each other with no gap."""
    Q = engine.quran
    done = 0
    for (s, a), n in ((2, 2), 7), ((67, 1), 8), ((36, 19), 9), ((18, 1), 7), ((3, 2), 6):
        w0 = Q.first_word[s, a]
        w1 = w0 + n
        for stop in range(w0, w1):
            if Q.ayah[stop + 1] != Q.ayah[stop]:
                continue
            usual = Q.forms(w0, w1)
            form = next((f for f in Q.forms(w0, w1, (stop,)) if f not in usual
                         and all(f[stop - w0] != u[stop - w0] for u in usual)), None)
            if form is None:
                continue  # stopping there changes nothing
            nxt = form[stop - w0 + 1][0]
            if form[stop - w0][-1].endswith(":") or len(nxt) > 1 and nxt[:len(nxt) // 2] * 2 == nxt:
                continue  # a madd or a shadda there: held anyway, a gap in the sounds says nothing
            heard = [t for x in form for t in x]
            k = sum(len(x) for x in form[:stop - w0 + 1])  # the first sound after the stop
            for gap, right in ((0.8, True), (0.0, False)):
                times, t = [], 0.0
                for i in range(len(heard)):
                    t += 0.09 + (gap if i == k else 0)
                    times.append(round(t, 3))
                words, _ = verdicts(Q, heard, [97] * len(heard), times, w0, w1, [], round(t + 0.3, 3))
                flagged = [x for x in words if x["v"] not in ("ok",) and x["w"] in (stop, stop + 1)]
                assert bool(flagged) != right, ((s, a), Q.text[stop], gap, flagged)
            done += 1
    assert done >= 5, done
    print(f"a stop too short for the pause detector: ok ({done} stops right when the sounds are apart, flagged or "
          "unsure when they are not)")


def main():
    args = argparse.ArgumentParser(description="Check the engine on recordings, without a browser.")
    args.add_argument("files", nargs="*", help="recordings to check")
    args.add_argument("--from", dest="start", help="surah:ayah where the recitation starts (recite from memory)")
    args = args.parse_args()
    t = time.time()
    engine = Engine()
    print(f"engine ready in {time.time() - t:.0f}s on {engine.ear.device}")
    Q = engine.quran
    following(engine)
    missed_stop(engine)
    let_go(engine)
    repeats(engine)
    short_stops(engine)
    word = Q.first_word[tuple(map(int, args.start.split(":")))] if args.start else None
    for path in args.files:
        wav, sr = sf.read(path, dtype="float32", always_2d=True)
        wav = wav.mean(1)  # stereo to mono
        if sr != SR:
            wav = torchaudio.functional.resample(torch.from_numpy(wav), sr, SR).numpy()
        t = time.time()
        pieces = run(engine, wav, word)
        print(f"\n{path} ({len(wav) / SR:.0f}s of audio) in {time.time() - t:.1f}s")
        show(engine, pieces)
        print(Counter(x["v"] for m in pieces for x in m.get("words", [])))


if __name__ == "__main__":
    main()
