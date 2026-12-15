"""The home server's copies. It keeps every shared recording and the backups (deploy/private/pull.py, three times a day);
this small server keeps the recordings' audio only while it has room for it. Home reads here what changed, downloads
the pieces it lacks, and confirms each recording by its files' SHA-256; only audio confirmed so is ever let go here.

  GET  /v1/home/feed?after=N           as /v1/staff/feed, the recordings only: recording, recording_gone, publish,
                                       reader_gone (their account deleted: what they left is not theirs any more)
  GET  /v1/home/audio/{id}/{n}.flac    a piece's audio
  POST /v1/home/saved                  {"id", "pieces": {"0": sha256, ...}}: what home has of it now
                                       -> {"saved": true} | {"saved": false, "wrong": [pieces missing or different]}
                                        | {"gone": true} (no such recording any more: the feed says so too)
  POST /v1/home/done                   {"recordings", "free_gb", "backups": {name: newest file}, "problems": [...]}:
                                       a pull ended (deploy/watch.sh tells on Discord when none has for a day, or
                                       when one had problems)

make_room(): the recorder calls it at each run. With less than KEEP_FREE_GB (8.5) free on the disk, the oldest
recordings' audio goes until there is that much again; nothing home has not confirmed goes (then watch.sh tells that
the disk is getting full, at 8 GB).
Settings: TALQIN_HOME_TOKEN (home's key: long and random; none: no home server), KEEP_FREE_GB.
"""
import hashlib
import hmac
import os
import re
import shutil

from fastapi import APIRouter, Depends, Header, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from . import accounts, recordings

TOKEN = os.environ.get("TALQIN_HOME_TOKEN", "")
KEEP_FREE = float(os.environ.get("KEEP_FREE_GB", "8.5")) * 1e9
SHA = re.compile(r"^[0-9a-f]{64}$")

accounts.more_schema.append("""
alter table recordings add column if not exists home_at timestamptz;  -- home has its audio, as it is here
alter table recordings add column if not exists audio_gone timestamptz;  -- let go here for room (home has it)
create table if not exists home_pulls (at timestamptz primary key default now(), data jsonb not null);
""")

router = APIRouter(prefix="/v1/home")


def home(authorization: str = Header(default="")):
    """The home server, by its key."""
    if not TOKEN or accounts.pool is None:
        raise HTTPException(503, "no home key on this server")
    if not hmac.compare_digest(authorization.encode(), f"Bearer {TOKEN}".encode()):
        raise HTTPException(401, "not the home key")


@router.get("/feed", dependencies=[Depends(home)])
def feed(after: int = 0, limit: int = 200):
    limit = max(1, min(limit, 500))
    with accounts.pool.connection() as conn:
        rows = conn.execute("""select seq, at, kind, ref, data from feed
                               where seq > %s and kind in ('recording', 'recording_gone', 'publish', 'reader_gone')
                               order by seq limit %s""", (after, limit)).fetchall()
    return {"events": [{"seq": s, "at": at.isoformat(), "kind": k, "ref": r, "data": d} for s, at, k, r, d in rows],
            "after": rows[-1][0] if rows else after, "more": len(rows) == limit}


@router.get("/audio/{rid}/{n}.flac", dependencies=[Depends(home)])
def audio(rid: str, n: int):
    return recordings.piece_audio(rid, n)


class Saved(BaseModel):
    id: str
    pieces: dict[str, str] = Field(max_length=recordings.MAX_PIECES)


@router.post("/saved", dependencies=[Depends(home)])
def saved(body: Saved):
    if not recordings.ID.match(body.id) or not all(SHA.match(v) for v in body.pieces.values()):
        raise HTTPException(422, "not a recording id, or not SHA-256")
    with accounts.pool.connection() as conn:
        row = conn.execute("select data, audio_gone from recordings where id = %s and state = 'done' for update",
                           (body.id,)).fetchone()
        if row is None:
            return {"gone": True}
        if row[1] is not None:  # confirmed before, and let go here since
            return {"saved": True}
        wrong = []
        for p in row[0]["pieces"]:
            try:
                here = hashlib.sha256((recordings.files_of(body.id) / f"{p['n']}.flac").read_bytes()).hexdigest()
            except OSError:
                here = None  # not here: nothing to compare with, so never confirmed
            if here is None or body.pieces.get(str(p["n"])) != here:
                wrong.append(p["n"])
        conn.execute("update recordings set home_at = case when %s then now() end where id = %s", (not wrong, body.id))
    return {"saved": False, "wrong": wrong} if wrong else {"saved": True}


class Done(BaseModel):
    recordings: int = 0
    free_gb: float | None = None
    backups: dict[str, str] = Field(default={}, max_length=10)
    problems: list[str] = Field(default=[], max_length=20)


@router.post("/done", dependencies=[Depends(home)])
def done(body: Done):
    with accounts.pool.connection() as conn:
        conn.execute("insert into home_pulls (data) values (%s) on conflict (at) do nothing", (Jsonb(body.model_dump()),))
        conn.execute("delete from home_pulls where at < now() - interval '60 days'")
        (waiting,) = conn.execute("select count(*) from recordings where state = 'done' and home_at is null").fetchone()
    return {"waiting": waiting}  # recordings home has not confirmed


def free():
    recordings.DIR.mkdir(parents=True, exist_ok=True)
    return shutil.disk_usage(recordings.DIR).free


def make_room():
    """The oldest confirmed recordings' audio let go while the disk has less than KEEP_FREE_GB: how many."""
    n = 0
    while free() < KEEP_FREE:
        with accounts.pool.connection() as conn:
            row = conn.execute("""update recordings set audio_gone = now() where id = (
                                      select id from recordings
                                      where state = 'done' and home_at is not null and audio_gone is null
                                      order by created limit 1 for update skip locked)
                                  returning id""").fetchone()
            if row is None:
                break
            shutil.rmtree(recordings.files_of(row[0]), ignore_errors=True)
        n += 1
    return n
