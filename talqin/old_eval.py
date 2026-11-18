"""How the judge does on the old site's recordings, against what the old site's reviewers said of each ayah (before any
relabelling): judge_files.py's output, read with the dashboard's old_for_judging list. No GPU: the checker runs again
on the sounds judge_files.py kept.

  python -m talqin.old_eval <list.json> <judged folder> [out.json]

- placed: each ayah the old site kept (not rejected), found where it was said (a piece over its time holds its words),
  placed elsewhere, or not placed at all;
- words: the judge's verdict of each word, by the old review of its ayah (approved: said right, as far as the
  reviewers heard; flagged with mistake, diacritic or reading: a mistake somewhere in it);
- ayahs: how many approved ayahs get a flag (false alarms, mostly) against how many mistaken ones do (caught);
- waqf: each flagged word checked again with a stop allowed right after it or right before it; a flag that goes away
  is a stop form the pause rules did not see (the reader stopped there, or said the stop form going on), with the
  gap between its sounds and why the rules missed it.
"""
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from .checker import verdicts
from .quran import Quran, VOWELS
from .riwayat import served

MISTAKE_TAGS = {"mistake", "diacritic", "reading"}
FLAGS = ("tashkeel", "letter", "missing", "unsure")


def kind_of_row(r):
    """mistake (tagged with a mistake, whatever its status: some approved ayahs carry one), approved (and no mistake
    tag: said right, as far as the reviewers heard), flagged (for something else: noise, a repeat...), pending,
    rejected."""
    if r["status"] != "rejected" and MISTAKE_TAGS & set(r.get("tags") or []):
        return "mistake"
    return r["status"]


def rows_with_times(rec, seconds):
    out = []
    for r in rec["rows"]:
        a = 0.0 if r.get("start_ms") is None else r["start_ms"] / 1000
        b = seconds if r.get("end_ms") is None else r["end_ms"] / 1000
        out.append({**r, "a": a, "b": b, "k": kind_of_row(r)})
    return out


def waqf_again(Q, m, x):
    """Is flagged word x of piece m right when a stop is allowed right after it or right before it? (None: the piece
    cannot be judged again as it was: a repeat inside it, the isti'adha, or different verdicts.)"""
    s = m.get("sounds") or {}
    if m.get("again") or m.get("special") or not s.get("tokens") or "w0" not in m:
        return None
    heard, conf, times = s["tokens"], s["conf"], s["times"]
    w0, w1, w = m["w0"], m["w1"], x["w"]
    sil = [tuple(t) for t in m.get("silences") or []]
    words, _ = verdicts(Q, heard, conf, times, w0, w1, sil, m["t1"])
    if [(y["w"], y["v"]) for y in words] != [(y["w"], y["v"]) for y in m["words"]]:
        return None
    plain = Q.forms
    extra = [st for st in ({w}, {w - 1}, {w - 1, w}) if all(w0 <= s_ < w1 for s_ in st)]

    def forms(a, b, stops=()):
        out = list(plain(a, b, stops))
        for st in extra:
            out += [f for f in plain(a, b, tuple(sorted(set(stops) | st))) if f not in out]
        return out

    Q.forms = forms
    try:
        again, _ = verdicts(Q, heard, conf, times, w0, w1, sil, m["t1"])
    finally:
        del Q.forms
    return next(y["v"] for y in again if y["w"] == w) == "ok"


def gap_after(Q, m, w):
    """Seconds between word w's last sound and the next word's first (None if not known), and the sound before it."""
    words = {y["w"]: y for y in m.get("words") or []}
    s = m.get("sounds") or {}
    times, toks = s.get("times") or [], s.get("tokens") or []
    if w not in words or w + 1 not in words:
        return None, None
    end, nxt = words[w]["t1"], words[w + 1]["t0"]
    before = [i for i, t in enumerate(times) if t < nxt]
    if not before:
        return None, None
    i = before[-1]
    after = [t for t in times if t >= nxt]
    return (round(after[0] - times[i], 3) if after else None), toks[i]


def main(list_path, judged, out_path=None):
    r = served()[0]
    Q = Quran(json.load(open(r.model_dir() / "vocab_beta.json", encoding="utf-8")), r)
    todo = json.load(open(list_path, encoding="utf-8"))
    placed = Counter()
    words = defaultdict(Counter)  # (row kind, group) -> verdicts
    ayahs = defaultdict(Counter)  # (row kind, group) -> {"all", "flagged", "flagged_sure"}
    waqf = Counter()
    gaps = Counter()
    seconds = took = 0.0
    files = 0
    for rec in todo:
        path = Path(judged) / f"{Path(rec['file']).stem}.json"
        if not path.exists():
            continue
        d = json.load(open(path, encoding="utf-8"))
        files += 1
        seconds += d["seconds"]
        took += d["took"]
        groups = ["all", f"sex:{rec.get('sex') or '?'}", f"tajweed:{rec.get('tajweed') or '?'}",
                  "heldout" if rec.get("heldout") else "train", f"reader:{rec['reader'][:9]}"]
        rows = rows_with_times(rec, d["seconds"])
        pieces = d["pieces"]
        # placed: each kept ayah row against the pieces said over its time
        for row in rows:
            if row["kind"] != "ayah" or row["status"] == "rejected" or row.get("ayah") is None:
                continue
            want = {w for w in range(Q.first_word.get((row["sura"], row["ayah"]), -1), len(Q.text))
                    if Q.sura[w] == row["sura"] and Q.ayah[w] == row["ayah"]} if (row["sura"], row["ayah"]) in Q.first_word else set()
            over = [m for m in pieces if min(m["t1"], row["b"]) - max(m["t0"], row["a"]) > 0.3]
            got = {w for m in over if "w0" in m for w in range(m["w0"], m["w1"] + 1)}
            placed["right" if want & got else "elsewhere" if got else "not placed"] += 1
        # words: each judged word by the review of its ayah (the row of that ayah over its time)
        per_row = defaultdict(list)
        for m in pieces:
            for x in m.get("words") or []:
                w = x["w"]
                row = next((rw for rw in rows if rw["kind"] == "ayah" and rw.get("sura") == Q.sura[w]
                            and rw.get("ayah") == Q.ayah[w] and rw["a"] - 1 <= x["t0"] <= rw["b"] + 1), None)
                if row is None or row["status"] == "rejected":
                    continue
                per_row[row["id"]].append((m, x))
                for g in groups:
                    words[row["k"], g][x["v"]] += 1
                if x["v"] != "ok" and x["v"] != "missing":
                    ok = waqf_again(Q, m, x)
                    key = "not checked" if ok is None else "stop form" if ok else "other"
                    waqf[row["k"], key] += 1
                    if ok:
                        gap, sound = gap_after(Q, m, x["w"])
                        why = ("after a long vowel" if sound and sound.endswith(":") else
                               "after n or m" if sound in ("n", "m") else
                               "no gap measured" if gap is None else
                               "under 0.15 s" if gap < 0.15 else "0.15-0.25 s" if gap < 0.25 else "0.25 s or more")
                        gaps[why] += 1
        for row in rows:
            if row["id"] not in per_row:
                continue
            vs = [x["v"] for _, x in per_row[row["id"]]]
            for g in groups:
                a = ayahs[row["k"], g]
                a["all"] += 1
                a["flagged"] += any(v != "ok" for v in vs)
                a["flagged_sure"] += any(v in ("tashkeel", "letter", "missing") for v in vs)
    out = {
        "files": files, "hours": round(seconds / 3600, 2), "speed": round(seconds / max(took, 1e-9), 1),
        "placed": dict(placed),
        "words": {f"{k}|{g}": dict(c) for (k, g), c in sorted(words.items())},
        "ayahs": {f"{k}|{g}": dict(c) for (k, g), c in sorted(ayahs.items())},
        "waqf": {f"{k}|{why}": n for (k, why), n in sorted(waqf.items())},
        "waqf_gaps": dict(gaps),
    }
    if out_path:
        json.dump(out, open(out_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    if len(sys.argv) not in (3, 4):
        print(__doc__)
    else:
        main(*sys.argv[1:])
