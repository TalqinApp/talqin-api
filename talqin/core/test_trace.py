"""The Python tracker (tracker.py) against the TypeScript one, step by step on whole recordings: packages/tracker's
`npm run test:trace` kept, for every 0.1 s of audio, the sounds the real model wrote and what the TypeScript tracker
answered; here the same audio and sounds go into tracker.py, which must answer exactly the same (every message,
every number) and let the model start afresh at the same moments. (The Dart copy has the same check:
packages/tracker_dart/test/replay_trace.dart.)

Run from the repo root:  python -m talqin.core.test_trace <bundle dir> <trace.jsonl>
  (bundle: sounds.json, words.json, <name>.f32 for each recording, as for test:trace)
"""
import json
import sys
import time

import numpy as np

from .sounds import Sounds, SoundsLocator
from .tracker import Token, TrackOptions, Tracker


def same(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    return a == b


def main(bundle, trace):
    data = json.load(open(f"{bundle}/sounds.json", encoding="utf-8"))
    words = json.load(open(f"{bundle}/words.json", encoding="utf-8"))
    sounds = Sounds(data)
    tracker = Tracker(sounds, SoundsLocator(sounds), words["sura"], words["ayah"])
    base = min(ord(c) for c in data["chars"].values())  # the TypeScript copy numbers sounds from the lowest character
    audio, run = None, ""
    steps = messages = bad = 0
    t = time.time()

    def differ(what, want, got):
        nonlocal bad
        bad += 1
        if bad <= 10:
            print(f"DIFFERENT {run}, {what}:\n   TypeScript {json.dumps(want, ensure_ascii=False)}\n"
                  f"   Python     {json.dumps(got, ensure_ascii=False)}")

    for line in open(trace, encoding="utf-8"):
        if not line.strip():
            continue
        step = json.loads(line)
        if "rec" in step:
            run = f"{step['rec']} {step['how']}"
            audio = np.fromfile(f"{bundle}/{step['rec']}.f32", dtype=np.float32)
            o = step["opts"]
            within = step.get("within")  # a lesson's first and last word
            near = step.get("near")  # the pages in view (the place unknown)
            tracker.start(step["word"], TrackOptions(o["find"], o["jumps"], o["pieces"], o["places"]),
                          tuple(within) if within else None, tuple(near) if near else None)
            continue
        steps += 1
        k = step["k"]
        if k == "seek":  # the reciter sent back (a lesson's pass again), as the app does
            tracker.seek(step["word"])
            continue
        tokens = [Token(chr(base + c), t) for c, t in step.get("tokens", [])]
        if k == "stop":
            out = tracker.stop()
        elif k == "flush":
            out = tracker.update([], tokens, step["heardS"])
        else:
            out = tracker.update(audio[k:k + 1600], tokens, step["heardS"])
            can = tracker.can_restart()
            if can != step["can"]:
                differ(f"at {k / 16000} s, may the model restart", step["can"], can)
        messages += len(out)
        if not same(step["out"], out):
            differ(f"at step {k}", step["out"], out)
    print(f"{steps} steps, {messages} messages in {time.time() - t:.1f} s: "
          f"{f'{bad} DIFFERENT' if bad else 'all the same as the TypeScript tracker'}")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main(*sys.argv[1:3])
