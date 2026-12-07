"""Pro's saved mistakes: each word the judge marked (a letter or its tashkeel mistaken, or unsure, with the kind it
may be), kept as text: the expected word, what was heard, and when. No audio is kept. Kept MISTAKES_DAYS days and at
most MISTAKES_MAX per reader, the oldest going first; the reader can delete them all. The history stays when the plan
ends (until its days are over), so it is there again on renewal.

  GET    /v1/me/mistakes?before=<id>   the latest 100 (before id), newest first          (Pro: mistake_stats)
  GET    /v1/me/mistakes/stats         the most mistaken words and letters, the kinds, and mistakes per 100 words
                                       checked, week by week                             (Pro: mistake_stats)
  DELETE /v1/me/mistakes               all of them (any plan)

Settings: MISTAKES_DAYS (90), MISTAKES_MAX (5000); MISTAKES_DIR (/data/mistakes) holds only the reports' sounds now
(reports.py).
"""
import difflib
import os
import re
import time
from collections import Counter
from datetime import timedelta
from pathlib import Path

from fastapi import APIRouter, Depends

from . import accounts, limits

DIR = Path(os.environ.get("MISTAKES_DIR", "/data/mistakes"))
DAYS = int(os.environ.get("MISTAKES_DAYS", "90"))
MAX = int(os.environ.get("MISTAKES_MAX", "5000"))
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
# kind: what the mistake is about, letter or tashkeel (an unsure word's too, as the judge thinks it may be);
# bytes: the size of the clip once kept with it (0 since no audio is kept)
accounts.more_schema.append(SCHEMA)


def marked(piece):
    """A judged piece's marked words: [(word, verdict, expected, heard, kind)]."""
    out = []
    for w in piece.get("words") or []:
        if w.get("v") in MARKED and isinstance(w.get("w"), (int, float)):
            kind = w.get("kind") if w["v"] == "unsure" else w["v"]
            out.append((int(w["w"]), w["v"], str(w.get("exp", ""))[:80], str(w.get("got", ""))[:80],
                        kind if kind in ("letter", "tashkeel") else None))
    return out


def save(uid, riwayah, items):
    """The marked words of a piece, kept (a row each), then the reader's oldest beyond MAX let go."""
    if not items or accounts.pool is None or not limits.disk_ok(DIR):  # the disk nearly full: none kept meanwhile
        return
    with accounts.pool.connection() as conn:
        for word, verdict, exp, got, kind in items:
            conn.execute("""insert into mistakes (uid, riwayah, word, verdict, expected, heard, bytes, kind)
                            values (%s, %s, %s, %s, %s, %s, 0, %s)""", (uid, riwayah, word, verdict, exp, got, kind))
        trim(conn, uid)


def trim(conn, uid=None):
    """Let go what is older than DAYS (one reader, or everyone), and a reader's oldest beyond MAX."""
    n = conn.execute("delete from mistakes where at < now() - %s and (%s::text is null or uid = %s)",
                     (timedelta(days=DAYS), uid, uid)).rowcount
    if uid is not None:
        n += conn.execute("""delete from mistakes where id in (select id from mistakes where uid = %s
                             order by id desc offset %s)""", (uid, MAX)).rowcount
    return n


def forget(conn, uid, keep_recordings):
    conn.execute("delete from mistakes where uid = %s", (uid,))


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
def history(before: int = 0, uid: str = Depends(_needs("mistake_stats"))):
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


@router.delete("")
def delete_all(uid: str = Depends(accounts.device_reader)):
    with accounts.pool.connection() as conn:
        n = conn.execute("delete from mistakes where uid = %s", (uid,)).rowcount
    _stats.pop(uid, None)
    return {"deleted": n}
