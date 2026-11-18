"""Judge many recordings as the app's mistake detection does (each recited from memory from where it starts), one JSON
per recording: the pieces as the app gets them, plus what the model heard in each (its sounds, their confidences and
times) and the pause detector's inner silences, so the checker's rules can be tried again on them without the GPU.
Recordings already judged are skipped (it can be stopped and run again).

  python -m talqin.judge_files <list.json> <audio folder> <out folder> [--part k/n]

list.json: [{"file": "<path under the audio folder>", "rows": [{"kind", "sura", "ayah", ...}], ...}] (the dashboard's
old_for_judging): the recitation starts at the first ayah of its rows. --part k/n: only every n-th recording from the
k-th (several at once on one GPU).
out/<file's name>.json: {"file", "seconds", "start": [sura, ayah] or null, "took", "pieces": [the app's piece message
+ "sounds": {"tokens", "conf", "times"} + "silences": [[s0, s1]]]}; out/progress.log: one line a recording.
"""
import argparse
import json
import time
from pathlib import Path

import soundfile as sf
import torch
import torchaudio

from . import session
from .asr import SR
from .session import Engine, Session


class Kept(Session):
    """A session that keeps the piece being judged, to add its silences to the message."""

    def final(self, p):
        self.piece = p
        super().final(p)


def judge(engine, wav, word, heard):
    """The piece messages of one recitation, fed like the app's file page (a second at a time)."""
    out = []

    def send(m):
        if m.get("type") == "piece":
            p = s.piece
            tokens, conf, times = heard.get("last") or ([], [], [])
            m["sounds"] = {"tokens": list(tokens), "conf": [round(float(c), 1) for c in conf],
                           "times": [round(p.t0 + float(t), 3) for t in times]}
            m["silences"] = [[round(a, 3), round(b, 3)] for a, b in p.silences]
            heard.clear()
        out.append(m)

    s = Kept(engine, send)
    s.handle("control", {"type": "start", "source": "file", "word": word})
    for k in range(0, len(wav), SR):
        s.handle("audio", wav[k:k + SR])
    s.handle("control", {"type": "stop"})
    return [m for m in out if m["type"] == "piece"]


def main():
    a = argparse.ArgumentParser(description="Judge many recordings as the app's mistake detection does.")
    a.add_argument("list")
    a.add_argument("audio")
    a.add_argument("out")
    a.add_argument("--part", default="0/1")
    args = a.parse_args()
    k, n = map(int, args.part.split("/"))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    progress = open(out / "progress.log", "a", buffering=1)

    def note(text):
        progress.write(f"{time.strftime('%F %T')} [{k}/{n}] {text}\n")

    session.log = lambda *lines: None  # the session's own log (every piece's sounds): not needed here
    t = time.time()
    engine = Engine()
    Q = engine.quran
    heard = {}
    hear = engine.ear.hear

    def kept_hear(audio):  # in a file's session the model hears each piece once, as it ends (no live marker)
        got = hear(audio)
        heard["last"] = got
        return got

    engine.ear.hear = kept_hear
    note(f"engine ready in {time.time() - t:.0f} s on {engine.ear.device}")
    todo = json.load(open(args.list, encoding="utf-8"))[k::n]
    audio_s = took_s = 0.0
    for i, rec in enumerate(todo):
        dest = out / f"{Path(rec['file']).stem}.json"
        if dest.exists():
            continue
        first = next((r for r in rec.get("rows", []) if r.get("kind") == "ayah" and r.get("ayah")), None)
        start = (first["sura"], first["ayah"]) if first else None
        word = Q.first_word.get(start) if start else None
        try:
            wav, sr = sf.read(Path(args.audio) / rec["file"], dtype="float32", always_2d=True)
            wav = wav.mean(1)
            if sr != SR:
                wav = torchaudio.functional.resample(torch.from_numpy(wav), sr, SR).numpy()
            t = time.time()
            pieces = judge(engine, wav, word, heard)
            took = time.time() - t
        except Exception as ex:  # noqa: BLE001 - one bad file does not stop the rest
            note(f"{rec['file']}: FAILED {ex!r}")
            continue
        tmp = dest.with_suffix(".part")
        json.dump({"file": rec["file"], "seconds": round(len(wav) / SR, 2), "start": start, "start_word": word,
                   "took": round(took, 1), "pieces": pieces}, open(tmp, "w", encoding="utf-8"), ensure_ascii=False)
        tmp.rename(dest)
        audio_s += len(wav) / SR
        took_s += took
        flagged = sum(x["v"] != "ok" for m in pieces for x in m.get("words", []))
        words = sum(len(m.get("words", [])) for m in pieces)
        note(f"{i + 1}/{len(todo)} {rec['file']}: {len(wav) / SR:.0f} s in {took:.0f} s, {len(pieces)} pieces, "
             f"{words} words, {flagged} flagged{'' if word is not None else ' (start unknown: found by search)'}"
             f" | so far {audio_s / 3600:.2f} h of audio at {audio_s / max(took_s, 1e-9):.1f}x")
    note("done")


if __name__ == "__main__":
    main()
