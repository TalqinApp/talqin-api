"""The plans: what each reader may do, and how much of it is left. Following is free for everyone, and the daily wird
(choosing it, its progress, its reminder: "wird") for every reader with an account. Memorization plans, the day
streaks and the statistics need Basic. Mistake checking: the trial (7 days, 100 words a day, once per account and per
phone, from the first checking recitation; only while payments are open: billing.open_now()), Basic (100 words a day), Medium (5 hours a week), Pro (12 hours a week,
and its saved mistakes). Prices and amounts are settings. A reader's plan at any moment is the best one running: paid
(Chargily), given by the staff, or the launch's; else the trial while it lasts; else Free.

The launch: until LAUNCH_UNTIL, Pro is free for the readers who ask for it on talqin.app (once per account, until
then: each one's end follows the setting, so moving it moves theirs; the apps and the site show no date). They wait in the line after those given a plan by the staff (and, from 2027, those who paid). Payments start on
PAYMENTS_FROM. The staff can end it sooner (the dashboard: staff.py PUT /v1/staff/launch): no new ones, and every gift
ends at once (those readers back on Free, or on another plan they have); open again, the gifts it ended come back. Once
it is over (ended so, or its date passed), the apps tell the readers who had the gift, once: the staff's text.

Words are those given a verdict; hours, the audio sent to a judge. Days and weeks are Algeria's (UTC+1, no summer
time): a day from midnight, a week from Sunday.

  GET  /v1/plans       the plans: what each opens, how much, the prices; the launch; when payments start
  GET  /v1/me/plan     the reader's plan: its end, where it comes from, the trial, what is used and left, when it comes
                       back, features; the launch (open, given to them; once over: when, and what to tell them)
  POST /v1/me/launch   the launch's free Pro for this reader (talqin.app/free); their plan as GET /v1/me/plan says it

Settings: PLAN_PRICES (basic:350,medium:750,pro:900), WORDS_DAY (trial:100,basic:100), HOURS_WEEK (medium:5,pro:12),
TRIAL_DAYS (7), LAUNCH_UNTIL (2027-01-01T00:00:00+01:00), LAUNCH_PLAN (pro), LAUNCH_OPEN (1; 0: no new ones, those given
keep theirs), PAYMENTS_FROM (2027-01-01).
"""
import asyncio
import math
import os
from datetime import datetime, time as dtime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException

from . import accounts
from .judge import Who, line_status

DZ = timezone(timedelta(hours=1))  # Algeria: UTC+1 all year
PAID = ("basic", "medium", "pro")  # in order: each has everything of those before it
ORDER = {"free": 0, "trial": 0, "basic": 1, "medium": 2, "pro": 3}
FEATURES = {
    "free": ["wird"],  # the daily wird, for everyone
    "trial": ["wird", "checking"],
    # challenges: تحدّيات الحفظ, the memorization games (their records kept with the account: docs "challenges")
    "basic": ["wird", "memorization", "streaks", "statistics", "checking", "challenges"],
    "medium": ["wird", "memorization", "streaks", "statistics", "checking", "challenges", "voice_session"],
    # mistake_stats: the marked words kept as text (no audio: mistakes.py) and counted
    "pro": ["wird", "memorization", "streaks", "statistics", "checking", "challenges", "voice_session",
            "mistake_stats"],
}


def setting(name, default, kind=int):
    """'basic:300,medium:750' -> {"basic": 300, "medium": 750}."""
    out = {}
    for part in os.environ.get(name, default).split(","):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip()] = kind(v)
    return out


PRICES = setting("PLAN_PRICES", "basic:350,medium:750,pro:900")
WORDS_DAY = setting("WORDS_DAY", "trial:100,basic:100")
HOURS_WEEK = setting("HOURS_WEEK", "medium:5,pro:12", float)
TRIAL_DAYS = int(os.environ.get("TRIAL_DAYS", "7"))
LAUNCH_UNTIL = datetime.fromisoformat(os.environ.get("LAUNCH_UNTIL", "2027-01-01T00:00:00+01:00"))
LAUNCH_PLAN = os.environ.get("LAUNCH_PLAN", "pro")
LAUNCH_OPEN = os.environ.get("LAUNCH_OPEN", "1") != "0"
PAYMENTS_FROM = os.environ.get("PAYMENTS_FROM", "2027-01-01")


def trial_on():
    """Is there a trial now? Only while payments are open (CHARGILY_MODE test or live): a trial leads to paying."""
    from .billing import open_now
    return open_now()


# What the apps tell the readers who had the launch's gift once it is over (the staff can change it: an empty one is
# this one)
LAUNCH_END_TEXT = {
    "title_ar": "انتهت فترة الإطلاق",
    "title_en": "The launch period has ended",
    "message_ar": "شكرًا لمرافقتكم تلقين في فترة إطلاقه. انتهت هدية الإطلاق وعاد حسابكم إلى الخطة المجانية، "
                  "والخطط متاحة الآن على www.talqin.app",
    "message_en": "Thank you for being with Talqin during its launch. The launch gift has ended and your account is back "
                  "on the free plan. Plans are now available at www.talqin.app",
}


def launch_state(conn):
    """The launch as the staff set it: open (given to those who ask), when they ended it, and the text told then."""
    row = None if conn is None else conn.execute(
        "select open, ended, title_ar, title_en, message_ar, message_en, by_staff, updated from launch where id = 1"
    ).fetchone()
    if row is None:
        return {"open": True, "ended": None, **LAUNCH_END_TEXT, "by": None, "updated": None}
    texts = {k: v or LAUNCH_END_TEXT[k] for k, v in zip(LAUNCH_END_TEXT, row[2:6])}
    return {"open": row[0], "ended": row[1], **texts, "by": row[6], "updated": row[7]}


def launch_on(conn, at=None):
    """Is the launch's free plan given now to those who ask?"""
    return LAUNCH_OPEN and (at or now()) < LAUNCH_UNTIL and launch_state(conn)["open"]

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
create table if not exists launch (
  id integer primary key default 1 check (id = 1),
  open boolean not null default true,
  ended timestamptz,
  title_ar text not null default '',
  title_en text not null default '',
  message_ar text not null default '',
  message_en text not null default '',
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
# launch: one row once the staff touched it (none: open); ended: when they ended it (its gifts' ended, the same time)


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
                 at=None, source=None):
        self.name, self.ends, self.trial_ends, self.trial_free = name, ends, trial_ends, trial_free
        self.quota = quota  # (extra words a day, extra hours a week, unlimited, until) while it holds; else None
        self.words_today, self.seconds_week = words_today, seconds_week
        self.at = at or now()
        self.source = source  # a paid or given plan's: chargily, staff, launch (only when nothing else gives it)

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
            "source": self.source if self.name in PAID else None,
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
    """The reader's plan now (at): the best paid or given plan running (until the last of its grants ends; its source
    "launch" only when no other grant gives it), else the trial while it lasts, else Free."""
    at = at or now()
    # least() skips a null; the launch's grants end with the launch (LAUNCH_UNTIL as it is now)
    rows = conn.execute("""select plan, end_at, source from (select plan, starts, source,
                             least(ended, case when source = 'launch' then %s else ends end) as end_at
                           from plan_grants where uid = %s) g where starts <= %s and %s < end_at""",
                        (LAUNCH_UNTIL, uid, at, at)).fetchall()
    best, ends, source = "free", None, None
    for p, e, src in rows:
        if p in ORDER and (ORDER[p] > ORDER[best] or (p == best and e > ends)):
            best, ends = p, e
    if best != "free":
        source = next((src for p, e, src in sorted(rows, key=lambda r: r[1], reverse=True)
                       if p == best and src != "launch"), "launch")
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
    return Plan(best, ends, trial_ends, trial_free=t is None and trial_on(), quota=q, words_today=int(words),
                seconds_week=float(seconds), at=at, source=source)


def spend(uid, words, seconds, at=None):
    """What a recitation used, on today's line."""
    with accounts.pool.connection() as conn:
        conn.execute("""insert into usage (uid, day, words, seconds) values (%s, %s, %s, %s)
                        on conflict (uid, day) do update set words = usage.words + excluded.words,
                        seconds = usage.seconds + excluded.seconds""", (uid, day_of(at or now()), words, seconds))


def start_trial(conn, uid, phone):
    """The trial starts now, unless this phone already had one for another account. True when it started."""
    phone = phone[:128] if isinstance(phone, str) and phone else None  # the app's hash of the phone's id
    if phone and conn.execute("select 1 from trials where phone = %s and uid <> %s limit 1", (phone, uid)).fetchone():
        return False
    return conn.execute("insert into trials (uid, phone) values (%s, %s) on conflict (uid) do nothing",
                        (uid, phone)).rowcount == 1


def who_checks(start):
    """For the relay (judge.py): who recites, from the start message's sign-in; a Who, or why not ("sign-in", "plan").
    Only on the device that holds the account's place (its "device" and "platform", as the app's headers say them)."""
    if accounts.pool is None:
        return "plan"
    try:
        claims = accounts.claims_of(str(start.get("auth", "")))
        uid = accounts.seen(claims)
        if not accounts.device_ok(uid, start.get("platform"), start.get("device")):
            return "sign-in"  # another device took the account's place: signed out here
    except (ValueError, HTTPException):  # not a sign-in, of a deleted account, or no device named
        return "sign-in"
    with accounts.pool.connection() as conn:
        p = plan_of(conn, uid)
        if p.name == "free" and p.trial_free and start_trial(conn, uid, start.get("phone")):
            p = plan_of(conn, uid)
    if "checking" not in p.features:
        return "plan"
    left_w, left_s = p.left()
    return Who(uid, p.name, left_w, left_s, iso(p.resets()), spent=lambda w, s: spend(uid, w, s), features=p.features,
               rank=1 if p.source == "launch" else None)  # the launch's free Pro: after those given or paid a plan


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


def launch_json(conn):
    """The launch as the apps hear it: its plan and date, open (given to those who ask); once over (the staff ended it,
    or its date passed), when (the same each time: the apps tell it once) and what to tell those who had its gift."""
    s, t = launch_state(conn), now()
    ended = min(s["ended"], LAUNCH_UNTIL) if not s["open"] and s["ended"] else LAUNCH_UNTIL if t >= LAUNCH_UNTIL else None
    out = {"plan": LAUNCH_PLAN, "until": iso(LAUNCH_UNTIL), "open": LAUNCH_OPEN and s["open"] and t < LAUNCH_UNTIL,
           "ended": iso(ended)}
    if ended:
        out["notice"] = {"title": {"ar": s["title_ar"], "en": s["title_en"]},
                         "message": {"ar": s["message_ar"], "en": s["message_en"]}}
    return out


def launch_now():
    if accounts.pool is None:
        return launch_json(None)
    with accounts.pool.connection() as conn:
        return launch_json(conn)


@router.get("/v1/plans")
def plans_list():
    from .billing import open_now
    return {"plans": [{"plan": p, "price": PRICES.get(p), "words_day": WORDS_DAY.get(p), "hours_week": HOURS_WEEK.get(p),
                       "features": FEATURES[p]} for p in PAID],
            # no trial now (payments not open): days 0, the apps say nothing of it
            "trial": {"days": TRIAL_DAYS if trial_on() else 0, "words_day": WORDS_DAY.get("trial"),
                      "features": FEATURES["trial"]},
            "launch": launch_now(),
            "payments": {"open": open_now(), "from": PAYMENTS_FROM},
            "currency": "DZD"}


def reader_plan(conn, uid):
    """GET /v1/me/plan's answer."""
    p = plan_of(conn, uid).json()
    given = conn.execute("select 1 from plan_grants where uid = %s and source = 'launch' limit 1", (uid,)).fetchone()
    p["launch"] = {**launch_json(conn), "given": given is not None}
    return p


@router.get("/v1/me/plan")
def my_plan(uid: str = Depends(accounts.reader)):
    with accounts.pool.connection() as conn:
        p = reader_plan(conn, uid)
    p["checking_now"] = bool(line_status().get("up"))  # the judge answers now
    return p


@router.post("/v1/me/launch")
def ask_launch(uid: str = Depends(accounts.reader)):
    """The launch's free plan for this reader (asked on talqin.app): once per account, until LAUNCH_UNTIL."""
    with accounts.pool.connection() as conn:
        # not while the staff end it (staff.py: the gifts ended then are all of them)
        conn.execute("select pg_advisory_xact_lock_shared(hashtext('launch'))")
        if not launch_on(conn):
            raise HTTPException(410, "the launch offer is over")
        conn.execute("select pg_advisory_xact_lock(hashtext(%s))", (f"launch:{uid}",))  # one at a time per reader
        if not conn.execute("select 1 from plan_grants where uid = %s and source = 'launch'", (uid,)).fetchone():
            conn.execute("""insert into plan_grants (uid, plan, starts, ends, source, note)
                            values (%s, %s, now(), %s, 'launch', 'the launch: free until it ends')""",
                         (uid, LAUNCH_PLAN, LAUNCH_UNTIL))
        p = reader_plan(conn, uid)
    p["checking_now"] = bool(line_status().get("up"))
    return p
