"""The staff's tools for the readers' mistake checking (the dashboard, by its key; or on the server, below): more minutes
a day for a reader, or no limit, until a date, and what they use. Every action is logged (who, when, what).

  GET    /v1/staff/readers?q=...           readers by email or name (at most 50), with what they used today
  GET    /v1/staff/readers/{uid}/use       today, what the staff added, the last two weeks, the log
  PUT    /v1/staff/readers/{uid}/quota     {extra_minutes_day, unlimited, until, note}
  DELETE /v1/staff/readers/{uid}/quota

Each request may say who does it: X-Staff-User (the dashboard's login).

On the server:  python -m talqin.core.staff show <email or uid>
                python -m talqin.core.staff more <email or uid> <extra minutes a day> [days]
                python -m talqin.core.staff unlimited <email or uid> [days]
                python -m talqin.core.staff usual <email or uid>
"""
import json
import sys
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Header, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from . import accounts
from .plans import iso, now, use_of
from .recordings import staff

router = APIRouter(prefix="/v1/staff", dependencies=[Depends(staff)])


def by(x_staff_user: str = Header(default="")):
    return x_staff_user[:80] or "staff"


def log(conn, who, uid, action, details=None):
    conn.execute("insert into staff_log (by_staff, uid, action, details) values (%s, %s, %s, %s)",
                 (who, uid, action, None if details is None else Jsonb(details)))


class Quota(BaseModel):
    extra_minutes_day: float = 0
    unlimited: bool = False
    until: datetime | None = None
    note: str = ""


def reader_row(conn, uid):
    row = conn.execute("select uid, email, name, created, seen from readers where uid = %s", (uid,)).fetchone()
    if row is None:
        raise HTTPException(404, "no such reader")
    return row


def find(conn, who):
    """A reader by uid, or by email: the account seen last, when several had it (one deleted and made again by
    Google, a new uid); the others are said (on the server's screen)."""
    rows = conn.execute("""select uid, seen from readers where uid = %s or lower(email) = lower(%s)
                           order by uid = %s desc, seen desc""", (who, who, who)).fetchall()
    if not rows:
        raise HTTPException(404, f"no reader {who!r}")
    if len(rows) > 1 and rows[0][0] != who:
        print(f"{len(rows)} accounts with {who}: {rows[0][0]} (seen {iso(rows[0][1])}), not "
              + ", ".join(f"{u} (seen {iso(s)})" for u, s in rows[1:]), file=sys.stderr)
    return rows[0][0]


@router.get("/readers")
def search(q: str = ""):
    q = q.strip()
    with accounts.pool.connection() as conn:
        rows = conn.execute("""select uid, email, name, seen from readers where %s = '' or email ilike %s or name ilike %s
                               or uid = %s order by seen desc limit 50""", (q, f"%{q}%", f"%{q}%", q)).fetchall()
        return {"readers": [{"uid": u, "email": e, "name": n, "seen": iso(s),
                             "minutes_today": round(use_of(conn, u).seconds / 60, 1)} for u, e, n, s in rows]}


def details(conn, uid):
    u, email, name, created, seen = reader_row(conn, uid)
    use = use_of(conn, uid).json()
    quota = conn.execute("select extra_minutes_day, unlimited, until, note, by_staff, updated from quota where uid = %s",
                         (uid,)).fetchone()
    days = conn.execute("select day, words, seconds from usage where uid = %s and day > %s order by day desc",
                        (uid, (now() - timedelta(days=14)).date())).fetchall()
    logged = conn.execute("select at, by_staff, action, details from staff_log where uid = %s order by id desc limit 50",
                          (uid,)).fetchall()
    return {
        "reader": {"uid": u, "email": email, "name": name, "created": iso(created), "seen": iso(seen)},
        "today": {"limit": use["limits"]["minutes_day"], "used": use["used"]["minutes_today"],
                  "left": use["left"]["minutes"], "resets": use["resets"]},
        "quota": None if quota is None else {
            "extra_minutes_day": quota[0], "unlimited": quota[1], "until": iso(quota[2]), "note": quota[3],
            "by": quota[4], "updated": iso(quota[5])},
        "usage": [{"day": d.isoformat(), "words": w, "minutes": round(s / 60, 1)} for d, w, s in days],
        "log": [{"at": iso(a), "by": b, "action": act, "details": d} for a, b, act, d in logged],
    }


@router.get("/readers/{uid}/use")
def reader_use(uid: str):
    with accounts.pool.connection() as conn:
        return details(conn, uid)


def set_quota(conn, uid, q: Quota, who):
    conn.execute("""insert into quota (uid, extra_minutes_day, unlimited, until, note, by_staff, updated)
                    values (%s, %s, %s, %s, %s, %s, now()) on conflict (uid) do update set
                    extra_minutes_day = excluded.extra_minutes_day, unlimited = excluded.unlimited,
                    until = excluded.until, note = excluded.note, by_staff = excluded.by_staff, updated = now()""",
                 (uid, min(1440.0, max(0.0, q.extra_minutes_day)), q.unlimited, q.until, q.note[:500], who))
    log(conn, who, uid, "quota", {**q.model_dump(mode="json")})


def remove_quota(conn, uid, who):
    if conn.execute("delete from quota where uid = %s", (uid,)).rowcount:
        log(conn, who, uid, "quota-removed")


@router.put("/readers/{uid}/quota")
def put_quota(uid: str, q: Quota, who: str = Depends(by)):
    with accounts.pool.connection() as conn:
        reader_row(conn, uid)
        set_quota(conn, uid, q, who)
        return details(conn, uid)


@router.delete("/readers/{uid}/quota")
def delete_quota(uid: str, who: str = Depends(by)):
    with accounts.pool.connection() as conn:
        remove_quota(conn, uid, who)
        return details(conn, uid)


# --- on the server (python -m talqin.core.staff ...) ----------------------------------------------------------------

def _cli(args):
    accounts.open_db()
    who = "server"
    with accounts.pool.connection() as conn:
        cmd = args[0] if args else ""
        if cmd == "show" and len(args) == 2:
            print(json.dumps(details(conn, find(conn, args[1])), ensure_ascii=False, indent=1))
        elif cmd == "more" and len(args) in (3, 4):
            until = now() + timedelta(days=int(args[3])) if len(args) == 4 else None
            set_quota(conn, find(conn, args[1]), Quota(extra_minutes_day=float(args[2]), until=until), who)
            print("more minutes set")
        elif cmd == "unlimited" and len(args) in (2, 3):
            until = now() + timedelta(days=int(args[2])) if len(args) == 3 else None
            set_quota(conn, find(conn, args[1]), Quota(unlimited=True, until=until), who)
            print("no limit")
        elif cmd == "usual" and len(args) == 2:
            remove_quota(conn, find(conn, args[1]), who)
            print("the usual minutes")
        else:
            print(__doc__)


if __name__ == "__main__":
    try:
        _cli(sys.argv[1:])
    except HTTPException as e:
        sys.exit(f"no: {e.detail}")
