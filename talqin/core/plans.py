"""The plans: what each reader may do, and how much of it is left. Following is free for everyone. Memorization plans,
streaks and statistics need Basic. Mistake checking: the trial (7 days, 100 words a day, once per account and per
phone, from the first checking recitation), Basic (100 words a day), Medium (5 hours a week), Pro (12 hours a week,
and its saved mistakes). Prices and amounts are settings. A reader's plan at any moment is the best one running: paid
(Chargily) or given by the staff; else the trial while it lasts; else Free.

Words are those given a verdict; hours, the audio sent to a judge. Days and weeks are Algeria's (UTC+1, no summer
time): a day from midnight, a week from Sunday.

  GET /v1/plans       the plans: what each opens, how much, the prices (for the plan screens and the websites)
  GET /v1/me/plan     the reader's plan: its end, the trial, what is used and left, when it comes back, features

Settings: PLAN_PRICES (basic:300,medium:750,pro:850), WORDS_DAY (trial:100,basic:100), HOURS_WEEK (medium:5,pro:12),
TRIAL_DAYS (7).
"""
import asyncio
import math
import os
from datetime import datetime, time as dtime, timedelta, timezone

from fastapi import APIRouter, Depends

from . import accounts
from .judge import Who, line_status

DZ = timezone(timedelta(hours=1))  # Algeria: UTC+1 all year
PAID = ("basic", "medium", "pro")  # in order: each has everything of those before it
ORDER = {"free": 0, "trial": 0, "basic": 1, "medium": 2, "pro": 3}
FEATURES = {
    "free": [],
    "trial": ["checking"],
    "basic": ["memorization", "streaks", "statistics", "checking"],
    "medium": ["memorization", "streaks", "statistics", "checking", "voice_session"],
    "pro": ["memorization", "streaks", "statistics", "checking", "voice_session", "voice_history", "mistake_stats"],
}


def setting(name, default, kind=int):
    """'basic:300,medium:750' -> {"basic": 300, "medium": 750}."""
    out = {}
    for part in os.environ.get(name, default).split(","):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip()] = kind(v)
    return out


PRICES = setting("PLAN_PRICES", "basic:300,medium:750,pro:850")
WORDS_DAY = setting("WORDS_DAY", "trial:100,basic:100")
HOURS_WEEK = setting("HOURS_WEEK", "medium:5,pro:12", float)
TRIAL_DAYS = int(os.environ.get("TRIAL_DAYS", "7"))

SCHEMA = """
create table if not exists plan_grants (
  id bigserial primary key,
  uid text not null,
  plan text not null,
  starts timestamptz not null,
  ends timestamptz not null,
  source text not null,
  ref text,
  amount integer,
  note text,
  by_staff text,
  ended timestamptz,
  created timestamptz not null default now());
create index if not exists plan_grants_uid on plan_grants (uid);
create unique index if not exists plan_grants_ref on plan_grants (ref) where ref is not null;
create table if not exists trials (
  uid text primary key,
  phone text,
  started timestamptz not null default now());
create index if not exists trials_phone on trials (phone);
create table if not exists usage (
  uid text not null,
  day date not null,
  words integer not null default 0,
  seconds real not null default 0,
  primary key (uid, day));
create table if not exists quota (
  uid text primary key,
  extra_words_day integer not null default 0,
  extra_hours_week real not null default 0,
  unlimited boolean not null default false,
  until timestamptz,
  note text,
  by_staff text,
  updated timestamptz not null default now());
create table if not exists staff_log (
  id bigserial primary key,
  at timestamptz not null default now(),
  by_staff text,
  uid text,
  action text not null,
  details jsonb);
"""
accounts.more_schema.append(SCHEMA)
# plan_grants: paid (source chargily, ref = its checkout id) or given (source staff); ended: stopped early
# trials: one per account; phone: the phone's id (hashed by the app), so another account there gets none
# usage: per Algeria day; quota: what the staff added; staff_log: every staff action


def now():
    return datetime.now(DZ)


def day_of(t):
    return t.astimezone(DZ).date()


def week_start(day):
    return day - timedelta(days=(day.weekday() + 1) % 7)  # Sunday


def midnight(day):
    return datetime.combine(day, dtime(0), DZ)


class Plan:
    """A reader's plan at a moment, and what is left of it."""

    def __init__(self, name, ends=None, trial_ends=None, trial_free=False, quota=None, words_today=0, seconds_week=0.0,
                 at=None):
        self.name, self.ends, self.trial_ends, self.trial_free = name, ends, trial_ends, trial_free
        self.quota = quota  # (extra words a day, extra hours a week, unlimited, until) while it holds; else None
        self.words_today, self.seconds_week = words_today, seconds_week
        self.at = at or now()

    @property
    def features(self):
        return FEATURES[self.name]

    def limits(self):
        """(words a day, seconds a week): None for the one the plan does not count, or with no limit at all."""
        if self.name not in WORDS_DAY and self.name not in HOURS_WEEK:
            return 0, 0  # no checking (Free)
        extra_w, extra_h, unlimited = (self.quota[0], self.quota[1], self.quota[2]) if self.quota else (0, 0, False)
        if unlimited:
            return None, None
        if self.name in WORDS_DAY:
            return WORDS_DAY[self.name] + extra_w, None
        return None, (HOURS_WEEK[self.name] + extra_h) * 3600

    def left(self):
        """(words left today, seconds left this week); None: not counted."""
        words, seconds = self.limits()
        return (None if words is None else max(0, words - self.words_today),
                None if seconds is None else max(0.0, seconds - self.seconds_week))

    def resets(self):
        """When what is used comes back: the next midnight (words), the next Sunday (hours)."""
        day = day_of(self.at)
        words, seconds = self.limits()
        if seconds is not None and words is None:
            return midnight(week_start(day) + timedelta(days=7))
        return midnight(day + timedelta(days=1))

    def json(self):
        words, seconds = self.limits()
        left_w, left_s = self.left()
        checks = "checking" in self.features
        return {
            "plan": self.name,
            "ends": iso(self.ends if self.name in PAID else self.trial_ends if self.name == "trial" else None),
            "trial": {"available": self.trial_free, "ends": iso(self.trial_ends),
                      "days_left": math.ceil((self.trial_ends - self.at).total_seconds() / 86400) if self.name == "trial" else 0},
            "features": self.features,
            "limits": {"words_day": words, "hours_week": None if seconds is None else round(seconds / 3600, 2)} if checks else None,
            "used": {"words_today": self.words_today, "hours_week": round(self.seconds_week / 3600, 2)},
            "left": {"words": left_w, "hours": None if left_s is None else round(left_s / 3600, 2)} if checks else None,
            "resets": iso(self.resets()) if checks else None,
        }


def iso(t):
    return t.astimezone(DZ).isoformat(timespec="seconds") if t else None


def plan_of(conn, uid, at=None):
    """The reader's plan now (at): the best paid or given plan running, else the trial while it lasts, else Free."""
    at = at or now()
    rows = conn.execute("""select plan, ends from plan_grants where uid = %s and starts <= %s
                           and %s < least(ended, ends)""", (uid, at, at)).fetchall()  # least() skips a null
    best, ends = "free", None
    for p, e in rows:
        if p in ORDER and (ORDER[p] > ORDER[best] or (p == best and e > ends)):
            best, ends = p, e
    t = conn.execute("select started from trials where uid = %s", (uid,)).fetchone()
    trial_ends = t[0] + timedelta(days=TRIAL_DAYS) if t else None
    if best == "free" and trial_ends and at < trial_ends:
        best = "trial"
    q = conn.execute("""select extra_words_day, extra_hours_week, unlimited, until from quota where uid = %s
                        and (until is null or until > %s)""", (uid, at)).fetchone()
    day = day_of(at)
    words = conn.execute("select coalesce(sum(words), 0) from usage where uid = %s and day = %s", (uid, day)).fetchone()[0]
    seconds = conn.execute("select coalesce(sum(seconds), 0) from usage where uid = %s and day >= %s and day <= %s",
                           (uid, week_start(day), day)).fetchone()[0]
    return Plan(best, ends, trial_ends, trial_free=t is None, quota=q, words_today=int(words),
                seconds_week=float(seconds), at=at)


def spend(uid, words, seconds, at=None):
    """What a recitation used, on today's line."""
    with accounts.pool.connection() as conn:
        conn.execute("""insert into usage (uid, day, words, seconds) values (%s, %s, %s, %s)
                        on conflict (uid, day) do update set words = usage.words + excluded.words,
                        seconds = usage.seconds + excluded.seconds""", (uid, day_of(at or now()), words, seconds))


def start_trial(conn, uid, phone):
    """The trial starts now, unless this phone already had one for another account. True when it started."""
    phone = (phone or "")[:128] or None
    if phone and conn.execute("select 1 from trials where phone = %s and uid <> %s limit 1", (phone, uid)).fetchone():
        return False
    return conn.execute("insert into trials (uid, phone) values (%s, %s) on conflict (uid) do nothing",
                        (uid, phone)).rowcount == 1


def who_checks(start):
    """For the relay (judge.py): who recites, from the start message's sign-in; a Who, or why not ("sign-in", "plan")."""
    if accounts.pool is None:
        return "plan"
    try:
        claims = accounts.claims_of(str(start.get("auth", "")))
    except ValueError:
        return "sign-in"
    uid = claims["sub"]
    accounts.seen(uid, claims.get("email"), claims.get("name"))
    with accounts.pool.connection() as conn:
        p = plan_of(conn, uid)
        if p.name == "free" and p.trial_free and start_trial(conn, uid, start.get("phone")):
            p = plan_of(conn, uid)
    if "checking" not in p.features:
        return "plan"
    left_w, left_s = p.left()
    return Who(uid, p.name, left_w, left_s, iso(p.resets()), spent=lambda w, s: spend(uid, w, s), features=p.features)


async def checks(start):
    return await asyncio.to_thread(who_checks, start)


def has(uid, feature):
    """Does the reader's plan have this feature now (accounts.py's locked routes)."""
    with accounts.pool.connection() as conn:
        return feature in plan_of(conn, uid).features


accounts.plan_has = has


def forget(conn, uid, keep_recordings):
    """Deleting an account: its usage and quota go; its trial stays as a phone that had one (no new trial there for
    a new account); its payments stay for the accounts, linked to no one."""
    conn.execute("delete from usage where uid = %s", (uid,))
    conn.execute("delete from quota where uid = %s", (uid,))
    conn.execute("update trials set uid = 'gone:' || md5(uid) where uid = %s", (uid,))
    conn.execute("update plan_grants set uid = 'gone:' || md5(uid) where uid = %s", (uid,))


accounts.on_forget.append(forget)

router = APIRouter()


@router.get("/v1/plans")
def plans_list():
    return {"plans": [{"plan": p, "price": PRICES.get(p), "words_day": WORDS_DAY.get(p), "hours_week": HOURS_WEEK.get(p),
                       "features": FEATURES[p]} for p in PAID],
            "trial": {"days": TRIAL_DAYS, "words_day": WORDS_DAY.get("trial"), "features": FEATURES["trial"]},
            "currency": "DZD"}


@router.get("/v1/me/plan")
def my_plan(uid: str = Depends(accounts.reader)):
    with accounts.pool.connection() as conn:
        p = plan_of(conn, uid).json()
    p["checking_now"] = bool(line_status().get("up"))  # the judge answers now
    return p
