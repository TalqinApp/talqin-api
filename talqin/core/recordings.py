"""The readers' recitations, shared by their choice, for training Talqin's models (the dashboard's NewRecordings),
and published in an open dataset when they agree to that too (publish). Signed-in readers and guests alike (a
guest's are kept under the app's random id for the install, no account).
The app asks once whether to share, keeps each recitation, and sends it on any network: its audio (16 kHz mono 16-bit WAV,
at most 12 minutes a part) and the phrases its tracker heard, cut at pauses as the training clips are. Here each
phrase is cut at the pauses around it (the tracker's loudness rule), kept as FLAC, and given the time of each word
(the streaming model's sounds lined up with the words' sounds, without the stray sound the model writes where its
audio starts). The dashboard reads what changed from the feed. The home server keeps all of it, with a copy in a private storage (home.py).

  PUT    /v1/me/recordings/{id}          one recitation: form fields `meta` (JSON, below) and `audio` (the WAV)
  DELETE /v1/me/recordings               all of the reader's recordings, here and (through the feed) in the dashboard
  PUT    /v1/devices/{device}/recordings/{id}   the same from a guest (at most GUEST_PER_HOUR an hour a device)
  DELETE /v1/devices/{device}/recordings        all of a guest's recordings from that install
  PUT    /v1/me/publish                  {"publish": bool}: may all of the reader's recordings be published
  PUT    /v1/devices/{device}/publish    the same for a guest's recordings from that install
  GET    /v1/staff/feed?after=N          what changed after N, in order: reader, reader_gone, recording,
                                         recording_gone, publish (the dashboard's key: TALQIN_STAFF_TOKEN)
  GET    /v1/staff/audio/{id}/{n}.flac   a piece's audio (410: let go here, Hugging Face and home have it: home.py)

meta: {"riwayah", "mode", "app", "tracking", "at", "device" (the install's id), "publish" (true: agreed),
       "screen" (where it was recited: quran, lesson, review, challenge, find, demo), "context" (a few short values
       about it: a lesson's step, a challenge's game and level),
       "reader": {"sex", "age", "tajweed", "country"} (what the reader chose to give; country: an ISO code),
       "pieces": [{"t0", "t1" (seconds in the audio: its first and last sounds heard), "w0", "w1" (its words),
                   "special" (istiadha, basmala), "heard", "verdicts"}]}

The cutting runs apart from the API, every few minutes, all that waits, one at a time:
                                                                 python -m talqin.core.recordings work
                                                                 python -m talqin.core.recordings report | retry
A reader's request to delete what they shared (through the contact page; the app has no button for it):
  python -m talqin.core.recordings delete-reader <email or account id>   all a signed-in reader shared
  python -m talqin.core.recordings delete-guest <install id>             all a guest shared from that install
(both tell the dashboard through the feed; already trained models and published dataset versions keep what they had)
Settings: RECORDINGS_DIR (where the audio is kept), TALQIN_STAFF_TOKEN (the dashboard's key: long and random),
READER_PER_HOUR (60 recordings a reader sends in an hour), READER_SECONDS_DAY (43200: their audio in 24 hours),
GUEST_SECONDS_HOUR (7200: the audio all guests send in an hour), MIN_FREE_GB (limits.py: no new recording below it).
"""
import hashlib
import hmac
import io
import json
import os
import re
import shutil
import sys
import time
import wave
from pathlib import Path

import edlib
import numpy as np
import sherpa_onnx
from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from .. import config
from ..riwayat import served
from ..stream import StreamModel
from . import accounts, limits
from .sounds import Sounds

SR = 16000
# The loudness rule of the devices' tracker (packages/tracker's tracker.ts), to find the pauses
FRAME = 512  # 32 ms
PAUSE_S = 0.45  # a silence this long ends the phrase
LOUD_DB = 12  # this much over the room's noise floor starts voice...
KEEP_DB = 8  # ...and voice goes on while this much over it...
RANGE_DB = 25  # ...if also within this much of the loud parts
FLOOR_GAP_DB = 20
LEVELS_S = 15

DIR = Path(os.environ.get("RECORDINGS_DIR", "/data/recordings"))
STAFF_TOKEN = os.environ.get("TALQIN_STAFF_TOKEN", "")
ID = re.compile(r"^[0-9a-f]{32}-[0-9]{1,3}$")  # the app's recitation id, and the part
SCREEN = re.compile(r"^[a-z]{1,20}$")  # where a recitation was recited (the app's RecitedAt)
MAX_SECONDS = 12 * 60
MAX_BYTES = 44 + MAX_SECONDS * SR * 2 + 4096
MAX_PIECES = 600
MAX_WORDS = 300  # in one piece
TRIES = 3  # a recording whose cutting stopped the worker this often is set aside (failed)
PAD_S = 0.3  # audio kept before the voice starts and after it ends (vad.py)
DELAY = 0.2  # the model writes a sound about this long after it starts (the first sound after the voice starts:
             # median 0.14 to 0.26 s on 282 ayahs of two reciters)
LEAD_S = 0.5  # audio heard before a piece: the model writes a stray sound where its audio starts
DEVICE = re.compile(r"^[0-9a-f]{32}$")  # the app's random id for the install (devices.py)
GUEST_PER_HOUR = 30  # recordings a guest's install may send in an hour
GUEST_PER_HOUR_ADDRESS = 40  # ...and from one internet address, whatever installs it claims (in each API worker)
GUEST_SECONDS_HOUR = int(os.environ.get("GUEST_SECONDS_HOUR", "7200"))  # all guests together: audio an hour
READER_PER_HOUR = int(os.environ.get("READER_PER_HOUR", "60"))  # a signed-in reader's (the busiest real hour: 19)
READER_SECONDS_DAY = int(os.environ.get("READER_SECONDS_DAY", str(12 * 3600)))  # ...and their audio in 24 hours
MAX_META = 1000 * 1024  # bytes of a recording's meta: far above a real one (about 0.8 KB a piece, 2 KB with its
                        # verdicts; a 12-minute part has 100 to 150 pieces). The form's own limit for a field is 1 MB.
# beyond these: 429, and the app sends it again later; with the disk nearly full (limits.py): 503, the same

SCHEMA = """
create table if not exists recordings (
  id text primary key,
  uid text references readers on delete set null,
  created timestamptz not null default now(),
  state text not null default 'new',  -- new: waits to be cut; done; failed
  tries integer not null default 0,
  seconds real not null,
  meta jsonb not null,
  data jsonb);
create index if not exists recordings_uid on recordings (uid);
create index if not exists recordings_new on recordings (created) where state = 'new';
alter table recordings add column if not exists device text;  -- the install it came from
alter table recordings add column if not exists guest boolean not null default false;  -- sent with no account
create index if not exists recordings_device on recordings (device);
alter table recordings add column if not exists publish boolean not null default false;  -- agreed to an open dataset
create index if not exists recordings_guest on recordings (created) where guest;
create index if not exists recordings_uid_created on recordings (uid, created);
-- each reader's last publishing choice (a guest install's: 'device:<id>'), for what they send after it from an install
-- that has not heard of it yet
-- when a worker took it to cut (work_one): another one leaves it alone for an hour (the first may have died)
alter table recordings add column if not exists claimed timestamptz;
-- a guest install's own key (X-Talqin-Device-Key; its hash), apart from its id: the first one it sent; from then on
-- what it shared is sent, changed or deleted only with it (installs that never sent one: by their id, as before)
create table if not exists device_keys (
  device text primary key,
  key_hash text not null,
  at timestamptz not null default now());
create table if not exists publish_choices (
  ref text primary key,
  publish boolean not null,
  at timestamptz not null default now());
-- a report's phrase is never published, whatever its reader chose (reports.py)
update recordings set publish = false where publish and meta->>'source' = 'report';
do $$ begin
  alter table recordings add constraint recordings_report_kept check (not publish or meta->>'source' is distinct from 'report');
exception when duplicate_object then null; end $$;
"""
accounts.more_schema.append(SCHEMA)

router = APIRouter(prefix="/v1")


def files_of(rid):
    return DIR / rid[:2] / rid


def incoming(rid):
    return DIR / "incoming" / f"{rid}.wav"


def remove(rid):
    incoming(rid).unlink(missing_ok=True)
    shutil.rmtree(files_of(rid), ignore_errors=True)


def delete_of(conn, uid):
    """All of a reader's recordings: their rows and files, and the dashboard told (the feed)."""
    ids = [rid for (rid,) in conn.execute("delete from recordings where uid = %s returning id", (uid,))]
    for rid in ids:
        _told_gone(conn, rid)
        remove(rid)
    return ids


def _told_gone(conn, rid):
    """A recording deleted: the feed tells it, and what it told of it before goes (whose it was, its words)."""
    accounts.log(conn, "recording_gone", rid)
    conn.execute("update feed set data = null where kind = 'recording' and ref = %s", (rid,))


def delete_guest(conn, device):
    """All of a guest's recordings from one install (not those it sent signed in)."""
    ids = [rid for (rid,) in conn.execute("delete from recordings where device = %s and guest returning id", (device,))]
    for rid in ids:
        _told_gone(conn, rid)
        remove(rid)
    return ids


def _forget(conn, uid, keep_recordings):  # an account deleted: its recordings too, or (keep) only unlinked from it
    conn.execute("delete from publish_choices where ref = %s", (uid,))
    if not keep_recordings:
        delete_of(conn, uid)
        return
    # a report's phrase labelled (reports.py): the reader never shared it, so it goes whatever they chose
    for (rid,) in conn.execute("delete from recordings where uid = %s and meta->>'source' = 'report' returning id",
                               (uid,)).fetchall():
        _told_gone(conn, rid)
        remove(rid)


accounts.on_forget.append(_forget)


def wav_pcm(data):
    """16 kHz mono 16-bit WAV bytes as samples; ValueError for anything else."""
    try:
        with wave.open(io.BytesIO(data)) as w:
            if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, SR):
                raise ValueError("16 kHz mono 16-bit WAV only")
            return np.frombuffer(w.readframes(w.getnframes()), "<i2")
    except (wave.Error, EOFError) as e:
        raise ValueError(f"not a WAV file: {e}") from e


def wav_seconds(file):
    """The seconds of a 16 kHz mono 16-bit WAV file; ValueError for anything else."""
    file.seek(0)
    try:
        with wave.open(file, "rb") as w:
            if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, SR):
                raise ValueError("16 kHz mono 16-bit WAV only")
            n = 0
            while frames := w.readframes(1 << 16):
                n += len(frames) // 2
            return n / SR
    except (wave.Error, EOFError) as e:
        raise ValueError(f"not a WAV file: {e}") from e


def check_meta(meta, seconds):
    """What the app says about the audio, checked (422 when wrong)."""
    def bad(why):
        raise HTTPException(422, why)

    if not isinstance(meta, dict) or not isinstance(meta.get("pieces"), list):
        bad("no pieces")
    if len(meta["pieces"]) > MAX_PIECES:
        bad("too many pieces")
    if meta.get("riwayah") not in [r.id for r in served()]:  # a list: it may be anything, an object too
        bad("no such riwayah here")
    for p in meta["pieces"]:
        if not isinstance(p, dict):
            bad("a piece is not an object")
        t0, t1 = p.get("t0"), p.get("t1")
        if not all(isinstance(t, (int, float)) and abs(t) < 1e9 for t in (t0, t1)) or not 0 <= t0 <= t1 <= seconds + 1:
            bad("a piece's times are not in the audio")
        if any(p.get(k) is not None and (not isinstance(p[k], int) or not 0 <= p[k] < 1_000_000) for k in ("w0", "w1")):
            bad("a piece's words are not word numbers")
    screen, context = meta.get("screen"), meta.get("context")
    if screen is not None and not (isinstance(screen, str) and SCREEN.match(screen)):
        bad("screen: a short word")
    if context is not None and not (isinstance(context, dict) and len(context) <= 8 and all(
            isinstance(k, str) and len(k) <= 20 and isinstance(v, (str, int, float, bool)) and len(str(v)) <= 40
            for k, v in context.items())):
        bad("context: a few short values")


def _read(rid, meta, file):
    """The audio, checked and put with those that wait to be cut: its meta and its seconds. A little at a time: whole in
    memory, 40 of the longest at once took a worker to 1.4 GB, with the server's 2 GB for everything."""
    if file.seek(0, os.SEEK_END) > MAX_BYTES:
        raise HTTPException(413, f"at most {MAX_SECONDS // 60} minutes a part")
    try:
        seconds = wav_seconds(file)
    except ValueError as e:
        raise HTTPException(422, str(e))
    try:
        m = json.loads(meta)
        json.dumps(m, allow_nan=False)  # numbers the database's JSON has no word for (1e999) are not JSON here
    except ValueError:
        raise HTTPException(422, "meta is not JSON")
    if "\x00" in meta or "\\u0000" in meta:  # nor can it keep this character
        raise HTTPException(422, "meta is not JSON")
    check_meta(m, seconds)
    path = incoming(rid)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.part")
    file.seek(0)
    with open(tmp, "wb") as out:
        shutil.copyfileobj(file, out, 1 << 18)
    tmp.replace(path)
    return m, seconds


def _keep(rid, meta, audio, uid, device, check=None):
    """One recitation, kept to be cut (by a reader [uid], or a guest's install [device] when uid is None). check(conn):
    the sender's limits, for a recording not kept yet (raises 429)."""
    if not ID.match(rid):
        raise HTTPException(422, "not a recording id")
    with accounts.pool.connection() as conn:
        row = conn.execute("select uid, device, guest from recordings where id = %s", (rid,)).fetchone()
        if row is None and check is not None:
            check(conn)
    if row is not None:  # sent before (the answer was lost): kept once, for whoever sent it
        if (row[0] != uid) if uid else (not row[2] or row[1] != device):
            raise HTTPException(409, "the id is taken")
        return {"kept": True}
    if len(meta) > MAX_META:  # kept in the database, the feed and the dashboard: not megabytes of anything
        raise HTTPException(413, "the meta is too big")
    limits.need_room(DIR)
    m, seconds = _read(rid, meta, audio.file)
    publish = m.get("publish") is True
    if uid and isinstance(m.get("device"), str) and DEVICE.match(m["device"]):
        device = m["device"]  # a reader's install, for the statistics
    path = incoming(rid)
    try:
        with accounts.pool.connection() as conn:
            # the last choice they told the server, from any install, before the one this recording was sent with; read
            # and the recording kept under its lock: a change of mind at this moment comes before or after, never between
            _choice_lock(conn, uid or f"device:{device}")
            told = conn.execute("select publish from publish_choices where ref = %s",
                                (uid or f"device:{device}",)).fetchone()
            if told is not None:
                publish = told[0]
            conn.execute("""insert into recordings (id, uid, device, guest, publish, seconds, meta)
                            values (%s, %s, %s, %s, %s, %s, %s) on conflict (id) do nothing""",
                         (rid, uid, device, uid is None, publish, seconds, Jsonb(m)))
    except Exception:
        # not kept in the database: its file must not stay either (no row, so no limit ever counted it, and
        # nothing would ever remove it: 23 MB at each try, without end)
        path.unlink(missing_ok=True)
        raise
    return {"kept": True}


@router.put("/me/recordings/{rid}")
def put_recording(rid: str, meta: str = Form(...), audio: UploadFile = File(...), uid: str = Depends(accounts.reader)):
    def check(conn):
        n = conn.execute("select count(*) from recordings where uid = %s and created > now() - interval '1 hour'",
                         (uid,)).fetchone()[0]
        if n >= READER_PER_HOUR:
            raise HTTPException(429, "too many recordings this hour")
        day = conn.execute("""select coalesce(sum(seconds), 0) from recordings where uid = %s
                              and created > now() - interval '24 hours'""", (uid,)).fetchone()[0]
        if day >= READER_SECONDS_DAY:  # 60 an hour of 12 minutes each would be 12 hours of audio every hour
            raise HTTPException(429, "too much audio today")

    return _keep(rid, meta, audio, uid, None, check)


_recent = {}  # an internet address -> when its guest recordings came this hour (each API process its own)


def _address(request):
    return limits.address(request.headers, request.client)


def _from_too_often(address):
    now = time.monotonic()
    if len(_recent) > 10_000:  # let go of the addresses not seen this hour
        for a in [a for a, ts in _recent.items() if not ts or now - ts[-1] >= 3600]:
            del _recent[a]
    times = [t for t in _recent.get(address, ()) if now - t < 3600]
    if len(times) >= GUEST_PER_HOUR_ADDRESS:
        _recent[address] = times
        return True
    _recent[address] = [*times, now]
    return False


def _its_key(device, key):
    """A guest install's request: refused (403) when it has a key and this is not it; its first key kept."""
    if key is not None and not DEVICE.match(key):
        raise HTTPException(422, "not a device key")
    with accounts.pool.connection() as conn:
        row = conn.execute("select key_hash from device_keys where device = %s", (device,)).fetchone()
        if row is None:
            if key is not None:
                conn.execute("insert into device_keys (device, key_hash) values (%s, %s) on conflict do nothing",
                             (device, hashlib.sha256(key.encode()).hexdigest()))
            return
    if key is None or not hmac.compare_digest(row[0], hashlib.sha256(key.encode()).hexdigest()):
        raise HTTPException(403, "not this install's key")


@router.put("/devices/{device}/recordings/{rid}")
def put_guest_recording(device: str, rid: str, request: Request, meta: str = Form(...), audio: UploadFile = File(...),
                        x_talqin_device_key: str | None = Header(default=None)):
    if accounts.pool is None:
        raise HTTPException(503, "recordings are not kept on this server")
    if not DEVICE.match(device):
        raise HTTPException(422, "not a device id")
    _its_key(device, x_talqin_device_key)

    def check(conn):
        recent = conn.execute("select count(*) from recordings where device = %s and created > now() - interval '1 hour'",
                              (device,)).fetchone()[0]
        everyone = conn.execute("""select coalesce(sum(seconds), 0) from recordings where guest
                                   and created > now() - interval '1 hour'""").fetchone()[0]
        if recent >= GUEST_PER_HOUR or everyone >= GUEST_SECONDS_HOUR or _from_too_often(_address(request)):
            raise HTTPException(429, "too many recordings this hour")

    return _keep(rid, meta, audio, None, device, check)


@router.delete("/devices/{device}/recordings")
def forget_guest_recordings(device: str, x_talqin_device_key: str | None = Header(default=None)):
    if accounts.pool is None:
        raise HTTPException(503, "recordings are not kept on this server")
    if not DEVICE.match(device):
        raise HTTPException(422, "not a device id")
    _its_key(device, x_talqin_device_key)
    with accounts.pool.connection() as conn:
        return {"deleted": len(delete_guest(conn, device))}


@router.delete("/me/recordings")
def forget_recordings(uid: str = Depends(accounts.reader)):
    with accounts.pool.connection() as conn:
        return {"deleted": len(delete_of(conn, uid))}


def _choice_lock(conn, ref):
    """One reader's (or guest install's) publishing choice and recordings, one transaction at a time."""
    conn.execute("select pg_advisory_xact_lock(hashtext(%s))", (f"publish:{ref}",))


def set_publish(conn, publish, uid=None, device=None):
    """A reader's choice (or a guest install's) to have their recordings published in an open dataset, on all of
    them, and the dashboard told. Under the feed's lock: a recording being finished (work_one) waits for it, or it
    for that, so the feed never tells an older choice after a newer one."""
    conn.execute("select pg_advisory_xact_lock(7172)")
    _choice_lock(conn, uid or f"device:{device}")
    conn.execute("""insert into publish_choices (ref, publish) values (%s, %s)
                    on conflict (ref) do update set publish = excluded.publish, at = now()""",
                 (uid or f"device:{device}", publish))
    # a report's phrase stays out (never shared by its reader)
    if uid:
        n = conn.execute("""update recordings set publish = %s where uid = %s
                            and meta->>'source' is distinct from 'report'""", (publish, uid)).rowcount
        data, ref = {"publish": publish}, uid
    else:
        n = conn.execute("""update recordings set publish = %s where device = %s and guest
                            and meta->>'source' is distinct from 'report'""", (publish, device)).rowcount
        data, ref = {"publish": publish, "guest": True}, device
    if n:
        accounts.log(conn, "publish", ref, data)
    return n


class Publish(BaseModel):
    publish: bool


@router.put("/me/publish")
def put_publish(body: Publish, uid: str = Depends(accounts.reader)):
    with accounts.pool.connection() as conn:
        return {"updated": set_publish(conn, body.publish, uid=uid)}


@router.put("/devices/{device}/publish")
def put_guest_publish(device: str, body: Publish, x_talqin_device_key: str | None = Header(default=None)):
    if accounts.pool is None:
        raise HTTPException(503, "recordings are not kept on this server")
    if not DEVICE.match(device):
        raise HTTPException(422, "not a device id")
    _its_key(device, x_talqin_device_key)
    with accounts.pool.connection() as conn:
        return {"updated": set_publish(conn, body.publish, device=device)}


def staff(authorization: str = Header(default="")):
    """The dashboard, by its key."""
    if not STAFF_TOKEN or accounts.pool is None:
        raise HTTPException(503, "no staff key on this server")
    if not hmac.compare_digest(authorization.encode(), f"Bearer {STAFF_TOKEN}".encode()):
        raise HTTPException(401, "not the staff key")


@router.get("/staff/feed", dependencies=[Depends(staff)])
def feed(after: int = 0, limit: int = 200):
    limit = max(1, min(limit, 500))
    with accounts.pool.connection() as conn:
        rows = conn.execute("select seq, at, kind, ref, data from feed where seq > %s order by seq limit %s",
                            (after, limit)).fetchall()
    return {"events": [{"seq": s, "at": at.isoformat(), "kind": k, "ref": r, "data": d} for s, at, k, r, d in rows],
            "after": rows[-1][0] if rows else after, "more": len(rows) == limit}


@router.get("/staff/audio/{rid}/{n}.flac", dependencies=[Depends(staff)])
def piece_audio(rid: str, n: int):
    path = files_of(rid) / f"{n}.flac"
    if not ID.match(rid):
        raise HTTPException(404)
    if not path.is_file():
        with accounts.pool.connection() as conn:
            gone = conn.execute("select 1 from recordings where id = %s and audio_gone is not null", (rid,)).fetchone()
        raise HTTPException(410 if gone else 404, "its audio is on the home server only" if gone else None)
    return FileResponse(path, media_type="audio/flac")


# --- the cutting ---------------------------------------------------------------------------------------------------

def phrases(pcm):
    """Where the voice is, by the devices' tracker's loudness rule (tracker.ts's Loudness): stretches of voice with no pause
    (PAUSE_S) inside, [(start, end)] in seconds. The room's levels come from the 15 s around each moment (live, the
    tracker has only the seconds before, so the first ones count as voice until the reader is heard)."""
    n = len(pcm) // FRAME
    if n == 0:
        return []
    frames = pcm[:n * FRAME].astype(np.float64).reshape(n, FRAME)
    db = 10 * np.log10(np.mean(frames ** 2, axis=1) + 1e-10)
    half, step = round(LEVELS_S * SR / FRAME) // 2, 16  # the levels anew every half second
    out, speaking, start, last = [], False, None, 0.0
    for b in range(0, n, step):
        c = min(n, b + step)
        floor, peak = np.percentile(db[max(0, b - half):min(n, c + half)], [5, 90])
        floor = min(floor, peak - FLOOR_GAP_DB)
        on, goes = max(floor + LOUD_DB, peak - RANGE_DB), max(floor + KEEP_DB, peak - RANGE_DB)
        for i in range(b, c):
            speaking = db[i] > on or (speaking and db[i] > goes)
            if speaking:
                t = i * FRAME / SR
                if start is None:
                    start = t
                elif t - last >= PAUSE_S:
                    out.append((start, last))
                    start = t
                last = t + FRAME / SR
    if start is not None:
        out.append((start, last))
    return out


def spans(pieces, voice, seconds):
    """Where to cut each piece (sorted by t0): from PAD_S before the voice its sounds are in until PAD_S after it,
    never into the next piece. [(start, end, voice start, voice end)] in seconds."""
    out = []
    for p in pieces:
        inside = [(a, b) for a, b in voice if b > p["t0"] and a < p["t1"] + 0.05]
        if not inside:  # a short piece just before its voice (the model writes a sound early): the nearest voice
            near = min(voice, key=lambda v: max(v[0] - p["t1"], p["t0"] - v[1]), default=None)
            if near is not None and max(near[0] - p["t1"], p["t0"] - near[1]) < 0.4:
                inside = [near]
        v0, v1 = (min(a for a, _ in inside), max(b for _, b in inside)) if inside else (p["t0"], p["t1"] + 0.4)
        out.append([max(0.0, v0 - PAD_S), min(seconds, v1 + PAD_S), v0, v1])
    for k in range(len(out) - 1):
        x, y = out[k], out[k + 1]
        if x[1] > y[0]:  # too close: halfway between their voices (or their sounds, when the tracker cut a phrase)
            mid = (x[3] + y[2]) / 2 if x[3] <= y[2] else (pieces[k]["t1"] + pieces[k + 1]["t0"]) / 2
            x[1] = y[0] = max(x[0], min(mid, y[1]))
            x[3], y[2] = min(x[3], x[1]), max(y[2], y[0])
    return out


def starts(words, got):
    """Each word's first sound heard ([sounds of each word] against [(sound, seconds)]): seconds, or None
    (word_times.py's, the same)."""
    expected = "".join(words)
    if not expected or not got:
        return [None] * len(words)
    a = edlib.align(expected, "".join(c for c, _ in got), mode="NW", task="path")
    at = {}  # expected sound -> heard sound
    i = j = 0
    num = ""
    for ch in a["cigar"] or "":
        if ch.isdigit():
            num += ch
            continue
        n, num = int(num), ""
        if ch in "=X":
            for k in range(n):
                if ch == "=" or i + k not in at:
                    at[i + k] = j + k
            i, j = i + n, j + n
        elif ch == "I":  # an expected sound not heard
            i += n
        else:  # "D": a sound heard more (a repeat, a sound between words)
            j += n
    out, k = [], 0
    for w in words:
        out.append(next((got[at[x]][1] for x in range(k, k + len(w)) if x in at), None))
        k += len(w)
    return out


def fill(times, end):
    """Words never heard: between the words around them; then never going back (word_times.py's)."""
    n = len(times)
    known = [i for i, t in enumerate(times) if t is not None]
    if not known:
        return [round(end * i / max(1, n), 2) for i in range(n)]
    out = list(times)
    for i in range(n):
        if out[i] is not None:
            continue
        before = max((k for k in known if k < i), default=None)
        after = min((k for k in known if k > i), default=None)
        if before is None:
            out[i] = times[after] * i / max(1, after)
        elif after is None:
            out[i] = times[before] + (end - times[before]) * (i - before) / (n - before)
        else:
            out[i] = times[before] + (times[after] - times[before]) * (i - before) / (after - before)
    for i in range(1, n):
        out[i] = max(out[i], out[i - 1])
    return [round(max(0.0, t), 2) for t in out]


def recognizer(folder):
    """The streaming model in `folder` (model.int8.onnx, tokens.txt)."""
    return sherpa_onnx.OnlineRecognizer.from_zipformer2_ctc(
        tokens=f"{folder}/tokens.txt", model=f"{folder}/model.int8.onnx", num_threads=1, sample_rate=SR,
        feature_dim=80, decoding_method="greedy_search", provider="cpu")


class Cutter:
    """One riwayah's text, sounds and streaming model, for cutting its recordings."""

    def __init__(self, riwayah):
        folder = config.DATA / riwayah.id / "core"
        quran = json.load(open(folder / "quran.json", encoding="utf-8"))
        sounds = json.load(open(folder / "sounds.json", encoding="utf-8"))
        self.words = quran["words"]  # [text, surah, ayah] (ayah 0: a basmala)
        self.istiadha = " ".join(quran["istiadha"])
        self.sounds = sounds["words"]  # each word's sounds, one character each
        self.chars = sounds["chars"]  # the model's sound -> its character
        self.letters = Sounds(sounds)  # sounds as plain Arabic letters (what the app shows as heard)
        self.rec = recognizer(StreamModel(riwayah.stream_dir(), set(self.chars)).dir)

    def heard(self, pcm, after=0.0):
        """The model's sounds in the audio from `after` seconds on, as (character, seconds)."""
        s = self.rec.create_stream()
        s.accept_waveform(SR, pcm)
        s.accept_waveform(SR, np.zeros(SR // 2, np.float32))  # the last sounds come out too
        s.input_finished()
        while self.rec.is_ready(s):
            self.rec.decode_stream(s)
        r = self.rec.get_result_all(s)
        return [(self.chars[t], r.start_time + ts) for t, ts in zip(r.tokens, r.timestamps)
                if t in self.chars and r.start_time + ts >= after]

    def heard_text(self, got):
        """The model's sounds as plain Arabic letters (None if they cannot be written: the piece is cut all the same)."""
        try:
            return self.letters.to_arabic("".join(c for c, _ in got)) or None
        except Exception:  # noqa: BLE001
            return None

    def placed(self, p):
        w0, w1 = p.get("w0"), p.get("w1")
        return isinstance(w0, int) and isinstance(w1, int) and 0 <= w0 <= w1 < len(self.words) and w1 - w0 < MAX_WORDS

    def cut(self, rid, meta):
        """The recording's pieces, kept as FLAC: what each is and when each of its words starts and ends."""
        import soundfile  # only the worker writes FLAC

        pcm16 = wav_pcm(incoming(rid).read_bytes())
        pcm = pcm16.astype(np.float32) / 32768
        seconds = len(pcm) / SR
        pieces = sorted((p for p in meta["pieces"] if self.placed(p) or p.get("special") in ("istiadha", "basmala")),
                        key=lambda p: p["t0"])
        folder = files_of(rid)
        folder.mkdir(parents=True, exist_ok=True)
        out = []
        for p, (a, b, v0, v1) in zip(pieces, spans(pieces, phrases(pcm), seconds)):
            i, j = round(a * SR), round(b * SR)
            if j - i < SR // 4:
                continue
            n = len(out)
            soundfile.write(folder / f"{n}.flac", pcm16[i:j], SR, format="FLAC", subtype="PCM_16")
            piece = {"n": n, "at": round(a, 2), "seconds": round((j - i) / SR, 2), "special": p.get("special"),
                     "voice": [round(max(0.0, v0 - a), 2), round(min(v1, b) - a, 2)],  # where the voice is in it
                     "heard": p.get("heard"), "verdicts": p.get("verdicts")}
            if self.placed(p):
                words = list(range(p["w0"], p["w1"] + 1))
                voice_end = min(v1, b) - a
                # heard with the half second before (silence, or the end of the piece before: its sounds dropped)
                lead = pcm[max(0, i - round(LEAD_S * SR)):i]
                lead = np.concatenate([np.zeros(round(LEAD_S * SR) - len(lead), np.float32), lead])
                got = [(c, t - LEAD_S) for c, t in self.heard(np.concatenate([lead, pcm[i:j]]),
                                                             after=LEAD_S + max(0.0, v0 - a - 0.1))]
                begin = fill([None if t is None else max(0.0, t - DELAY)
                              for t in starts([self.sounds[w] for w in words], got)], voice_end)
                voice_start = round(max(0.0, v0 - a), 2)
                if begin and voice_start <= begin[0] < voice_start + 0.6:  # the first word starts with the voice
                    begin[0] = voice_start
                if piece["heard"] is None:  # a report's phrase (reports.py): what the model heard here, as the app's
                    piece["heard"] = self.heard_text(got)
                ends = begin[1:] + [round(voice_end, 2)]
                first, last = self.words[words[0]], self.words[words[-1]]
                piece.update(w0=words[0], w1=words[-1], sura=first[1], ayah0=first[2], ayah1=last[2],
                             text=" ".join(self.words[w][0] for w in words),
                             words=[[w, s, max(s, e)] for w, s, e in zip(words, begin, ends)])
            else:
                piece.update(text=self.istiadha if p["special"] == "istiadha" else " ".join(
                    self.words[w][0] for w in range(4)), words=[])
            out.append(piece)
        return out, seconds


def work_one(cutters):
    """Cuts the oldest recording waiting, if any (False: none waiting)."""
    with accounts.pool.connection() as conn:
        conn.execute(f"update recordings set state = 'failed' where state = 'new' and tries >= {TRIES}")
        row = conn.execute(f"""update recordings set tries = tries + 1, claimed = clock_timestamp() where id = (
                                   select id from recordings where state = 'new' and tries < {TRIES}
                                   and (claimed is null or claimed < now() - interval '1 hour')
                                   order by created
                                   limit 1 for update skip locked)
                               returning id, created, meta, device, guest, claimed""").fetchone()
    if row is None:
        return False
    rid, created, meta, device, guest, claimed = row
    try:
        r = meta["riwayah"]
        if r not in cutters:
            cutters[r] = Cutter(next(x for x in served() if x.id == r))
        pieces, seconds = cutters[r].cut(rid, meta)
    except Exception as e:
        with accounts.pool.connection() as conn:
            conn.execute("update recordings set state = 'failed', data = %s where id = %s and claimed = %s",
                         (Jsonb({"error": repr(e)[:1000]}), rid, claimed))
        print(f"recordings: {rid} not cut: {e!r}", flush=True)
        return True
    with accounts.pool.connection() as conn:
        conn.execute("select pg_advisory_xact_lock(7172)")  # the publish choice read as the feed will tell it
        done = conn.execute("""update recordings set state = 'done', data = %s, home_at = null, hf_at = null, audio_gone = null
                               where id = %s and state = 'new' and claimed = %s
                               returning uid, publish""", (Jsonb({"pieces": pieces}), rid, claimed)).fetchone()
        # not ours to finish: deleted meanwhile, or taken by another worker (this one was too slow)
        taken = done is None and conn.execute("select 1 from recordings where id = %s", (rid,)).fetchone() is not None
        if done is not None:
            accounts.log(conn, "recording", rid, {
                "uid": done[0], "guest": guest, "device": device, "publish": done[1], "created": created.isoformat(),
                "seconds": round(seconds, 2), "pieces": pieces,
                **{k: meta.get(k) for k in ("riwayah", "mode", "app", "tracking", "at", "reader")},
                # a report's phrase, or a recording brought from elsewhere ("old": what was known of it there); where it
                # was recited (the dashboard's screen and context)
                **{k: meta[k] for k in ("source", "old", "screen", "context") if k in meta}})
    if done is not None:
        incoming(rid).unlink(missing_ok=True)
    elif not taken:  # deleted meanwhile: what was just written goes too (taken: the other worker's files, left to it)
        remove(rid)
    return True


def work():
    """Everything waiting cut, then done: the server runs it every few minutes (docker-compose.yml's recorder), so the
    model is in memory only while there is something to cut."""
    from . import home, mistakes  # the saved mistakes: older than their days (when set), let go here; home: what both other copies have
    accounts.open_db()
    if accounts.pool is None:
        raise SystemExit("set TALQIN_DATABASE")
    try:
        with accounts.pool.connection() as conn:
            n = mistakes.trim(conn)
        if n:
            print(f"mistakes: {n} older than {mistakes.DAYS} days let go", flush=True)
    except Exception as ex:
        print(f"mistakes: not trimmed ({ex!r})", flush=True)
    cutters, t0, n = {}, time.time(), 0
    while work_one(cutters):
        n += 1
    if n:
        print(f"recordings: {n} done in {time.time() - t0:.0f} s", flush=True)
    n = home.let_go()
    if n:
        print(f"recordings: the audio of {n} let go (home and Hugging Face have it)", flush=True)
    accounts.close_db()


def report():
    accounts.open_db()
    with accounts.pool.connection() as conn:
        for state, n, hours, readers in conn.execute(
                """select state, count(*), round((sum(seconds) / 3600)::numeric, 1), count(distinct uid)
                   from recordings group by state order by state"""):
            print(f"{state}: {n} recordings, {hours} hours, from {readers} readers")


if __name__ == "__main__":
    if sys.argv[1:2] == ["work"]:
        work()
    elif sys.argv[1:2] == ["report"]:
        report()
    elif sys.argv[1:2] == ["retry"]:  # the failed ones again (after a fix)
        accounts.open_db()
        with accounts.pool.connection() as conn:
            print(conn.execute("update recordings set state = 'new', tries = 0, claimed = null where state = 'failed'").rowcount, "again")
    elif sys.argv[1:2] == ["delete-reader"] and len(sys.argv) == 3:  # asked for through the contact page
        accounts.open_db()
        who = sys.argv[2].strip()
        with accounts.pool.connection() as conn:
            uids = [u for (u,) in conn.execute("select uid from readers where uid = %s or lower(email) = lower(%s)",
                                               (who, who))]
            if len(uids) != 1:
                print(f"{len(uids)} readers match: nothing deleted")
            else:
                print(len(delete_of(conn, uids[0])), "recordings deleted for", uids[0])
    elif sys.argv[1:2] == ["delete-guest"] and len(sys.argv) == 3:
        accounts.open_db()
        device = sys.argv[2].strip()
        if not DEVICE.match(device):
            print("not an install id")
        else:
            with accounts.pool.connection() as conn:
                print(len(delete_guest(conn, device)), "recordings deleted from install", device)
    else:
        print(__doc__)
