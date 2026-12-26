"""Each reader's progress, kept for their account: the app's recitations (its statistics), daily wird and memorization
plans; so it is there again on a new phone, and goes with the account. The reader is known by the Firebase ID token
of their sign-in in the app (Google, or an email and a password), checked against Google's public keys: it
gives their account's id (uid), name and email. The name and email are kept so the staff can see who the readers are
(the dashboard reads them from the feed, recordings.py). An email-and-password account gets in once its email is
confirmed, at a known provider, and no other account has the same mailbox (email_rules.py): else 403 with why
("email-provider", "email-verify", "email-taken").

  POST   /v1/me/sessions           recitations (the app's activity.dart lines), each kept once (by its id)
  GET    /v1/me/sessions?after=N   the recitations kept after N (from another phone), and the N to ask from next time
  GET    /v1/me/docs/{kind}        a document (kind: plans, wird, bookmarks, reader: their choices to share and publish
                                   their recitations, and what they said about themselves) and its version (0: none yet)
  PUT    /v1/me/docs/{kind}        its next version, only over the version the app read (else 409 with the newer one)
  GET    /v1/me                    what is kept: how many recitations, which documents
  .../v1/me/device                 for the apps from when an account was open on one phone and one browser at a time
                                   (1.4.0 and before): always theirs
  DELETE /v1/me?recordings=keep    everything kept for the account; its shared recordings too, unless "keep" (then
                                   they stay for training, linked to no one)

An account may be open on any number of devices at once: each copies the others' progress here.

Settings: TALQIN_DATABASE (PostgreSQL, like postgresql://talqin:password@db/talqin), FIREBASE_PROJECT (talqin-signin).
Without TALQIN_DATABASE these answer 503, and the rest of the API works as before.

On the server:  python -m talqin.core.accounts report        readers, and recitations of the last days
                python -m talqin.core.accounts delete <uid> [--keep-recordings]
                                                             a deletion asked for by email (the uid: Firebase console)
"""
import json
import os
import re
import sys
import time

import jwt
from fastapi import APIRouter, Depends, Header, HTTPException

from . import email_rules, limits
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from pydantic import BaseModel

DATABASE = os.environ.get("TALQIN_DATABASE", "")
PROJECT = os.environ.get("FIREBASE_PROJECT", "talqin-signin")
GOOGLE_KEYS = "https://www.googleapis.com/service_accounts/v1/jwk/securetoken@system.gserviceaccount.com"
KINDS = {"plans", "wird", "bookmarks", "reader", "challenges"}
MAX_SESSIONS = 1000  # in one request
MAX_SESSION = 8192  # bytes of one recitation's JSON (the biggest kept: 648)
MAX_KEPT = 50_000  # recitations kept for one reader (10 a day for 13 years)
DISK = os.environ.get("RECORDINGS_DIR", "/data/recordings")  # on the same disk as the database
MAX_DOC = 2_000_000  # bytes of a document's JSON
MAX_DOCS = {"reader": 4096, "challenges": 300_000}  # ...smaller for these (a few choices; the games' records)
UID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")  # an account id (Firebase's: 28 letters and digits); it names folders

SCHEMA = """
create table if not exists readers (
  uid text primary key,
  created timestamptz not null default now(),
  seen timestamptz not null default now());
alter table readers add column if not exists email text;
alter table readers add column if not exists name text;
-- the mailbox (email_rules.email_key): an email-and-password account only where no other reader has it
alter table readers add column if not exists email_key text;
create index if not exists readers_email_key on readers (email_key);
-- what changed, in order, for the dashboard (recordings.py: GET /v1/staff/feed): reader, reader_gone, recording,
-- recording_gone
create table if not exists feed (
  seq bigserial primary key,
  at timestamptz not null default clock_timestamp(),
  kind text not null,
  ref text not null,
  data jsonb);
create index if not exists feed_ref on feed (ref);  -- what it told of a reader or a recording, forgotten with them
create table if not exists sessions (
  seq bigserial primary key,
  uid text not null references readers on delete cascade,
  id text not null,
  data jsonb not null,
  unique (uid, id));
create index if not exists sessions_uid_seq on sessions (uid, seq);
create table if not exists docs (
  uid text not null references readers on delete cascade,
  kind text not null,
  version integer not null,
  data jsonb not null,
  updated timestamptz not null default now(),
  primary key (uid, kind));
-- deleted accounts: a token made before the deletion no longer counts (it stays valid up to an hour, and the app's
-- last requests with it would make the reader again, an account no one can sign in to)
create table if not exists readers_gone (
  uid text primary key,
  at timestamptz not null default now());
drop table if exists reader_devices;  -- from when an account was open on one phone and one browser at a time
"""

pool = None
more_schema = []  # other modules' tables (recordings.py), made at the start too
on_forget = []  # f(conn, uid, keep_recordings): other modules' part of deleting an account (recordings.py)
_keys = jwt.PyJWKClient(GOOGLE_KEYS, cache_keys=True, lifespan=3600)  # Google's keys, fetched again each hour


def open_db():
    """At the server's start: the database, its tables made if new (nothing when TALQIN_DATABASE is not set)."""
    global pool
    if not DATABASE or pool is not None:
        return
    pool = ConnectionPool(DATABASE, min_size=1, max_size=8, open=True)
    with pool.connection() as conn:
        for schema in [SCHEMA, *more_schema]:
            conn.execute(schema)
        # accounts deleted before the feed forgot them too (forget_in_feed): once
        for (uid,) in conn.execute("""select g.uid from readers_gone g where not exists (select 1 from readers r where r.uid = g.uid)
                                      and exists (select 1 from feed f where f.kind = 'reader' and f.ref = g.uid
                                                  and f.data is not null)""").fetchall():
            forget_in_feed(conn, uid)
        for uid, email in conn.execute("select uid, email from readers where email_key is null and email is not null").fetchall():
            conn.execute("update readers set email_key = %s where uid = %s", (email_rules.email_key(email), uid))


def close_db():
    global pool
    if pool is not None:
        pool.close()
        pool = None


def log(conn, kind, ref, data=None):
    """A change, for the dashboard's feed. One writer at a time until its commit, so the feed's numbers come in the
    order the changes are committed (the dashboard reads after the last number it has, and must not miss one)."""
    conn.execute("select pg_advisory_xact_lock(7172)")
    conn.execute("insert into feed (kind, ref, data) values (%s, %s, %s)", (kind, ref, None if data is None else Jsonb(data)))


def signing_key(token):
    """The public key the token says it was signed with (Google's, by its kid)."""
    return _keys.get_signing_key_from_jwt(token).key


def claims_of(token):
    """What a Firebase ID token for this project says (sub: the account id; name, email: from Google); ValueError
    when it is not one (or no longer valid)."""
    try:
        claims = jwt.decode(token, signing_key(token), algorithms=["RS256"], audience=PROJECT,
                            issuer=f"https://securetoken.google.com/{PROJECT}", leeway=60,
                            options={"require": ["exp", "iat", "sub"]})
    except Exception as e:  # expired, wrong project, not signed by Google, not a token at all
        raise ValueError(str(e)) from e
    if not isinstance(claims["sub"], str) or not UID.match(claims["sub"]) or claims.get("auth_time", 0) > time.time() + 60:
        raise ValueError("no account in the token")
    return claims


class Refused(ValueError):
    """A valid sign-in Talqin does not take (yet): an email-and-password account with a reason (email_rules.py), or
    whose mailbox another reader has ("email-taken")."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def reader(authorization: str = Header(default="")):
    """The signed-in reader's uid (Authorization: Bearer <Firebase ID token>), noted as seen."""
    if pool is None:
        raise HTTPException(503, "accounts are not kept on this server")
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "sign in first")
    try:
        claims = claims_of(authorization[7:])
    except ValueError:
        raise HTTPException(401, "the sign-in is not valid (sign in again)")
    try:
        return seen(claims)
    except Refused as e:
        raise HTTPException(403, e.code)
    except ValueError:
        raise HTTPException(401, "the sign-in is not valid (sign in again)")


def seen(claims):
    """The reader came (a token's claims): noted, and the dashboard told when they are new or their name or email
    changed. Their uid; ValueError when the account was deleted after this token was made (a token made after it
    means the Google account is still there, signed in: the reader is kept anew, from nothing); Refused for an
    email-and-password account Talqin does not take (yet)."""
    uid, email, name = claims["sub"], claims.get("email"), claims.get("name")
    why = email_rules.refusal(claims)
    if why:
        raise Refused(why)
    key = email_rules.email_key(email) if isinstance(email, str) else None
    with pool.connection() as conn:
        if conn.execute("select email, name from readers where uid = %s", (uid,)).fetchone() == (email, name):
            conn.execute("update readers set seen = now() where uid = %s", (uid,))
        else:  # new, or a new name or email: the dashboard hears of it
            gone = conn.execute("select extract(epoch from at)::float8 from readers_gone where uid = %s", (uid,)).fetchone()
            issued = claims.get("iat")
            if gone and (not isinstance(issued, (int, float)) or issued <= gone[0]):
                raise ValueError("the account was deleted")
            if email_rules.with_password(claims):
                # one account per mailbox (written another way: another account for the same person); one new reader
                # at a time, so that two at once cannot both get in
                conn.execute("select pg_advisory_xact_lock(7172)")
                if conn.execute("select 1 from readers where email_key = %s and uid <> %s limit 1", (key, uid)).fetchone():
                    raise Refused("email-taken")
            conn.execute("""insert into readers (uid, email, name, email_key) values (%s, %s, %s, %s) on conflict (uid)
                            do update set email = excluded.email, name = excluded.name, email_key = excluded.email_key,
                            seen = now()""", (uid, email, name, key))
            log(conn, "reader", uid, {"email": email, "name": name})
    return uid


class Sessions(BaseModel):
    sessions: list[dict]


class Doc(BaseModel):
    version: int
    data: dict


router = APIRouter(prefix="/v1/me")


@router.post("/sessions")
def add_sessions(body: Sessions, uid: str = Depends(reader)):
    if len(body.sessions) > MAX_SESSIONS:
        raise HTTPException(413, f"at most {MAX_SESSIONS} at a time")
    rows = []
    for s in body.sessions:
        sid = s.get("id")
        if not isinstance(sid, str) or not 0 < len(sid) <= 64:
            raise HTTPException(422, "a recitation without its id")
        if len(json.dumps(s)) > MAX_SESSION:
            raise HTTPException(422, "a recitation too big")
        rows.append((uid, sid, Jsonb(s)))
    limits.need_room(DISK)  # the disk nearly full: the database must never be the one to fill it
    with pool.connection() as conn, conn.cursor() as cur:
        # one upload of a reader's at a time, until its commit: the numbers a sync reads after (get_sessions) come in
        # the order they are committed, so a sync never goes past one committed later with a smaller number
        cur.execute("select pg_advisory_xact_lock(hashtext('sessions:' || %s))", (uid,))
        have = {i for (i,) in cur.execute("select id from sessions where uid = %s and id = any(%s)",
                                          (uid, [r[1] for r in rows]))}
        new = list({r[1]: r for r in rows if r[1] not in have}.values())  # sent again (an answer lost): not counted
        if new and cur.execute("select count(*) from sessions where uid = %s", (uid,)).fetchone()[0] + len(new) > MAX_KEPT:
            raise HTTPException(413, "too many recitations kept")
        cur.executemany("insert into sessions (uid, id, data) values (%s, %s, %s) on conflict (uid, id) do nothing", new)
    return {"saved": len(new)}


@router.get("/sessions")
def get_sessions(after: int = 0, uid: str = Depends(reader)):
    with pool.connection() as conn:
        rows = conn.execute("select seq, data from sessions where uid = %s and seq > %s order by seq limit %s",
                            (uid, after, MAX_SESSIONS)).fetchall()
    return {"sessions": [d for _, d in rows], "after": rows[-1][0] if rows else after, "more": len(rows) == MAX_SESSIONS}


@router.get("/docs/{kind}")
def get_doc(kind: str, uid: str = Depends(reader)):
    if kind not in KINDS:
        raise HTTPException(404)
    with pool.connection() as conn:
        row = conn.execute("select version, data from docs where uid = %s and kind = %s", (uid, kind)).fetchone()
    return {"version": row[0], "data": row[1]} if row else {"version": 0, "data": None}


@router.put("/docs/{kind}")
def put_doc(kind: str, body: Doc, uid: str = Depends(reader)):
    if kind not in KINDS:
        raise HTTPException(404)
    if len(json.dumps(body.data)) > MAX_DOCS.get(kind, MAX_DOC):
        raise HTTPException(413, "too big")
    with pool.connection() as conn:
        # written only over the version the app read: two phones saving at once (even the first time), one of them
        # is told what the other wrote
        if body.version == 0:
            done = conn.execute("""insert into docs (uid, kind, version, data) values (%s, %s, 1, %s)
                                   on conflict (uid, kind) do nothing returning version""",
                                (uid, kind, Jsonb(body.data))).fetchone()
        else:
            done = conn.execute("""update docs set version = version + 1, data = %s, updated = now()
                                   where uid = %s and kind = %s and version = %s returning version""",
                                (Jsonb(body.data), uid, kind, body.version)).fetchone()
        if done is not None:
            return {"version": done[0]}
        # changed meanwhile (another phone): the app merges the newer one and sends again
        row = conn.execute("select version, data from docs where uid = %s and kind = %s", (uid, kind)).fetchone()
    raise HTTPException(409, {"version": row[0] if row else 0, "data": row[1] if row else None})


@router.get("/device")
@router.post("/device")
def device(uid: str = Depends(reader), x_talqin_platform: str = Header(default="")):
    """For the apps from when an account was open on one phone and one browser at a time: this device's, always (they ask
    the reader nothing then, and sign no one out)."""
    return {"slot": "web" if x_talqin_platform == "web" else "phone", "mine": True, "other": False}


@router.delete("/device")
def leave_device(uid: str = Depends(reader)):
    return {"left": True}


@router.get("")
def me(uid: str = Depends(reader)):
    with pool.connection() as conn:
        n = conn.execute("select count(*) from sessions where uid = %s", (uid,)).fetchone()[0]
        kinds = [k for (k,) in conn.execute("select kind from docs where uid = %s order by kind", (uid,))]
    return {"sessions": n, "docs": kinds}


@router.delete("")
def forget(recordings: str = "delete", uid: str = Depends(reader)):
    delete_reader(uid, keep_recordings=recordings == "keep")
    return {"deleted": True}


def delete_reader(uid, keep_recordings=False):
    """The account and all kept for it (its recitations and documents go with it); its recordings too, or only
    unlinked from it (keep_recordings). False when there was no such reader."""
    with pool.connection() as conn:
        for f in on_forget:
            f(conn, uid, keep_recordings)
        gone = conn.execute("delete from readers where uid = %s", (uid,)).rowcount
        conn.execute("insert into readers_gone (uid) values (%s) on conflict (uid) do update set at = now()", (uid,))
        forget_in_feed(conn, uid)
        if gone:
            log(conn, "reader_gone", uid)
    return bool(gone)


def forget_in_feed(conn, uid):
    """A deleted account in what the feed told before: its email and name go, and its recordings' events say no more
    whose they were (those deleted: nothing more at all). Their deletions stay, for the copies made from the feed."""
    conn.execute("select pg_advisory_xact_lock(7172)")
    conn.execute("update feed set data = null where kind = 'reader' and ref = %s and data is not null", (uid,))
    if conn.execute("select to_regclass('recordings')").fetchone()[0] is None:
        return  # (a server without recordings: only the tests)
    conn.execute("""update feed f set data = case when exists (select 1 from recordings r where r.id = f.ref)
                                           then data - 'uid' - 'device' end
                    where kind = 'recording' and data->>'uid' = %s""", (uid,))


def report():
    open_db()
    with pool.connection() as conn:
        readers, week, month = conn.execute("""select count(*), count(*) filter (where seen > now() - interval '7 days'),
                                               count(*) filter (where seen > now() - interval '30 days') from readers""").fetchone()
        print(f"readers: {readers} ({week} seen in the last 7 days, {month} in the last 30)")
        for day, n, people, minutes in conn.execute(
                """select data->>'day' as day, count(*), count(distinct uid), round(sum((data->>'s')::numeric) / 60)
                   from sessions group by day order by day desc limit 14"""):
            print(f"  {day}: {n} recitations by {people} readers, {minutes} minutes")


if __name__ == "__main__":
    if sys.argv[1:2] == ["report"]:
        report()
    elif sys.argv[1:2] == ["delete"] and len(sys.argv) in (3, 4) and sys.argv[3:] in ([], ["--keep-recordings"]):
        from . import recordings  # noqa: F401 (its part of the deletion)
        open_db()
        print("deleted" if delete_reader(sys.argv[2], keep_recordings=len(sys.argv) == 4) else "no such reader")
    else:
        print(__doc__)
