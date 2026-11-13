"""Cases for test/edlib_parity.ts: edlib's own answers (the Python edlib the server uses) for the three alignments
the device's search copies, on random sounds (few kinds of sound, so that many places tie) and on real stretches of
the Quran with mistakes put in.

Run from the repo root:  python packages/tracker/test/edlib_cases.py /tmp/edlib_cases.json [count [seed]]
"""
import json
import random
import re
import sys
from pathlib import Path

import edlib

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from talqin.riwayat import served  # noqa: E402

INDEX = served()[0].index_path  # built at the server's first start (python -m talqin.quran)

BASE = 0x20  # sounds as the server's ASCII characters


def chars(codes):
    return "".join(chr(BASE + c) for c in codes)


def mistakes(codes, rng, n):
    out = list(codes)
    for _ in range(n):
        if not out:
            break
        k = rng.randrange(len(out))
        kind = rng.random()
        if kind < 0.4:
            out[k] = rng.randrange(61)
        elif kind < 0.7:
            del out[k]
        else:
            out.insert(k, rng.randrange(61))
    return out


def main():
    out, count = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 6000
    rng = random.Random(int(sys.argv[3]) if len(sys.argv) > 3 else 7)
    vocab = sorted({t for w in json.load(open(INDEX, encoding="utf-8"))["words"] for t in w[4].split()})
    code = {t: i for i, t in enumerate(vocab)}
    stream = [code[t] for w in json.load(open(INDEX, encoding="utf-8"))["words"] for t in w[4].split()]
    hw, nw, shw = [], [], []
    for k in range(count):
        if k % 2:  # random, few kinds of sound
            kinds = rng.choice([2, 3, 4, 8, 30])
            q = [rng.randrange(kinds) for _ in range(rng.randrange(1, 140))]
            t = [rng.randrange(kinds) for _ in range(rng.randrange(0, 400))]
            if t and rng.random() < 0.5:  # the query (with mistakes) somewhere in the text
                at = rng.randrange(len(t))
                t[at:at] = mistakes(q, rng, rng.randrange(4))
        else:  # real: a stretch of the Quran with mistakes, searched in a window around it (or elsewhere)
            a = rng.randrange(len(stream) - 400)
            q = mistakes(stream[a:a + rng.randrange(4, 200)], rng, rng.randrange(12))
            lo = max(0, a - rng.randrange(0, 1300)) if rng.random() < 0.8 else rng.randrange(len(stream) - 2000)
            t = stream[lo:lo + rng.randrange(50, 2000)]
        m = edlib.align(chars(q), chars(t), mode="HW", task="locations")
        hw.append({"q": q, "t": t, "d": m["editDistance"], "locs": m["locations"]})
        if t:  # fit: a query against a word range of about its length
            b = rng.randrange(len(t))
            u = t[b:b + max(1, len(q) + rng.randrange(-6, 7))]
            p = edlib.align(chars(q), chars(u), task="path")
            same = sum(int(n) for n, op in re.findall(r"(\d+)([=XID])", p["cigar"] or "") if op == "=")
            nw.append({"q": q, "t": u, "d": p["editDistance"], "same": same})
        if q and t:  # prefix: a query read on from the start of a text (as Locator.read_on, a little before it too)
            b = max(0, rng.randrange(len(t)) - rng.randrange(0, 12))
            u = t[b:b + 2 * len(q) + 12]
            p = edlib.align(chars(q), chars(u), mode="SHW", task="locations")
            shw.append({"q": q, "t": u, "d": p["editDistance"], "used": max(e for _, e in p["locations"]) + 1})
    json.dump({"hw": hw, "nw": nw, "shw": shw}, open(out, "w"))
    print(f"{len(hw)} HW cases, {len(nw)} NW cases, {len(shw)} SHW cases -> {out}")


if __name__ == "__main__":
    main()
