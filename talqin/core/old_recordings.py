"""The dashboard's old recordings (the website's, before the app) kept here as recordings, for the worker to cut and
time like the readers' shared ones. They are judged first as the app's mistake detection judges (talqin/judge_files.py
on the judge's GPU), and reach the dashboard's NewRecordings through the feed with "source": "old" and what the old
site knew of them ("old": the reader's code, the ayahs as cut and reviewed there, whether the reader is held out of
training).

  python -m talqin.core.old_recordings <folder>

folder: list.json (the dashboard's old_for_judging, each with "heldout"), judged/<name>.json (judge_files.py's) and
audio/<file> (16 kHz mono 16-bit WAV, as listed). A file longer than the app's parts (12 minutes: a juz read at once)
is kept in parts cut at pauses, as the app keeps a long recitation. A part's id comes from its file and its number, so
running it again adds only what is new. Pieces mostly inside ayahs the old site rejected are left out, and so are
pieces not placed in the Quran.
"""
import hashlib
import io
import json
import sys
import wave
from pathlib import Path

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from ..riwayat import served
from . import accounts, limits, recordings

REJECTED = 0.5  # a piece this much inside ayahs the old site rejected is left out
PART_S = recordings.MAX_SECONDS - 20  # a part's length at most (the app's parts: 12 minutes)
PAD_S = 1.0  # a part's audio before its first piece and after its last


def rid_of(file, part=0):
    """A part's id here, the same each time (as the app's: <32 hex>-<part>)."""
    return hashlib.md5(f"old:{file}".encode()).hexdigest() + f"-{part}"


def rows_of(rec, seconds=None):
    """The old site's ayahs of one file, their times in seconds (an ayah recorded alone: the whole file)."""
    def s(ms, whole):
        return whole if ms is None else round(ms / 1000, 3)
    return [{"id": r["id"], "kind": r.get("kind"), "sura": r.get("sura"), "ayah": r.get("ayah"),
             "start": s(r.get("start_ms"), 0.0), "end": s(r.get("end_ms"), seconds), "status": r.get("status"),
             "tags": r.get("tags") or [], "reviewer": r.get("reviewer"), "note": (r.get("note") or "")[:500]}
            for r in rec.get("rows") or []]


def pieces_of(judged, rows):
    """The judged pieces as the app sends its own (t0, t1, w0, w1, special, verdicts; heard: left for the worker to
    write, as the phone's model hears it), without the unplaced ones and those mostly in rejected ayahs."""
    rejected = [(r["start"], r["end"]) for r in rows
                if r["status"] == "rejected" and r["start"] is not None and r["end"] is not None]
    out = []
    for m in judged.get("pieces") or []:
        placed = isinstance(m.get("w0"), int) and isinstance(m.get("w1"), int)
        if not placed and m.get("special") not in ("istiadha", "basmala"):
            continue
        t0, t1 = float(m["t0"]), float(m["t1"])
        inside = sum(max(0.0, min(t1, b) - max(t0, a)) for a, b in rejected)
        if t1 > t0 and inside / (t1 - t0) >= REJECTED:
            continue
        p = {"t0": round(t0, 3), "t1": round(t1, 3), "heard": None}
        if placed:
            p.update(w0=m["w0"], w1=m["w1"], verdicts=m.get("words") or [])
        if m.get("special"):
            p["special"] = m["special"]
        out.append(p)
    return out


def parts_of(pieces, seconds):
    """[(start, end, pieces)] in seconds of the file: one part for a file of at most PART_S, else parts of at most
    PART_S cut at the pauses between pieces (from PAD_S before a part's first piece to PAD_S after its last)."""
    if seconds <= PART_S:
        return [(0.0, seconds, pieces)]
    groups, cur = [], []
    for p in pieces:
        if cur and p["t1"] + PAD_S - max(0.0, cur[0]["t0"] - PAD_S) > PART_S:
            groups.append(cur)
            cur = []
        cur.append(p)
    if cur:
        groups.append(cur)
    out = []
    for k, ps in enumerate(groups):
        a = max(0.0, ps[0]["t0"] - PAD_S, out[-1][1] if out else 0.0)  # never into the part before
        b = min(seconds, ps[-1]["t1"] + PAD_S)
        if k + 1 < len(groups):
            b = min(b, (ps[-1]["t1"] + groups[k + 1][0]["t0"]) / 2)
        out.append((round(a, 3), round(b, 3), ps))
    return out


def shifted(p, a):
    """A piece with its times (and its words') from the start of its part."""
    q = {**p, "t0": round(p["t0"] - a, 3), "t1": round(p["t1"] - a, 3)}
    if p.get("verdicts"):
        q["verdicts"] = [{**x, "t0": round(x["t0"] - a, 3), "t1": round(x["t1"] - a, 3)}
                         if isinstance(x.get("t0"), (int, float)) and isinstance(x.get("t1"), (int, float)) else x
                         for x in p["verdicts"]]
    return q


def meta_of(rec, pieces, a=0.0, b=None, part=0, parts=1, seconds=None):
    """The meta of the part [a, b] of an old recording: its pieces, and the old site's ayahs in it, timed from its
    start (offset: where the part starts in the old file)."""
    reader = {k: rec.get(k) for k in ("sex", "age", "tajweed") if isinstance(rec.get(k), str)}
    rows = [{**r, "start": round(r["start"] - a, 3), "end": round(r["end"] - a, 3)} for r in rows_of(rec, seconds)
            if r["end"] is not None and (b is None or r["start"] < b) and r["end"] > a]
    at = rec.get("submitted_at")
    return {"riwayah": served()[0].id, "mode": "memorize", "app": "old", "tracking": "server", "at": at,
            "publish": rec.get("public_consent") is True, "reader": reader, "source": "old",
            "old": {"reader": rec["reader"], "file": rec["file"], "group": rec.get("group") or "",
                    "complete": rec.get("complete"), "heldout": rec.get("heldout") is True,
                    "part": part, "parts": parts, "offset": round(a, 3), "rows": rows},
            "pieces": [shifted(p, a) for p in pieces]}


def wav_of(pcm):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(recordings.SR)
        w.writeframes(pcm.astype("<i2").tobytes())
    return out.getvalue()


def keep(folder, rec):
    """One old recording kept to be cut, in parts if long: [ids kept], or why not ("kept before", "not judged",
    "no piece placed", "not kept: ...")."""
    with accounts.pool.connection() as conn:
        if conn.execute("select 1 from recordings where id like %s", (rid_of(rec["file"], "%"),)).fetchone():
            return "kept before"
    judged = folder / "judged" / f"{Path(rec['file']).stem}.json"
    if not judged.exists():
        return "not judged"
    try:
        pcm = recordings.wav_pcm((folder / "audio" / rec["file"]).read_bytes())
    except ValueError as e:
        return f"not kept: {e}"
    seconds = len(pcm) / recordings.SR
    pieces = sorted(pieces_of(json.load(open(judged, encoding="utf-8")), rows_of(rec, seconds)), key=lambda p: p["t0"])
    if not pieces:
        return "no piece placed"
    parts = parts_of(pieces, seconds)
    todo = []
    for k, (a, b, ps) in enumerate(parts):
        meta = meta_of(rec, ps, a, b, k, len(parts), seconds)
        part = pcm[round(a * recordings.SR):round(b * recordings.SR)]
        try:
            recordings.check_meta(meta, len(part) / recordings.SR)
        except HTTPException as e:
            return f"not kept: {e.detail}"
        if len(json.dumps(meta, ensure_ascii=False, allow_nan=False).encode()) > recordings.MAX_META:
            return "not kept: its meta is too big"
        if len(part) > recordings.MAX_SECONDS * recordings.SR:
            return "not kept: a part is too long"
        todo.append((rid_of(rec["file"], k), meta, part))
    limits.need_room(recordings.DIR)
    kept = []
    try:
        for rid, meta, part in todo:
            path = recordings.incoming(rid)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".old.part")
            tmp.write_bytes(wav_of(part))
            tmp.replace(path)
            kept.append(rid)
            with accounts.pool.connection() as conn:
                conn.execute("""insert into recordings (id, uid, device, guest, publish, seconds, meta)
                                values (%s, null, null, false, %s, %s, %s) on conflict (id) do nothing""",
                             (rid, meta["publish"], round(len(part) / recordings.SR, 2), Jsonb(meta)))
    except Exception:
        for rid in kept:  # all its parts or none: the next run keeps it again
            with accounts.pool.connection() as conn:
                conn.execute("delete from recordings where id = %s and state = 'new'", (rid,))
            recordings.incoming(rid).unlink(missing_ok=True)
        raise
    return kept


def main(folder):
    folder = Path(folder)
    todo = json.load(open(folder / "list.json", encoding="utf-8"))
    accounts.open_db()
    if accounts.pool is None:
        raise SystemExit("set TALQIN_DATABASE")
    kept, parts, why = 0, 0, {}
    for rec in todo:
        got = keep(folder, rec)
        if isinstance(got, list):
            kept, parts = kept + 1, parts + len(got)
        else:
            why[got] = why.get(got, 0) + 1
            if got.startswith("not kept"):
                print(f"{rec['file']}: {got}", flush=True)
    print(f"{kept} old recordings kept to be cut ({parts} parts); not kept: {why or 'none'}", flush=True)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
    else:
        main(sys.argv[1])
