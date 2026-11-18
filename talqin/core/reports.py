"""What readers report about a verdict (Medium and Pro): a word they think was judged wrong (a mistake that was none, or
a mistake judged correct), why (from a list), its audio, and everything the judge said of it (expected, heard,
confidence, the correct ways, why), so the team can listen and see. Once per word: a recitation's word (its
recitation and word), or a saved mistake.

  POST /v1/me/reports                  a form: data (JSON: word, verdict, kind, expected, heard, conf, details,
                                       reason, note, riwayah, session or mistake, audio_of) and audio (the phrase the
                                       word was said in, at most 25 s around it, WAV; details.clip and details.word_at:
                                       where it is in the recitation, and the word in it; details.words: every word
                                       said in it, with its times in it; none for a saved mistake: its clip is here
                                       already). audio_of: another report of this reader whose sound holds this word
                                       too (the same phrase): its sound is kept once, for both (409 if it has none)
                                       -> {reported, id, audio}: audio, whether a sound is kept with it
  GET  /v1/staff/reports?status=new    the reports, newest first (the dashboard)
  GET  /v1/staff/reports/{id}/audio    a report's sound
  POST /v1/staff/reports/{id}          {status: new | seen | fixed | dismissed, note}

Reasons: heard_wrong (read right, judged wrong), waqf (the stop not taken into account), another_way (another correct
way in the riwayah), wrong_word (judged another word than the one read), noise (noise or a cut), missed (read wrong,
judged correct), other.
"""
import asyncio
import json
import shutil

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from . import accounts, limits, mistakes
from .plans import iso
from .recordings import staff, wav_pcm

REASONS = ("heard_wrong", "waqf", "another_way", "wrong_word", "noise", "missed", "other")
MAX_AUDIO = 2_000_000  # bytes: a phrase (the app sends at most 25 s, 800 KB; about a minute here)
MAX_DETAILS = 32_000  # bytes of the judge's details (JSON, with the phrase's words)
PER_DAY = 30  # reports a reader may send in a day

SCHEMA = """
create table if not exists reports (
  id bigserial primary key,
  uid text not null,
  at timestamptz not null default now(),
  riwayah text not null default 'warsh',
  word integer not null,
  verdict text,
  kind text,
  expected text,
  heard text,
  conf integer,
  details jsonb,
  reason text not null,
  note text,
  session text,
  mistake bigint,
  audio text,
  status text not null default 'new',
  staff_note text,
  updated timestamptz not null default now());
create unique index if not exists reports_once on reports (uid, coalesce(session, ''), coalesce(mistake, 0));
"""
accounts.more_schema.append(SCHEMA)
# session: the app's recitation and word ("<recitation>:<word>"); mistake: a saved mistake's id; audio: its file's name


def folder():
    return mistakes.DIR / "reports"


router = APIRouter()


@router.post("/v1/me/reports")
async def report(data: str = Form(...), audio: UploadFile | None = File(None),
                 uid: str = Depends(accounts.needs("voice_session", always=True))):
    sound = await audio.read(MAX_AUDIO + 1) if audio is not None else None
    return await asyncio.to_thread(keep, uid, data, sound)  # the database and the file in a thread


def keep(uid, data, sound):
    """One report, checked, kept once, with its sound (or the saved mistake's clip)."""
    try:
        d = json.loads(data)
        word, reason = int(d["word"]), str(d["reason"])
        mistake = int(d["mistake"]) if d.get("mistake") else None
        audio_of = int(d["audio_of"]) if d.get("audio_of") else None
    except (ValueError, KeyError, TypeError, OverflowError):
        raise HTTPException(422, "data: word and reason")
    if not isinstance(d, dict) or not 0 <= word < 1_000_000 or any(
            x is not None and not 0 < x < 1 << 62 for x in (mistake, audio_of)):
        raise HTTPException(422, "data: word and reason")
    if reason not in REASONS:
        raise HTTPException(422, f"reason: one of {', '.join(REASONS)}")
    session = str(d["session"])[:80] if d.get("session") else None
    if not session and not mistake:
        raise HTTPException(422, "session or mistake")
    details = d.get("details") or {}
    try:
        too_big = not isinstance(details, (dict, list)) or len(json.dumps(details, allow_nan=False)) > MAX_DETAILS
    except ValueError:  # a number JSON has no word for
        too_big = True
    if too_big:
        raise HTTPException(422, "details: too big")
    if "\x00" in data or "\\u0000" in data:  # a character the database cannot keep
        raise HTTPException(422, "data: word and reason")
    conf = d.get("conf") if isinstance(d.get("conf"), int) and 0 <= d.get("conf") <= 100 else None
    if sound is not None and len(sound) > MAX_AUDIO:
        raise HTTPException(413, "too long")
    if sound:
        try:
            wav_pcm(sound)  # a 16 kHz mono 16-bit WAV, as the app makes them: never anything else to keep
        except ValueError as e:
            raise HTTPException(422, str(e))
    limits.need_room(folder())
    with accounts.pool.connection() as conn:
        if mistake:  # a saved mistake: its clip (the reader's own)
            if not conn.execute("select 1 from mistakes where id = %s and uid = %s", (mistake, uid)).fetchone():
                raise HTTPException(404, "no such mistake")
        shared = None  # another word of the same phrase reported before: its sound, kept once
        if audio_of and not sound and not mistake:
            row = conn.execute("select audio from reports where id = %s and uid = %s and audio is not null",
                               (audio_of, uid)).fetchone()
            if not row or not (folder() / row[0]).exists():
                raise HTTPException(409, "audio_of: no such sound")
            shared = row[0]
        if conn.execute("select count(*) from reports where uid = %s and at > now() - interval '1 day'",
                        (uid,)).fetchone()[0] >= PER_DAY:
            raise HTTPException(429, "enough reports for today")
        rid = conn.execute(
            """insert into reports (uid, riwayah, word, verdict, kind, expected, heard, conf, details, reason, note, session,
               mistake) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               on conflict (uid, coalesce(session, ''), coalesce(mistake, 0)) do nothing returning id""",
            (uid, str(d.get("riwayah") or "warsh")[:20], word, _s(d.get("verdict")), _s(d.get("kind")),
             _s(d.get("expected")), _s(d.get("heard")), conf, Jsonb(details), reason, _s(d.get("note"), 1000), session,
             mistake)).fetchone()
        if rid is None:
            return {"reported": True, "again": True}  # this word was reported already
        rid = rid[0]
        name = shared
        f = folder()
        f.mkdir(parents=True, exist_ok=True)
        if not name and sound:
            name = f"{rid}.wav"
            (f / name).write_bytes(sound)
        elif not name and mistake and (mistakes.DIR / uid / f"{mistake}.flac").exists():
            name = f"{rid}.flac"
            shutil.copyfile(mistakes.DIR / uid / f"{mistake}.flac", f / name)
        if name:
            conn.execute("update reports set audio = %s where id = %s", (name, rid))
    return {"reported": True, "id": rid, "audio": name is not None}


def _s(v, n=200):
    return None if v is None else str(v)[:n]


@router.get("/v1/staff/reports", dependencies=[Depends(staff)])
def staff_reports(status: str = "", before: int = 0):
    with accounts.pool.connection() as conn:
        rows = conn.execute(
            """select r.id, r.at, r.uid, x.email, x.name, r.riwayah, r.word, r.verdict, r.kind, r.expected, r.heard, r.conf,
               r.details, r.reason, r.note, r.session, r.mistake, r.audio, r.status, r.staff_note
               from reports r left join readers x on x.uid = r.uid
               where (%s = '' or r.status = %s) and (%s = 0 or r.id < %s) order by r.id desc limit 100""",
            (status, status, before, before)).fetchall()
        counts = dict(conn.execute("select status, count(*) from reports group by status").fetchall())
    keys = ("id", "at", "uid", "email", "name", "riwayah", "word", "verdict", "kind", "expected", "heard", "conf",
            "details", "reason", "note", "session", "mistake", "audio", "status", "staff_note")
    return {"reports": [{**dict(zip(keys, r)), "at": iso(r[1]), "audio": bool(r[17])} for r in rows],
            "counts": counts, "more": len(rows) == 100}


@router.get("/v1/staff/reports/{rid}/audio", dependencies=[Depends(staff)])
def staff_report_audio(rid: int):
    with accounts.pool.connection() as conn:
        row = conn.execute("select audio from reports where id = %s", (rid,)).fetchone()
    if not row or not row[0] or not (folder() / row[0]).exists():
        raise HTTPException(404)
    return FileResponse(folder() / row[0], media_type="audio/flac" if row[0].endswith(".flac") else "audio/wav")


class Review(BaseModel):
    status: str
    note: str = ""


@router.post("/v1/staff/reports/{rid}", dependencies=[Depends(staff)])
def staff_review(rid: int, body: Review):
    if body.status not in ("new", "seen", "fixed", "dismissed"):
        raise HTTPException(422, "status")
    with accounts.pool.connection() as conn:
        if not conn.execute("update reports set status = %s, staff_note = %s, updated = now() where id = %s",
                            (body.status, body.note[:1000] or None, rid)).rowcount:
            raise HTTPException(404)
    return {"ok": True}


def forget(conn, uid, keep_recordings):
    """Deleting an account: its reports stay for the team, linked to no one (their sound is the reader's: it goes; a
    sound kept for several of its reports, once)."""
    for (name,) in conn.execute("select audio from reports where uid = %s and audio is not null", (uid,)).fetchall():
        (folder() / name).unlink(missing_ok=True)
    conn.execute("update reports set uid = 'gone:' || md5(uid), audio = null where uid = %s", (uid,))


accounts.on_forget.append(forget)
