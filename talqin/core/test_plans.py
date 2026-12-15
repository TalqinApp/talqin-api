"""What readers may do (plans.py), on a real PostgreSQL: everything, and an hour of mistake checking a day (Algeria's
days), the staff's extra minutes, who may check, and what the apps from when there were plans are told.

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
    accounts.open_db()
    with accounts.pool.connection() as conn:
        conn.execute("truncate readers, readers_gone, usage, quota, staff_log cascade")
    yield accounts.pool
    accounts.close_db()


@pytest.fixture
def client(db):
    app = FastAPI()
    app.include_router(accounts.router)
    app.include_router(plans.router)
    return TestClient(app)


def use(pool, uid, at=MON):
    with pool.connection() as conn:
        return plans.use_of(conn, uid, at)


def test_an_hour_a_day(db):
    assert use(db, "a").left == 3600
    plans.spend("a", 60, 600, at=MON)
    plans.spend("a", 50, 900, at=MON + timedelta(hours=2))
    u = use(db, "a")
    assert (u.words, u.seconds, u.left) == (110, 1500, 2100)
    assert u.resets() == datetime(2026, 11, 17, 0, 0, tzinfo=DZ)
    plans.spend("a", 0, 9999, at=MON)
    assert use(db, "a").left == 0
    assert use(db, "b").left == 3600  # each account its own


def test_the_day_is_algerias(db):
    night = datetime(2026, 11, 16, 23, 30, tzinfo=DZ)  # 22:30 UTC
    plans.spend("a", 1, 3600, at=night)
    assert use(db, "a", night).left == 0
    assert use(db, "a", night + timedelta(hours=1)).left == 3600  # 00:30 in Algeria: a new day (23:30 UTC, the same)


def test_the_staffs_extra_minutes(db):
    with db.connection() as conn:
        conn.execute("insert into quota (uid, extra_minutes_day, until) values ('a', 30, %s)", (MON + timedelta(days=2),))
    assert use(db, "a").left == 90 * 60
    assert use(db, "a", MON + timedelta(days=3)).left == 3600  # until: over
    with db.connection() as conn:
        conn.execute("update quota set unlimited = true, until = null where uid = 'a'")
    assert use(db, "a").left is None


def test_what_the_apps_are_told(client, db):
    assert client.get("/v1/me/plan").status_code == 401
    plans.spend("a", 10, 900)
    j = client.get("/v1/me/plan", headers=as_("a")).json()
    assert j["plan"] == "free" and {"checking", "memorization", "challenges", "mistake_stats"} <= set(j["features"])
    assert j["limits"]["minutes_day"] == 60 and j["used"]["minutes_today"] == 15 and j["left"]["minutes"] == 45
    assert j["left"]["hours"] == 0.75 and j["left"]["words"] is None  # the apps from when there were plans
    assert j["checking_now"] is False  # no line here
    # those apps ask nobody to get the gift (it is open, and given), and tell nobody that it ended
    assert j["launch"]["open"] and j["launch"]["given"] and j["launch"]["ended"] is None
    assert client.post("/v1/me/launch", headers=as_("a")).json()["features"] == j["features"]
    p = client.get("/v1/plans").json()
    assert p["plans"] == [] and p["payments"]["open"] is False and p["trial"]["days"] == 0


def test_everything_is_open_to_every_app(client, db):
    for headers in ({**as_("a"), "X-Talqin-App": "1.3.0"}, as_("a")):
        for kind in ("plans", "wird", "challenges", "bookmarks"):
            assert client.get(f"/v1/me/docs/{kind}", headers=headers).status_code == 200
        assert client.post("/v1/me/sessions", headers=headers, json={"sessions": []}).status_code == 200


def start(uid=None, device="a1" * 16):
    s = {"type": "start", "check": True, "app": "1.3.0", "device": device, "platform": "android"}
    if uid:
        s["auth"] = token(uid)
    return s


def test_who_may_check(db):
    assert plans.who_checks(start()) == "sign-in"
    w = plans.who_checks(start("a"))
    assert w.who == "a" and w.rank == 0 and w.left_s == 3600
    # only on the device holding the account's place (another phone: signed out there), and a device must be named
    assert plans.who_checks(start("a", device="b" * 32)) == "sign-in"
    assert plans.who_checks(start("a", device=None)) == "sign-in"
    w.spent(100, 3600)
    w = plans.who_checks(start("a"))
    assert w.left_s == 0 and w.resets  # the relay says "limit", and when it comes back


def test_deleting_an_account(db):
    """What it used goes, and what is left of it in the tables of when there were plans, where a database has them."""
    for old_tables in (False, True):
        with db.connection() as conn:
            conn.execute("insert into readers (uid) values ('a')")
            conn.execute("insert into quota (uid) values ('a')")
            conn.execute("delete from readers_gone")
            if old_tables:
                conn.execute("create table if not exists plan_grants (uid text)")
                conn.execute("insert into plan_grants values ('a'), ('b')")
        plans.spend("a", 1, 1)
        accounts.delete_reader("a")
        with db.connection() as conn:
            assert conn.execute("select count(*) from usage").fetchone()[0] == 0
            assert conn.execute("select count(*) from quota").fetchone()[0] == 0
            if old_tables:
                assert conn.execute("select uid from plan_grants").fetchall() == [("b",)]
                conn.execute("drop table plan_grants")
