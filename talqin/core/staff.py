"""The staff's tools for the readers' plans (the dashboard, by its key; or on the server, below): give a plan for a
time, end one, add quota (more words a day or hours a week, or no limit, until a date), let a reader try again, and
see it all. Every action is logged (who, when, what), and shown with the reader's plan.

  GET    /v1/staff/readers?q=...                 readers by email or name (at most 50), with their plan now
  GET    /v1/staff/readers/{uid}/plan            the plan now, every plan given or paid, the quota, the trial, the
                                                 last two weeks' use, the log
  POST   /v1/staff/readers/{uid}/grants          give a plan: {plan, days | ends, starts?, note}
  DELETE /v1/staff/grants/{id}?paid=yes          end a plan now (one that was paid: only with paid=yes)
  PUT    /v1/staff/readers/{uid}/quota           {extra_words_day, extra_hours_week, unlimited, until, note}
  DELETE /v1/staff/readers/{uid}/quota
  POST   /v1/staff/readers/{uid}/trial/reset     the trial again (from the next checking recitation)
  GET    /v1/staff/plans                         the readers with a plan running now
  GET    /v1/staff/launch                        the launch: open or ended (when, by whom), its gifts, the text the
                                                 apps show once it is over
  PUT    /v1/staff/launch                        {open?, title_ar?, title_en?, message_ar?, message_en?}: open false
                                                 ends it (no new gifts, every gift ended now); true opens it again (the
                                                 gifts it ended come back); a text "" is the default one

Each request may say who does it: X-Staff-User (the dashboard's login).

On the server:  python -m talqin.core.staff show <email or uid>
                python -m talqin.core.staff give <email or uid> <basic|medium|pro> <days> [note]
                python -m talqin.core.staff end <grant id> [--paid]
                python -m talqin.core.staff quota <email or uid> <extra words a day> <extra hours a week> [days]
                python -m talqin.core.staff unlimited <email or uid> [days]
                python -m talqin.core.staff trial <email or uid>
                python -m talqin.core.staff plans
                python -m talqin.core.staff launch [on|off]
"""
import json
import sys
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Header, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from . import accounts, plans
from .plans import DZ, LAUNCH_END_TEXT, ORDER, PAID, iso, launch_json, launch_state, now, plan_of
from .recordings import staff

router = APIRouter(prefix="/v1/staff", dependencies=[Depends(staff)])


def by(x_staff_user: str = Header(default="")):
    return x_staff_user[:80] or "staff"


def log(conn, who, uid, action, details=None):
    conn.execute("insert into staff_log (by_staff, uid, action, details) values (%s, %s, %s, %s)",
                 (who, uid, action, None if details is None else Jsonb(details)))


class Grant(BaseModel):
    plan: str
    days: int | None = None
    ends: datetime | None = None
    starts: datetime | None = None
    note: str = ""


class Launch(BaseModel):
    open: bool | None = None
    title_ar: str | None = None
    title_en: str | None = None
    message_ar: str | None = None
    message_en: str | None = None


class Quota(BaseModel):
    extra_words_day: int = 0
    extra_hours_week: float = 0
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
        return {"readers": [{"uid": u, "email": e, "name": n, "seen": iso(s), "plan": plan_of(conn, u).name}
                            for u, e, n, s in rows]}


def details(conn, uid):
    u, email, name, created, seen = reader_row(conn, uid)
    p = plan_of(conn, uid)
    grants = conn.execute("""select id, plan, starts, ends, ended, source, amount, note, by_staff, created
                             from plan_grants where uid = %s order by starts desc, id desc""", (uid,)).fetchall()
    quota = conn.execute("select extra_words_day, extra_hours_week, unlimited, until, note, by_staff, updated from quota "
                         "where uid = %s", (uid,)).fetchone()
    trial = conn.execute("select started from trials where uid = %s", (uid,)).fetchone()
    usage = conn.execute("select day, words, seconds from usage where uid = %s and day > %s order by day desc",
                         (uid, (now() - timedelta(days=14)).date())).fetchall()
    logged = conn.execute("select at, by_staff, action, details from staff_log where uid = %s order by id desc limit 50",
                          (uid,)).fetchall()
    return {
        "reader": {"uid": u, "email": email, "name": name, "created": iso(created), "seen": iso(seen)},
        "plan": p.json(),
        "grants": [{"id": i, "plan": pl, "starts": iso(s), "ends": iso(e), "ended": iso(ed), "source": src,
                    "amount": a, "note": nt, "by": b, "created": iso(c),
                    "running": s <= now() < min(e, ed or e)} for i, pl, s, e, ed, src, a, nt, b, c in grants],
        "quota": None if quota is None else {
            "extra_words_day": quota[0], "extra_hours_week": quota[1], "unlimited": quota[2], "until": iso(quota[3]),
            "note": quota[4], "by": quota[5], "updated": iso(quota[6])},
        "trial": None if trial is None else {"started": iso(trial[0])},
        "usage": [{"day": d.isoformat(), "words": w, "hours": round(s / 3600, 2)} for d, w, s in usage],
        "log": [{"at": iso(a), "by": b, "action": act, "details": d} for a, b, act, d in logged],
    }


@router.get("/readers/{uid}/plan")
def reader_plan(uid: str):
    with accounts.pool.connection() as conn:
        return details(conn, uid)


def give(conn, uid, g: Grant, who):
    if g.plan not in PAID:
        raise HTTPException(422, f"plan: one of {', '.join(PAID)}")
    starts = g.starts or now()
    ends = g.ends or (starts + timedelta(days=g.days) if g.days else None)
    if ends is None or ends <= starts:
        raise HTTPException(422, "days, or an end after the start")
    gid = conn.execute("""insert into plan_grants (uid, plan, starts, ends, source, note, by_staff)
                          values (%s, %s, %s, %s, 'staff', %s, %s) returning id""",
                       (uid, g.plan, starts, ends, g.note[:500], who)).fetchone()[0]
    log(conn, who, uid, "give", {"grant": gid, "plan": g.plan, "starts": iso(starts), "ends": iso(ends), "note": g.note})
    return gid


@router.post("/readers/{uid}/grants")
def give_plan(uid: str, g: Grant, who: str = Depends(by)):
    with accounts.pool.connection() as conn:
        reader_row(conn, uid)
        give(conn, uid, g, who)
        return details(conn, uid)


def end(conn, gid, paid, who):
    row = conn.execute("select uid, source, ended from plan_grants where id = %s", (gid,)).fetchone()
    if row is None:
        raise HTTPException(404, "no such plan")
    uid, source, ended = row
    if source == "chargily" and not paid:
        raise HTTPException(409, "a paid plan: say paid=yes to end it")
    if ended is None:
        conn.execute("update plan_grants set ended = now() where id = %s", (gid,))
        log(conn, who, uid, "end", {"grant": gid, "source": source})
    return uid


@router.delete("/grants/{gid}")
def end_plan(gid: int, paid: str = "", who: str = Depends(by)):
    with accounts.pool.connection() as conn:
        uid = end(conn, gid, paid == "yes", who)
        return details(conn, uid)


def set_quota(conn, uid, q: Quota, who):
    conn.execute("""insert into quota (uid, extra_words_day, extra_hours_week, unlimited, until, note, by_staff, updated)
                    values (%s, %s, %s, %s, %s, %s, %s, now()) on conflict (uid) do update set
                    extra_words_day = excluded.extra_words_day, extra_hours_week = excluded.extra_hours_week,
                    unlimited = excluded.unlimited, until = excluded.until, note = excluded.note,
                    by_staff = excluded.by_staff, updated = now()""",
                 (uid, max(0, q.extra_words_day), max(0.0, q.extra_hours_week), q.unlimited, q.until, q.note[:500], who))
    log(conn, who, uid, "quota", {**q.model_dump(mode="json")})


@router.put("/readers/{uid}/quota")
def put_quota(uid: str, q: Quota, who: str = Depends(by)):
    with accounts.pool.connection() as conn:
        reader_row(conn, uid)
        set_quota(conn, uid, q, who)
        return details(conn, uid)


@router.delete("/readers/{uid}/quota")
def delete_quota(uid: str, who: str = Depends(by)):
    with accounts.pool.connection() as conn:
        if conn.execute("delete from quota where uid = %s", (uid,)).rowcount:
            log(conn, who, uid, "quota-removed")
        return details(conn, uid)


def reset_trial(conn, uid, who):
    if conn.execute("delete from trials where uid = %s", (uid,)).rowcount:
        log(conn, who, uid, "trial-reset")


@router.post("/readers/{uid}/trial/reset")
def trial_reset(uid: str, who: str = Depends(by)):
    with accounts.pool.connection() as conn:
        reader_row(conn, uid)
        reset_trial(conn, uid, who)
        return details(conn, uid)


@router.get("/plans")
def running_plans():
    with accounts.pool.connection() as conn:
        rows = conn.execute("""select g.uid, r.email, r.name, g.plan, least(g.ended, g.ends) from plan_grants g
                               left join readers r on r.uid = g.uid
                               where g.starts <= now() and now() < least(g.ended, g.ends)""").fetchall()
    # each reader's best plan running, as plan_of says it, from the one query (with the launch's free plan the
    # readers are thousands: a plan_of each was five queries each, at every opening of the dashboard's page)
    best = {}
    for uid, email, name, plan, ends in rows:
        b = best.get(uid)
        if plan in ORDER and (b is None or ORDER[plan] > ORDER[b[3]] or (plan == b[3] and ends > b[4])):
            best[uid] = (uid, email, name, plan, ends)
    out = [{"uid": u, "email": e, "name": n, "plan": p, "ends": iso(t)} for u, e, n, p, t in best.values()]
    return {"readers": sorted(out, key=lambda r: (r["plan"], r["email"] or ""))}


def launch_details(conn):
    """The launch for the staff: as the apps hear it, as set (by whom, when), its gifts (running now; of those, the
    readers who keep another plan when it ends; ended with it), the texts (and the defaults), the log."""
    s = launch_state(conn)
    running, keep, ended_with = conn.execute("""
        with gifts as (select distinct uid from plan_grants where source = 'launch' and ended is null and starts <= now()
                       and now() < %s)
        select (select count(*) from gifts),
               (select count(*) from gifts g where exists (select 1 from plan_grants o where o.uid = g.uid
                  and o.source <> 'launch' and o.plan = any(%s) and o.starts <= now() and now() < least(o.ended, o.ends))),
               (select count(distinct uid) from plan_grants where source = 'launch' and ended = %s)""",
                                             (plans.LAUNCH_UNTIL, list(PAID), s["ended"])).fetchone()
    logged = conn.execute("""select at, by_staff, action, details from staff_log where uid is null and action like 'launch%'
                             order by id desc limit 20""").fetchall()
    return {
        **launch_json(conn),
        "set": {"open": s["open"], "ended": iso(s["ended"]), "by": s["by"], "updated": iso(s["updated"])},
        "env_open": plans.LAUNCH_OPEN,
        "gifts": {"running": running, "keep_other_plan": keep, "ended_with_it": ended_with},
        "texts": {k: s[k] for k in LAUNCH_END_TEXT},
        "defaults": LAUNCH_END_TEXT,
        "log": [{"at": iso(a), "by": b, "action": act, "details": d} for a, b, act, d in logged],
    }


def set_launch(conn, b: Launch, who):
    """Its texts, then open or ended (all in the one transaction: the gifts ended at the very time it ended)."""
    conn.execute("select pg_advisory_xact_lock(hashtext('launch'))")  # the readers asking for it wait (plans.py)
    conn.execute("insert into launch (id) values (1) on conflict (id) do nothing")
    texts = {k: v.strip() for k in LAUNCH_END_TEXT if (v := getattr(b, k)) is not None}
    for k, v in texts.items():
        if len(v) > 2000:
            raise HTTPException(422, f"{k}: at most 2000 letters")
        conn.execute(f"update launch set {k} = %s where id = 1", (v,))  # k: one of LAUNCH_END_TEXT's keys
    if texts:
        conn.execute("update launch set by_staff = %s, updated = now() where id = 1", (who,))
        log(conn, who, None, "launch_text", texts)
    was = launch_state(conn)
    if b.open is False and was["open"]:
        conn.execute("update launch set open = false, ended = now(), by_staff = %s, updated = now() where id = 1", (who,))
        n = conn.execute("update plan_grants set ended = now() where source = 'launch' and ended is null").rowcount
        log(conn, who, None, "launch_end", {"gifts_ended": n})
    elif b.open is True and not was["open"]:
        n = conn.execute("""update plan_grants set ended = null where source = 'launch'
                            and ended = (select ended from launch where id = 1)""").rowcount
        conn.execute("update launch set open = true, ended = null, by_staff = %s, updated = now() where id = 1", (who,))
        log(conn, who, None, "launch_open", {"gifts_back": n})


@router.get("/launch")
def launch_get():
    with accounts.pool.connection() as conn:
        return launch_details(conn)


@router.put("/launch")
def launch_put(b: Launch, who: str = Depends(by)):
    with accounts.pool.connection() as conn:
        set_launch(conn, b, who)
        return launch_details(conn)


# --- on the server (python -m talqin.core.staff ...) ----------------------------------------------------------------

def _cli(args):
    accounts.open_db()
    who = "server"
    with accounts.pool.connection() as conn:
        cmd = args[0] if args else ""
        if cmd == "show" and len(args) == 2:
            print(json.dumps(details(conn, find(conn, args[1])), ensure_ascii=False, indent=1))
        elif cmd == "give" and len(args) in (4, 5):
            uid = find(conn, args[1])
            gid = give(conn, uid, Grant(plan=args[2], days=int(args[3]), note=args[4] if len(args) == 5 else ""), who)
            p = plan_of(conn, uid)
            print(f"given (plan {gid}): {uid} now {p.name} until {iso(p.ends)}")
        elif cmd == "end" and len(args) in (2, 3):
            end(conn, int(args[1]), args[2:] == ["--paid"], who)
            print("ended")
        elif cmd == "quota" and len(args) in (4, 5):
            uid = find(conn, args[1])
            until = now() + timedelta(days=int(args[4])) if len(args) == 5 else None
            set_quota(conn, uid, Quota(extra_words_day=int(args[2]), extra_hours_week=float(args[3]), until=until), who)
            print("quota set")
        elif cmd == "unlimited" and len(args) in (2, 3):
            uid = find(conn, args[1])
            until = now() + timedelta(days=int(args[2])) if len(args) == 3 else None
            set_quota(conn, uid, Quota(unlimited=True, until=until), who)
            print("no limit")
        elif cmd == "trial" and len(args) == 2:
            reset_trial(conn, find(conn, args[1]), who)
            print("the trial again, from the next checking recitation")
        elif cmd == "launch" and len(args) in (1, 2):
            if len(args) == 2:
                if args[1] not in ("on", "off"):
                    sys.exit("launch on or launch off")
                set_launch(conn, Launch(open=args[1] == "on"), who)
            d = launch_details(conn)
            print(f"the launch ({d['plan']} free until {d['until']}): {'open' if d['open'] else 'not open'}"
                  f"{', ended ' + d['ended'] if d['ended'] else ''}; gifts running {d['gifts']['running']} "
                  f"(another plan kept by {d['gifts']['keep_other_plan']}), ended with it {d['gifts']['ended_with_it']}")
        elif cmd == "plans":
            for r in running_plans()["readers"]:
                print(f"{r['plan']:7} until {r['ends']}  {r['email'] or ''}  {r['uid']}")
        else:
            print(__doc__)


if __name__ == "__main__":
    try:
        _cli(sys.argv[1:])
    except HTTPException as e:
        sys.exit(f"no: {e.detail}")
