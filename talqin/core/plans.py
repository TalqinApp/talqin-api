"""What readers may do: everything, free, for every reader with an account. Only mistake checking is counted, because
one computer at home judges for everyone: CHECK_MINUTES_DAY minutes of recitation a day for each account (the audio
sent to the judge), again from midnight in Algeria (UTC+1, no summer time). The staff can give a reader more, or no
limit (staff.py).

  GET  /v1/me/plan     what is open (features), the day's minutes: how many, used, left, when they come back
  GET  /v1/plans       \\ for the apps and pages from when there were paid plans and a launch gift: no plan on offer, no
  POST /v1/me/launch   / payment, the gift open and given to everyone (so nobody is asked to get it, or told it ended)

Settings: CHECK_MINUTES_DAY (60).
"""
import asyncio
import os
from datetime import datetime, time as dtime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException

from . import accounts
from .judge import Who, line_status

DZ = timezone(timedelta(hours=1))  # Algeria: UTC+1 all year
MINUTES_DAY = float(os.environ.get("CHECK_MINUTES_DAY", "60"))
# the names the apps know (apps from when there were plans lock what is not in this list)
FEATURES = ["wird", "memorization", "streaks", "statistics", "checking", "challenges", "voice_session", "mistake_stats"]

SCHEMA = """
create table if not exists usage (
  uid text not null,
  day date not null,
  words integer not null default 0,
  seconds real not null default 0,
  primary key (uid, day));
create table if not exists quota (
  uid text primary key,
  unlimited boolean not null default false,
  until timestamptz,
  note text,
  by_staff text,
  updated timestamptz not null default now());
alter table quota add column if not exists extra_minutes_day real not null default 0;
create table if not exists staff_log (
  id bigserial primary key,
  at timestamptz not null default now(),
  by_staff text,
  uid text,
  action text not null,
  details jsonb);
"""
accounts.more_schema.append(SCHEMA)
# usage: what each reader checked, per Algeria day; quota: what the staff added; staff_log: every staff action


def now():
    return datetime.now(DZ)


def day_of(t):
    return t.astimezone(DZ).date()


def week_start(day):
    return day - timedelta(days=(day.weekday() + 1) % 7)  # Sunday


def midnight(day):
    return datetime.combine(day, dtime(0), DZ)


def iso(t):
    return t.astimezone(DZ).isoformat(timespec="seconds") if t else None


class Use:
    """A reader's checking on a day: what they may use, and what is left of it (in seconds; None: no limit)."""

    def __init__(self, at, words=0, seconds=0.0, extra_minutes=0.0, unlimited=False):
        self.at, self.words, self.seconds = at, words, seconds
        self.limit = None if unlimited else (MINUTES_DAY + extra_minutes) * 60

    @property
    def left(self):
        return None if self.limit is None else max(0.0, self.limit - self.seconds)

    def resets(self):
        return midnight(day_of(self.at) + timedelta(days=1))

    def json(self):
        left = self.left
        return {
            "plan": "free", "source": None, "ends": None, "features": FEATURES,
            "trial": {"available": False, "ends": None, "days_left": 0},
            "limits": {"minutes_day": None if self.limit is None else round(self.limit / 60, 1),
                       "words_day": None, "hours_week": None},
            "used": {"minutes_today": round(self.seconds / 60, 1), "words_today": self.words,
                     "hours_week": round(self.seconds / 3600, 2)},
            # hours: the same, for the apps from when hours were counted by the week
            "left": {"minutes": None if left is None else round(left / 60, 1), "words": None,
                     "hours": None if left is None else round(left / 3600, 2)},
            "resets": iso(self.resets()),
            "launch": {**LAUNCH, "given": True},
        }


# As the apps with a launch gift read it: open and given, never ended
LAUNCH = {"plan": "pro", "until": "2100-01-01T00:00:00+01:00", "open": True, "ended": None}


def use_of(conn, uid, at=None):
    at = at or now()
    words, seconds = conn.execute("select coalesce(sum(words), 0), coalesce(sum(seconds), 0) from usage "
                                  "where uid = %s and day = %s", (uid, day_of(at))).fetchone()
    q = conn.execute("select extra_minutes_day, unlimited from quota where uid = %s and (until is null or until > %s)",
                     (uid, at)).fetchone() or (0.0, False)
    return Use(at, int(words), float(seconds), *q)


def spend(uid, words, seconds, at=None):
    """What a recitation used, on today's line."""
    with accounts.pool.connection() as conn:
        conn.execute("""insert into usage (uid, day, words, seconds) values (%s, %s, %s, %s)
                        on conflict (uid, day) do update set words = usage.words + excluded.words,
                        seconds = usage.seconds + excluded.seconds""", (uid, day_of(at or now()), words, seconds))


def who_checks(start):
    """For the relay (judge.py): who recites, from the start message's sign-in; a Who, or why not ("sign-in"). Only on
    the device that holds the account's place (its "device" and "platform", as the app's headers say them)."""
    if accounts.pool is None:
        return "sign-in"
    try:
        claims = accounts.claims_of(str(start.get("auth", "")))
        uid = accounts.seen(claims)
        if not accounts.device_ok(uid, start.get("platform"), start.get("device")):
            return "sign-in"  # another device took the account's place: signed out here
    except (ValueError, HTTPException):  # not a sign-in, of a deleted account, or no device named
        return "sign-in"
    with accounts.pool.connection() as conn:
        u = use_of(conn, uid)
    return Who(uid, u.left, iso(u.resets()), spent=lambda w, s: spend(uid, w, s))


async def checks(start):
    return await asyncio.to_thread(who_checks, start)


def forget(conn, uid, keep_recordings):
    """Deleting an account: its usage and quota go, and what is left of it in the tables of when there were plans (kept
    in the databases that have them; a new one has none)."""
    conn.execute("delete from usage where uid = %s", (uid,))
    conn.execute("delete from quota where uid = %s", (uid,))
    for table in ("trials", "plan_grants"):
        if conn.execute("select to_regclass(%s)", (table,)).fetchone()[0]:
            conn.execute(f"delete from {table} where uid = %s", (uid,))  # table: one of the two above


accounts.on_forget.append(forget)

router = APIRouter()


def my_use(uid):
    with accounts.pool.connection() as conn:
        out = use_of(conn, uid).json()
    out["checking_now"] = bool(line_status().get("up"))  # the judge answers now
    return out


@router.get("/v1/me/plan")
def my_plan(uid: str = Depends(accounts.reader)):
    return my_use(uid)


@router.get("/v1/plans")
def no_plans():
    return {"plans": [], "minutes_day": MINUTES_DAY, "trial": {"days": 0, "words_day": None, "features": []},
            "launch": LAUNCH, "payments": {"open": False, "from": None}, "currency": "DZD"}


@router.post("/v1/me/launch")
def no_gift(uid: str = Depends(accounts.reader)):
    return my_use(uid)
