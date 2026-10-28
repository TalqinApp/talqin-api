"""Check the engine on a recording, without a browser: prints each piece (where it was found in the Quran and
the words it flagged) and counts the verdicts. It first checks, with no audio, that look-alike ayahs are
followed in the right order.

Run from the repo root:
  python -m server.test_engine                              the look-alike ayahs check only
  python -m server.test_engine recitation.flac              the engine finds the place, as when reciting freely
  python -m server.test_engine recitation.flac --from 2:1   recite from memory, from surah 2, ayah 1
The recording can be wav, flac, ogg or mp3, at any sample rate.
"""
import argparse
import time
from collections import Counter

import soundfile as sf
import torch
import torchaudio

from .asr import SR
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
