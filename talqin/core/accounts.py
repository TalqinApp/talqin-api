"""Each reader's progress, kept for their account: the app's recitations (its statistics), daily wird and memorization
plans; so it is there again on a new phone, and goes with the account. The reader is known by the Firebase ID token
of their Google sign-in in the app, checked against Google's public keys: it gives their account's id (uid), and
nothing else about them is kept (no name, no email).

  POST   /v1/me/sessions           recitations (the app's activity.dart lines), each kept once (by its id)
  GET    /v1/me/sessions?after=N   the recitations kept after N (from another phone), and the N to ask from next time
  GET    /v1/me/docs/{kind}        a document (kind: plans, wird) and its version (0: none yet)
  PUT    /v1/me/docs/{kind}        its next version, only over the version the app read (else 409 with the newer one)
  GET    /v1/me                    what is kept: how many recitations, which documents
  DELETE /v1/me                    everything kept for the account

Settings: TALQIN_DATABASE (PostgreSQL, like postgresql://talqin:password@db/talqin), FIREBASE_PROJECT (talqin-signin).
Without TALQIN_DATABASE these answer 503, and the rest of the API works as before.

On the server:  python -m talqin.core.accounts report        readers, and recitations of the last days
                python -m talqin.core.accounts delete <uid>  a deletion asked for by email (the uid: Firebase console)
"""
import json
import os
import sys
import time

import jwt
from fastapi import APIRouter, Depends, Header, HTTPException
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from pydantic import BaseModel

DATABASE = os.environ.get("TALQIN_DATABASE", "")
PROJECT = os.environ.get("FIREBASE_PROJECT", "talqin-signin")
GOOGLE_KEYS = "https://www.googleapis.com/service_accounts/v1/jwk/securetoken@system.gserviceaccount.com"
KINDS = {"plans", "wird"}
MAX_SESSIONS = 1000  # in one request
MAX_DOC = 2_000_000  # bytes of a document's JSON

SCHEMA = """
create table if not exists readers (
  uid text primary key,
  created timestamptz not null default now(),
  seen timestamptz not null default now());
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
"""

pool = None
_keys = jwt.PyJWKClient(GOOGLE_KEYS, cache_keys=True, lifespan=3600)  # Google's keys, fetched again each hour


def open_db():
    """At the server's start: the database, its tables made if new (nothing when TALQIN_DATABASE is not set)."""
    global pool
    if not DATABASE or pool is not None:
        return
    pool = ConnectionPool(DATABASE, min_size=1, max_size=8, open=True)
    with pool.connection() as conn:
        conn.execute(SCHEMA)


def close_db():
    global pool
    if pool is not None:
        pool.close()
        pool = None


def signing_key(token):
    """The public key the token says it was signed with (Google's, by its kid)."""
    return _keys.get_signing_key_from_jwt(token).key


def uid_of(token):
    """The account id in a Firebase ID token for this project; ValueError when it is not one (or no longer valid)."""
    try:
        claims = jwt.decode(token, signing_key(token), algorithms=["RS256"], audience=PROJECT,
                            issuer=f"https://securetoken.google.com/{PROJECT}", leeway=60,
                            options={"require": ["exp", "iat", "sub"]})
    except Exception as e:  # expired, wrong project, not signed by Google, not a token at all
        raise ValueError(str(e)) from e
    if not claims["sub"] or claims.get("auth_time", 0) > time.time() + 60:
        raise ValueError("no account in the token")
    return claims["sub"]


def reader(authorization: str = Header(default="")):
    """The signed-in reader's uid (Authorization: Bearer <Firebase ID token>), noted as seen."""
    if pool is None:
        raise HTTPException(503, "accounts are not kept on this server")
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "sign in first")
    try:
        uid = uid_of(authorization[7:])
    except ValueError:
        raise HTTPException(401, "the sign-in is not valid (sign in again)")
    with pool.connection() as conn:
        conn.execute("insert into readers (uid) values (%s) on conflict (uid) do update set seen = now()", (uid,))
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
        rows.append((uid, sid, Jsonb(s)))
    with pool.connection() as conn, conn.cursor() as cur:
        cur.executemany("insert into sessions (uid, id, data) values (%s, %s, %s) on conflict (uid, id) do nothing", rows)
    return {"saved": len(rows)}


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
    if len(json.dumps(body.data)) > MAX_DOC:
        raise HTTPException(413, "too big")
    with pool.connection() as conn:
        row = conn.execute("select version, data from docs where uid = %s and kind = %s for update",
                           (uid, kind)).fetchone()
        now = row[0] if row else 0
        if now != body.version:  # changed meanwhile (another phone): the app merges the newer one and sends again
            raise HTTPException(409, {"version": now, "data": row[1] if row else None})
        conn.execute("""insert into docs (uid, kind, version, data) values (%s, %s, %s, %s)
                        on conflict (uid, kind) do update set version = excluded.version, data = excluded.data,
                        updated = now()""", (uid, kind, now + 1, Jsonb(body.data)))
    return {"version": now + 1}


@router.get("")
def me(uid: str = Depends(reader)):
    with pool.connection() as conn:
        n = conn.execute("select count(*) from sessions where uid = %s", (uid,)).fetchone()[0]
        kinds = [k for (k,) in conn.execute("select kind from docs where uid = %s order by kind", (uid,))]
    return {"sessions": n, "docs": kinds}


@router.delete("")
def forget(uid: str = Depends(reader)):
    with pool.connection() as conn:
        conn.execute("delete from readers where uid = %s", (uid,))  # its recitations and documents with it
    return {"deleted": True}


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
    elif sys.argv[1:2] == ["delete"] and len(sys.argv) == 3:
        open_db()
        with pool.connection() as conn:
            gone = conn.execute("delete from readers where uid = %s", (sys.argv[2],)).rowcount
        print("deleted" if gone else "no such reader")
    else:
        print(__doc__)
