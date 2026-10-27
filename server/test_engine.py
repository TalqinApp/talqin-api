"""End-to-end check of the engine on real audio, without a browser: recitations by test reciters the model
never trained on, then reciter mistakes found by human reviewers.

The recordings are not part of this repo. TEST_DATA is the folder that holds reciters_flac/ and
kaggle/match/mistakes.csv (default: ../quran_warsh_asr/data).

Run from the repo root:  python -m server.test_engine
"""
import csv
import os
import time
from collections import Counter
from pathlib import Path

import soundfile as sf

from .asr import SR
from .quran import ROOT
from .session import Engine, Session

DATA = Path(os.environ.get("TEST_DATA", ROOT.parent / "quran_warsh_asr" / "data"))
FLAC = DATA / "reciters_flac"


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


def main():
    t = time.time()
    engine = Engine()
    print(f"engine ready in {time.time() - t:.0f}s on {engine.ear.device}")
    Q = engine.quran
    following(engine)

    # 1. Al-Fatiha, place unknown: isti'adha, basmala, then the 7 ayahs found and followed in order.
    wav, sr = sf.read(FLAC / "yassin_eljzairy" / "001.flac", dtype="float32")
    assert sr == SR
    t = time.time()
    pieces = run(engine, wav)
    print(f"\nAl-Fatiha ({len(wav) / SR:.0f}s of audio) in {time.time() - t:.1f}s")
    show(engine, pieces)
    placed = [m for m in pieces if "w0" in m]
    assert [m.get("special") for m in pieces[:2]] == ["istiadha", "basmala"], [m.get("special") for m in pieces[:2]]
    assert [Q.ayah[m["w1"]] for m in placed][-1] == 7 and all(Q.sura[m["w0"]] == 1 for m in placed)
    verdicts = Counter(x["v"] for m in placed for x in m["words"])
    print(verdicts)
    assert verdicts["ok"] >= 0.9 * sum(verdicts.values())

    # 2. The start of Al-Baqara (3 minutes), memorize mode from 2:1.
    wav, _ = sf.read(FLAC / "laayoun_elkouchi" / "002.flac", dtype="float32", frames=180 * SR)
    t = time.time()
    pieces = run(engine, wav, word=Q.first_word[2, 1])
    print(f"\nAl-Baqara start (180s of audio) in {time.time() - t:.1f}s")
    show(engine, pieces)
    verdicts = Counter(x["v"] for m in pieces for x in m.get("words", []))
    print(verdicts)
    assert verdicts["ok"] >= 0.9 * sum(verdicts.values())

    # 3. Reciter mistakes tagged by reviewers: is the word flagged?
    index = {ref.split("-")[0]: i for i, ref in enumerate(Q.ref)}
    rows = [r for r in csv.DictReader(open(DATA / "kaggle" / "match" / "mistakes.csv", encoding="utf-8"))
            if r["words"].split("..")[0] in index]  # the matcher names basmala / isti'adha words differently
    caught = 0
    for r in rows:
        f = FLAC / r["reciter"] / f"{int(r['sura']):03d}.flac"
        start, end = float(r["start"]), float(r["end"])
        wav, _ = sf.read(f, dtype="float32", start=int(max(0, start - 0.3) * SR), stop=int((end + 0.3) * SR))
        w = index[r["words"].split("..")[0]]
        flags = [(Q.text[x["w"]], x["v"], x["exp"], x["got"]) for m in run(engine, wav, word=w)
                 for x in m.get("words", []) if x["v"] != "ok"]
        caught += bool(flags)
        print(f"{r['reciter']} {r['sura']} {r['words']} [{r['tags']}]: {flags}")
    print(f"\nreviewer-tagged mistakes with at least one flagged word: {caught}/{len(rows)}")


if __name__ == "__main__":
    main()
