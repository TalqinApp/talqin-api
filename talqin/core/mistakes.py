"""Pro's saved mistakes: a short FLAC clip of each word the judge marked (a letter or its tashkeel mistaken, or unsure,
with the kind it may be), cut here from the audio sent to the judge, with the expected word, what was heard, and when. Mistake
clips only, never whole recitations; kept MISTAKES_DAYS days and at most MISTAKES_MB per reader, the oldest going
first; the reader can delete them all. The history stays when the plan ends (until its days are over), so it is there
again on renewal.

  GET    /v1/me/mistakes?before=<id>   the latest 100 (before id), newest first          (Pro: voice_history)
  GET    /v1/me/mistakes/{id}.flac     one clip                                          (Pro: voice_history)
  GET    /v1/me/mistakes/stats         the most mistaken words and letters, the kinds, and mistakes per 100 words
                                       checked, week by week                             (Pro: mistake_stats)
  DELETE /v1/me/mistakes               all of them (any plan)

Settings: MISTAKES_DIR (/data/mistakes), MISTAKES_DAYS (90), MISTAKES_MB (300).
"""
import difflib
import io
import os
import re
import time
from collections import Counter, deque
from datetime import timedelta
from pathlib import Path

import numpy as np
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response

from . import accounts, limits

DIR = Path(os.environ.get("MISTAKES_DIR", "/data/mistakes"))
DAYS = int(os.environ.get("MISTAKES_DAYS", "90"))
CAP = int(float(os.environ.get("MISTAKES_MB", "300")) * 1_000_000)
SR = 16000
KEEP_S = 200  # audio kept to cut from: the judge answers a few seconds after, or after the wait in line (<= 150 s)
PAD_S = 0.15  # around the word
LONGEST_S = 4.0  # a clip, at most
MARKED = ("letter", "tashkeel", "unsure")
MARKS = re.compile("[ؐ-ًؚ-ٰٟۖ-ۭ]")  # tashkeel and Quranic marks

SCHEMA = """
create table if not exists mistakes (
  id bigserial primary key,
  uid text not null,
  at timestamptz not null default now(),
  riwayah text not null,
  word integer not null,
  verdict text not null,
  expected text,
  heard text,
  bytes integer not null);
create index if not exists mistakes_uid on mistakes (uid, id desc);
alter table mistakes add column if not exists kind text;
"""
# kind: what the mistake is about, letter or tashkeel (an unsure word's too, as the judge thinks it may be)
accounts.more_schema.append(SCHEMA)


class Clips:
    """The audio of one recitation as sent to the judge (its last KEEP_S seconds), to cut the marked words from: the
    judge's word times count from the first sample it got."""

    def __init__(self, uid, riwayah, int16):
        self.uid, self.riwayah, self.int16 = uid, riwayah, int16
        self.chunks = deque()  # (first sample, int16 samples)
        self.n = 0

    def add(self, frame):
        if self.int16:
            a = np.frombuffer(frame, "<i2", len(frame) // 2)
        else:
            a = (np.clip(np.frombuffer(frame, "<f4", len(frame) // 4), -1, 1 - 1 / 32768) * 32768).astype("<i2")
        self.chunks.append((self.n, a))
        self.n += len(a)
        while self.chunks and self.n - (self.chunks[0][0] + len(self.chunks[0][1])) > KEEP_S * SR:
            self.chunks.popleft()

    def cut(self, t0, t1):
        t1 = min(t1, t0 + LONGEST_S)
        s0, s1 = max(0, int((t0 - PAD_S) * SR)), int((t1 + PAD_S) * SR)
        parts = [a[max(0, s0 - o):max(0, s1 - o)] for o, a in self.chunks if o < s1 and o + len(a) > s0]
        pcm = np.concatenate(parts) if parts else np.zeros(0, "<i2")
        return pcm if len(pcm) >= 0.1 * SR else None

    def marked(self, piece):
        """The piece's marked words, each with its clip: [(word, verdict, expected, heard, int16 samples, kind)]."""
        out = []
        for w in piece.get("words") or []:
            if w.get("v") in MARKED and isinstance(w.get("t0"), (int, float)) and isinstance(w.get("t1"), (int, float)):
                pcm = self.cut(float(w["t0"]), float(w["t1"]))
                if pcm is not None:
                    kind = w.get("kind") if w["v"] == "unsure" else w["v"]
                    out.append((int(w["w"]), w["v"], str(w.get("exp", ""))[:80], str(w.get("got", ""))[:80], pcm,
                                kind if kind in ("letter", "tashkeel") else None))
        return out


def flac(pcm):
    import soundfile
    buf = io.BytesIO()
    soundfile.write(buf, pcm, SR, format="FLAC", subtype="PCM_16")
    return buf.getvalue()


def save(uid, riwayah, items):
    """The marked words of a piece, kept (a file each, and a row), then the reader's oldest beyond the cap let go."""
    if not items or accounts.pool is None or not limits.disk_ok(DIR):  # the disk nearly full: none kept meanwhile
        return
    folder = DIR / uid
    folder.mkdir(parents=True, exist_ok=True)
    with accounts.pool.connection() as conn:
        for word, verdict, exp, got, pcm, *rest in items:
            kind = rest[0] if rest else (verdict if verdict in ("letter", "tashkeel") else None)
            data = flac(pcm)
            mid = conn.execute("""insert into mistakes (uid, riwayah, word, verdict, expected, heard, bytes, kind)
                                  values (%s, %s, %s, %s, %s, %s, %s, %s) returning id""",
                               (uid, riwayah, word, verdict, exp, got, len(data), kind)).fetchone()[0]
            (folder / f"{mid}.flac").write_bytes(data)
        trim(conn, uid)


def trim(conn, uid=None):
    """Let go what is older than DAYS (one reader, or everyone), and a reader's oldest beyond the cap."""
    gone = conn.execute("delete from mistakes where at < now() - %s and (%s::text is null or uid = %s) returning uid, id",
                        (timedelta(days=DAYS), uid, uid)).fetchall()
    if uid is not None:
        over = conn.execute("""select id from (select id, sum(bytes) over (order by id desc) as total from mistakes
                               where uid = %s) m where total > %s""", (uid, CAP)).fetchall()
        if over:
            ids = [i for (i,) in over]
            conn.execute("delete from mistakes where id = any(%s)", (ids,))
            gone += [(uid, i) for i in ids]
    for u, i in gone:
        (DIR / u / f"{i}.flac").unlink(missing_ok=True)
    return len(gone)


def forget(conn, uid, keep_recordings):
    conn.execute("delete from mistakes where uid = %s", (uid,))
    _remove_folder(uid)


def _remove_folder(uid):
    folder = DIR / uid
    if folder.is_dir():
        for f in folder.glob("*.flac"):
            f.unlink(missing_ok=True)
        try:
            folder.rmdir()
        except OSError:
            pass


accounts.on_forget.append(forget)


def letters(rows):
    """The letters (or marks) most often mistaken: where the heard word differs from the expected one (rows: kind,
    expected, heard; an unsure word counts by the kind it may be)."""
    count = Counter()
    for verdict, exp, got in rows:
        if not exp or not got:
            continue
        if verdict == "letter":
            a, b = MARKS.sub("", exp), MARKS.sub("", got)
        else:
            a, b = exp, got
        for op, i0, i1, _, _ in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            if op in ("replace", "delete"):
                for ch in a[i0:i1]:
                    if verdict == "letter" or MARKS.match(ch):
                        count[ch] += 1
    return [{"letter": ch, "count": n} for ch, n in count.most_common(10)]


router = APIRouter(prefix="/v1/me/mistakes")


def _needs(feature):
    return accounts.needs(feature, always=True)


@router.get("")
def history(before: int = 0, uid: str = Depends(_needs("voice_history"))):
    with accounts.pool.connection() as conn:
        rows = conn.execute("""select id, at, riwayah, word, verdict, expected, heard, kind from mistakes where uid = %s
                               and (%s = 0 or id < %s) order by id desc limit 100""", (uid, before, before)).fetchall()
    return {"mistakes": [{"id": i, "at": at.isoformat(timespec="seconds"), "riwayah": r, "word": w, "verdict": v,
                          "expected": e, "heard": h, "kind": k} for i, at, r, w, v, e, h, k in rows],
            "more": len(rows) == 100}


_stats = {}  # a reader -> (when, what they had then, their statistics), in each API worker


@router.get("/stats")
def stats(uid: str = Depends(_needs("mistake_stats"))):
    """Counted again only when the reader's mistakes or words checked changed: up to 5000 words are compared letter
    by letter, not at each asking."""
    with accounts.pool.connection() as conn:
        had = conn.execute("""select (select count(*) from mistakes where uid = %s),
                                     (select coalesce(max(id), 0) from mistakes where uid = %s),
                                     (select coalesce(sum(words), 0) from usage where uid = %s
                                      and day > now() - interval '91 days')""", (uid, uid, uid)).fetchone()
    now = time.monotonic()
    kept = _stats.get(uid)
    if kept and kept[1] == had and now - kept[0] < 3600:
        return kept[2]
    if len(_stats) > 2000:
        for u in [u for u, (t, *_) in _stats.items() if now - t >= 600]:
            del _stats[u]
    out = _stats_of(uid)
    _stats[uid] = (now, had, out)
    return out


def _stats_of(uid):
    with accounts.pool.connection() as conn:
        words = conn.execute("""select word, count(*) from mistakes where uid = %s group by word order by count(*) desc,
                                word limit 20""", (uid,)).fetchall()
        kinds = conn.execute("select verdict, count(*) from mistakes where uid = %s group by verdict", (uid,)).fetchall()
        rows = conn.execute("""select coalesce(kind, verdict), expected, heard from mistakes where uid = %s
                               order by id desc limit 5000""", (uid,)).fetchall()
        weeks = conn.execute("""select w, sum(m), sum(c) from (
                                  select date_trunc('week', (at at time zone 'UTC') + interval '25 hours')::date as w,
                                         count(*) as m, 0 as c from mistakes where uid = %s group by 1
                                  union all
                                  select date_trunc('week', day + interval '1 day')::date, 0, sum(words) from usage
                                  where uid = %s and day > now() - interval '91 days' group by 1) x
                                group by w order by w""", (uid, uid)).fetchall()
    return {"words": [{"word": w, "count": n} for w, n in words],
            "kinds": {v: n for v, n in kinds},
            "letters": letters(rows),
            "weeks": [{"week": (w - timedelta(days=1)).isoformat(), "mistakes": int(m),
                       "per_100_words": round(100 * m / c, 1) if c else None} for w, m, c in weeks]}


@router.get("/{mid}.flac")
def clip(mid: int, uid: str = Depends(_needs("voice_history"))):
    with accounts.pool.connection() as conn:
        if not conn.execute("select 1 from mistakes where id = %s and uid = %s", (mid, uid)).fetchone():
            raise HTTPException(404)
    path = DIR / uid / f"{mid}.flac"
    if not path.exists():
        raise HTTPException(404)
    return Response(path.read_bytes(), media_type="audio/flac", headers={"Cache-Control": "private, max-age=86400"})


@router.delete("")
def delete_all(uid: str = Depends(accounts.device_reader)):
    with accounts.pool.connection() as conn:
        n = conn.execute("delete from mistakes where uid = %s", (uid,)).rowcount
    _remove_folder(uid)
    _stats.pop(uid, None)
    return {"deleted": n}
