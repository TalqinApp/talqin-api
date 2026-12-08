"""The plans (plans.py), on a real PostgreSQL: which plan a reader has, the trial (once per account and per phone),
what is used and left (Algeria's days and weeks, from Sunday), the staff's extra quota, the routes a plan locks for
apps from 1.3.0 on, and who may check mistakes.

Run:  TALQIN_TEST_DATABASE=postgresql://talqin:test@127.0.0.1:55432/talqin python -m pytest talqin/core/test_plans.py
  (a throwaway database: see test_accounts.py)
"""
from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from . import accounts, plans
from .test_accounts import KEY, URL, as_, token

DZ = plans.DZ
MON = datetime(2026, 11, 16, 10, 0, tzinfo=DZ)  # a Monday, 10:00 in Algeria


@pytest.fixture
def db(monkeypatch):
    if not URL:
        pytest.skip("no TALQIN_TEST_DATABASE")
    monkeypatch.setattr(accounts, "signing_key", lambda t: KEY.public_key())
    monkeypatch.setattr(accounts, "DATABASE", URL)
    monkeypatch.setattr(plans, "trial_on", lambda: True)  # payments open: the trial as it is then
    accounts.open_db()
    with accounts.pool.connection() as conn:
        conn.execute("truncate readers, readers_gone, plan_grants, trials, usage, quota, staff_log, launch cascade")
    yield accounts.pool
    with accounts.pool.connection() as conn:
        conn.execute("truncate launch")  # open again for the other tests
    accounts.close_db()


@pytest.fixture
def client(db):
    app = FastAPI()
    app.include_router(accounts.router)
    app.include_router(plans.router)
    return TestClient(app)


def grant(pool, uid, plan, starts, days, ended=None):
    with pool.connection() as conn:
        conn.execute("""insert into plan_grants (uid, plan, starts, ends, source, ended) values (%s, %s, %s, %s,
                        'staff', %s)""", (uid, plan, starts, starts + timedelta(days=days), ended))


def plan(pool, uid, at=MON):
    with pool.connection() as conn:
        return plans.plan_of(conn, uid, at)


def test_the_best_plan_running(db):
    assert plan(db, "a").name == "free" and plan(db, "a").trial_free
    grant(db, "a", "basic", MON - timedelta(days=1), 30)
    p = plan(db, "a")
    assert p.name == "basic" and p.ends == MON + timedelta(days=29)
    grant(db, "a", "pro", MON, 7)
    assert plan(db, "a").name == "pro"
    assert plan(db, "a", MON + timedelta(days=8)).name == "basic"  # pro over, basic goes on
    assert plan(db, "a", MON + timedelta(days=30)).name == "free"
    grant(db, "b", "medium", MON - timedelta(days=1), 30, ended=MON - timedelta(hours=1))  # ended early
    assert plan(db, "b").name == "free"


def test_the_trial_once_per_account_and_phone(db):
    with db.connection() as conn:
        assert plans.start_trial(conn, "a", "phone-1")
        assert not plans.start_trial(conn, "a", "phone-1")  # already
        assert not plans.start_trial(conn, "b", "phone-1")  # another account on the same phone
        assert plans.start_trial(conn, "c", "phone-2")
    p = plan(db, "a", datetime.now(DZ))
    assert p.name == "trial" and not p.trial_free and p.features == ["wird", "checking"]
    assert p.json()["trial"]["days_left"] == 7
    assert plan(db, "a", datetime.now(DZ) + timedelta(days=7, minutes=1)).name == "free"


def test_no_trial_before_payments(client, db, monkeypatch):
    monkeypatch.setattr(plans, "trial_on", lambda: False)  # payments not open yet
    assert not plan(db, "a").trial_free
    assert plans.who_checks(start("a")) == "plan"  # no trial started
    assert client.get("/v1/plans").json()["trial"]["days"] == 0
    with db.connection() as conn:
        assert conn.execute("select count(*) from trials").fetchone()[0] == 0


def test_words_a_day(db):
    grant(db, "a", "basic", MON - timedelta(days=1), 30)
    plans.spend("a", 60, 300, at=MON)
    p = plan(db, "a")
    assert p.limits() == (100, None) and p.left() == (40, None)
    assert p.resets() == datetime(2026, 11, 17, 0, 0, tzinfo=DZ)
    plans.spend("a", 50, 300, at=MON + timedelta(hours=2))
    assert plan(db, "a", MON + timedelta(hours=3)).left() == (0, None)
    assert plan(db, "a", MON + timedelta(hours=14)).left() == (100, None)  # a new day at midnight (Algeria)


def test_hours_a_week_from_sunday(db):
    grant(db, "a", "medium", MON - timedelta(days=3), 30)
    sat = MON + timedelta(days=5)  # Saturday
    plans.spend("a", 0, 2 * 3600, at=MON)
    plans.spend("a", 0, 1 * 3600, at=sat)
    p = plan(db, "a", sat)
    assert p.limits() == (None, 5 * 3600) and p.left() == (None, 2 * 3600)
    assert p.resets() == datetime(2026, 11, 22, 0, 0, tzinfo=DZ)  # Sunday
    assert plan(db, "a", sat + timedelta(days=1)).left() == (None, 5 * 3600)  # Sunday: a new week
    grant(db, "b", "pro", MON - timedelta(days=1), 30)
    assert plan(db, "b").limits() == (None, 12 * 3600)


def test_the_staffs_extra_quota(db):
    grant(db, "a", "basic", MON - timedelta(days=1), 30)
    with db.connection() as conn:
        conn.execute("insert into quota (uid, extra_words_day, until) values ('a', 50, %s)", (MON + timedelta(days=2),))
    assert plan(db, "a").limits() == (150, None)
    assert plan(db, "a", MON + timedelta(days=3)).limits() == (100, None)  # until: over
    with db.connection() as conn:
        conn.execute("update quota set unlimited = true, until = null where uid = 'a'")
    assert plan(db, "a").limits() == (None, None) and plan(db, "a").left() == (None, None)


def test_my_plan(client, db):
    assert client.get("/v1/me/plan").status_code == 401
    j = client.get("/v1/me/plan", headers=as_("a")).json()
    assert j["plan"] == "free" and j["trial"]["available"] and j["features"] == ["wird"] and j["left"] is None
    grant(db, "a", "pro", datetime.now(DZ) - timedelta(days=1), 30)
    plans.spend("a", 10, 1800)
    j = client.get("/v1/me/plan", headers=as_("a")).json()
    assert j["plan"] == "pro" and "mistake_stats" in j["features"] and "voice_history" not in j["features"]
    assert j["limits"] == {"words_day": None, "hours_week": 12.0} and j["left"]["hours"] == 11.5
    assert j["used"] == {"words_today": 10, "hours_week": 0.5}
    assert j["checking_now"] is False  # no line here
    assert client.get("/v1/plans").json()["plans"][0] == {
        "plan": "basic", "price": 350, "words_day": 100, "hours_week": None,
        "features": ["wird", "memorization", "streaks", "statistics", "checking", "challenges"]}


def test_what_free_cannot_sync_from_1_3_0(client, db):  # (the wird it can)
    new, old = {**as_("a"), "X-Talqin-App": "1.3.0"}, as_("a")
    assert client.get("/v1/me/docs/plans", headers=new).status_code == 403
    assert client.get("/v1/me/docs/wird", headers=new).status_code == 200  # the daily wird: free
    assert client.post("/v1/me/sessions", headers=new, json={"sessions": []}).status_code == 403
    assert client.get("/v1/me/docs/bookmarks", headers=new).status_code == 200  # everyone
    assert client.get("/v1/me/docs/plans", headers=old).status_code == 200  # older apps: as before
    assert client.get("/v1/me/docs/challenges", headers=new).status_code == 403  # the challenges: from Basic
    grant(db, "a", "basic", datetime.now(DZ) - timedelta(days=1), 30)
    assert client.get("/v1/me/docs/plans", headers=new).status_code == 200
    assert client.get("/v1/me/docs/challenges", headers=new).status_code == 200
    put = client.put("/v1/me/docs/challenges", headers=new, json={"version": 0, "data": {"updated": 1}})
    assert put.json() == {"version": 1}


def start(uid=None, phone="phone-1", device="a1" * 16):
    s = {"type": "start", "check": True, "app": "1.3.0", "phone": phone, "device": device, "platform": "android"}
    if uid:
        s["auth"] = token(uid)
    return s


def test_who_may_check(db):
    assert plans.who_checks(start()) == "sign-in"
    w = plans.who_checks(start("a"))  # Free, never tried: the trial starts now
    assert w.plan == "trial" and w.rank == 2 and w.left_words == 100 and w.left_s is None
    # only on the device holding the account's place (another phone: signed out there), and a device must be named
    assert plans.who_checks(start("a", device="b" * 32)) == "sign-in"
    assert plans.who_checks(start("a", device=None)) == "sign-in"
    assert plans.who_checks(start("b")) == "plan"  # a new account on the same phone: no trial
    w.spent(100, 60)
    w = plans.who_checks(start("a"))
    assert w.left_words == 0 and w.resets  # the relay says "limit", and when it comes back
    grant(db, "c", "pro", datetime.now(DZ) - timedelta(days=1), 30)
    w = plans.who_checks(start("c", phone="phone-3"))
    assert w.plan == "pro" and w.rank == 0 and w.left_s == 12 * 3600 and w.left_words is None
    with db.connection() as conn:
        assert conn.execute("select count(*) from trials where uid = 'c'").fetchone()[0] == 0  # a plan: no trial


def test_deleting_an_account_keeps_the_phones_trial(db):
    plans.who_checks(start("a"))
    with db.connection() as conn:
        conn.execute("insert into readers (uid) values ('a') on conflict do nothing")
    accounts.delete_reader("a")
    assert plans.who_checks(start("a2")) == "plan"  # a new account on that phone
    with db.connection() as conn:
        assert conn.execute("select count(*) from usage where uid = 'a'").fetchone()[0] == 0


def test_the_launchs_free_pro_for_who_asks(client, db, monkeypatch):
    monkeypatch.setattr(plans, "LAUNCH_UNTIL", plans.now() + timedelta(days=40))
    got = client.get("/v1/plans").json()
    assert got["launch"]["plan"] == "pro" and got["launch"]["open"] is True
    assert got["payments"] == {"open": False, "from": plans.PAYMENTS_FROM}  # Chargily off
    me = client.get("/v1/me/plan", headers=as_("a")).json()
    assert (me["plan"], me["source"], me["launch"]["given"]) == ("free", None, False)
    assert client.post("/v1/me/launch").status_code == 401
    r = client.post("/v1/me/launch", headers=as_("a"))
    assert r.status_code == 200
    me = r.json()
    assert (me["plan"], me["source"], me["launch"]["given"]) == ("pro", "launch", True)
    assert me["ends"] == plans.iso(plans.LAUNCH_UNTIL) and "mistake_stats" in me["features"]
    assert client.post("/v1/me/launch", headers=as_("a")).status_code == 200  # asked again: the same, once
    with db.connection() as conn:
        assert conn.execute("select count(*) from plan_grants where uid = 'a' and source = 'launch'").fetchone()[0] == 1
    # checking: Pro's hours, after those given or paid a plan in the line
    w = plans.who_checks(start("a"))
    assert (w.plan, w.rank, w.left_s) == ("pro", 1, 12 * 3600)
    grant(db, "a", "pro", plans.now() - timedelta(days=1), 3)  # the staff gives them Pro too: theirs comes first
    assert plans.who_checks(start("a")).rank == 0 and plan(db, "a", plans.now()).source == "staff"
    assert plan(db, "a", plans.now()).ends == plans.LAUNCH_UNTIL  # until the last of the two
    # closed (or over): none given any more; those given keep theirs until it ends
    monkeypatch.setattr(plans, "LAUNCH_OPEN", False)
    assert client.post("/v1/me/launch", headers=as_("b")).status_code == 410
    assert client.get("/v1/me/plan", headers=as_("a")).json()["plan"] == "pro"
    # the launch moved later: those given follow it
    later = plans.now() + timedelta(days=400)
    monkeypatch.setattr(plans, "LAUNCH_UNTIL", later)
    grant_end = plan(db, "a", plans.now() + timedelta(days=200))
    assert (grant_end.name, grant_end.ends) == ("pro", later)
    monkeypatch.setattr(plans, "LAUNCH_OPEN", True)
    monkeypatch.setattr(plans, "LAUNCH_UNTIL", plans.now() - timedelta(seconds=1))
    assert client.post("/v1/me/launch", headers=as_("b")).status_code == 410
    assert plan(db, "a", plans.now()).source == "staff"  # the launch over: theirs too (the staff's Pro is left)


def test_the_staff_end_the_launch_and_its_readers_are_told(client, db, monkeypatch):
    from . import staff
    monkeypatch.setattr(plans, "LAUNCH_UNTIL", plans.now() + timedelta(days=40))
    for uid in ("a", "b", "d"):
        assert client.post("/v1/me/launch", headers=as_(uid)).status_code == 200
    grant(db, "b", "basic", plans.now() - timedelta(days=1), 30)  # b has Basic from the staff too
    with db.connection() as conn:  # d's gift was ended by the staff before, alone
        conn.execute("update plan_grants set ended = now() - interval '1 hour' where uid = 'd'")
    got = client.get("/v1/plans").json()["launch"]
    assert (got["open"], got["ended"], "notice" in got) == (True, None, False)

    with db.connection() as conn:
        staff.set_launch(conn, staff.Launch(open=False), "salim")
    with db.connection() as conn:  # every gift ended at the very time it did
        ended = conn.execute("select ended from launch").fetchone()[0]
        assert conn.execute("select uid from plan_grants where source = 'launch' and ended = %s order by uid",
                            (ended,)).fetchall() == [("a",), ("b",)]
    me = client.get("/v1/me/plan", headers=as_("a")).json()
    assert (me["plan"], me["source"], me["features"]) == ("free", None, ["wird"])
    assert me["launch"]["open"] is False and me["launch"]["given"] is True and me["launch"]["ended"] == plans.iso(ended)
    assert me["launch"]["notice"] == {
        "title": {"ar": plans.LAUNCH_END_TEXT["title_ar"], "en": plans.LAUNCH_END_TEXT["title_en"]},
        "message": {"ar": plans.LAUNCH_END_TEXT["message_ar"], "en": plans.LAUNCH_END_TEXT["message_en"]}}
    b = client.get("/v1/me/plan", headers=as_("b")).json()
    assert (b["plan"], b["source"], b["launch"]["given"]) == ("basic", "staff", True)  # their other plan stays
    assert client.get("/v1/me/plan", headers=as_("c")).json()["launch"]["given"] is False  # never had it: not told
    assert client.post("/v1/me/launch", headers=as_("c")).status_code == 410  # none given any more
    assert client.get("/v1/plans").json()["launch"]["open"] is False
    assert plans.who_checks(start("a")).plan == "trial"  # Free now: the trial (payments open in these tests), not Pro

    # ended again, or its text changed: the same end (the apps tell it once)
    with db.connection() as conn:
        staff.set_launch(conn, staff.Launch(open=False, title_ar="  عنوان  ", message_en="Bye"), "salim")
    me = client.get("/v1/me/plan", headers=as_("a")).json()["launch"]
    assert me["ended"] == plans.iso(ended)
    assert me["notice"]["title"] == {"ar": "عنوان", "en": plans.LAUNCH_END_TEXT["title_en"]}
    assert me["notice"]["message"]["en"] == "Bye"
    with db.connection() as conn:
        staff.set_launch(conn, staff.Launch(title_ar=""), "salim")  # empty: the default again
    assert client.get("/v1/plans").json()["launch"]["notice"]["title"]["ar"] == plans.LAUNCH_END_TEXT["title_ar"]

    # open again: the gifts it ended come back (not d's, ended before), and nothing is told
    with db.connection() as conn:
        staff.set_launch(conn, staff.Launch(open=True), "salim")
    me = client.get("/v1/me/plan", headers=as_("a")).json()
    assert (me["plan"], me["source"], me["launch"]["open"], me["launch"]["ended"]) == ("pro", "launch", True, None)
    assert "notice" not in me["launch"]
    assert client.get("/v1/me/plan", headers=as_("d")).json()["plan"] == "free"
    assert client.post("/v1/me/launch", headers=as_("c")).status_code == 200
    with db.connection() as conn:
        assert [r[0] for r in conn.execute("select action from staff_log order by id")] == [
            "launch_end", "launch_text", "launch_text", "launch_open"]

    # over by its date: told so too (its date the end); ended by the staff after it: still its date
    monkeypatch.setattr(plans, "LAUNCH_UNTIL", plans.now() - timedelta(seconds=1))
    got = client.get("/v1/me/plan", headers=as_("a")).json()
    assert (got["plan"], got["launch"]["open"], got["launch"]["ended"]) == ("trial", False, plans.iso(plans.LAUNCH_UNTIL))
    assert got["launch"]["notice"]["title"]["en"] == plans.LAUNCH_END_TEXT["title_en"]
    with db.connection() as conn:
        staff.set_launch(conn, staff.Launch(open=False), "salim")
    assert client.get("/v1/plans").json()["launch"]["ended"] == plans.iso(plans.LAUNCH_UNTIL)
