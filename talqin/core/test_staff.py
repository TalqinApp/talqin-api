"""The staff's tools for the plans (staff.py), on a real PostgreSQL: only with the staff's key; give a plan for a time,
end it (a paid one only when said), extra quota, the trial again, the readers with a plan, and the log of it all.

Run:  TALQIN_TEST_DATABASE=postgresql://talqin:test@127.0.0.1:55432/talqin python -m pytest talqin/core/test_staff.py
"""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from . import accounts, plans, recordings, staff
from .test_accounts import KEY, URL

STAFF = {"Authorization": "Bearer staff-key", "X-Staff-User": "salim"}


@pytest.fixture
def client(monkeypatch):
    if not URL:
        pytest.skip("no TALQIN_TEST_DATABASE")
    monkeypatch.setattr(accounts, "signing_key", lambda t: KEY.public_key())
    monkeypatch.setattr(accounts, "DATABASE", URL)
    monkeypatch.setattr(plans, "trial_on", lambda: True)  # payments open: the trial as it is then
    monkeypatch.setattr(recordings, "STAFF_TOKEN", "staff-key")
    accounts.open_db()
    with accounts.pool.connection() as conn:
        conn.execute("truncate readers, readers_gone, plan_grants, trials, usage, quota, staff_log cascade")
        conn.execute("insert into readers (uid, email, name) values ('a', 'amina@example.com', 'Amina'), "
                     "('b', 'bilal@example.com', 'Bilal')")
    app = FastAPI()
    app.include_router(staff.router)
    yield TestClient(app)
    accounts.close_db()


def test_only_with_the_staff_key(client):
    assert client.get("/v1/staff/readers").status_code == 401
    assert client.get("/v1/staff/readers", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/v1/staff/readers?q=amina", headers=STAFF).json()["readers"][0]["plan"] == "free"


def test_give_end_and_the_log(client):
    d = client.post("/v1/staff/readers/a/grants", headers=STAFF, json={"plan": "pro", "days": 30, "note": "tester"}).json()
    assert d["plan"]["plan"] == "pro" and d["grants"][0]["running"] and d["grants"][0]["by"] == "salim"
    assert d["log"][0]["action"] == "give" and d["log"][0]["by"] == "salim"
    assert client.post("/v1/staff/readers/a/grants", headers=STAFF, json={"plan": "gold", "days": 3}).status_code == 422
    assert client.post("/v1/staff/readers/a/grants", headers=STAFF, json={"plan": "basic"}).status_code == 422
    assert client.post("/v1/staff/readers/zz/grants", headers=STAFF, json={"plan": "basic", "days": 3}).status_code == 404
    assert client.get("/v1/staff/plans", headers=STAFF).json()["readers"] == [
        {"uid": "a", "email": "amina@example.com", "name": "Amina", "plan": "pro", "ends": d["plan"]["ends"]}]
    gid = d["grants"][0]["id"]
    d = client.delete(f"/v1/staff/grants/{gid}", headers=STAFF).json()
    assert d["plan"]["plan"] == "free" and not d["grants"][0]["running"] and d["log"][0]["action"] == "end"
    assert client.get("/v1/staff/plans", headers=STAFF).json()["readers"] == []


def test_a_paid_plan_ends_only_when_said(client):
    with accounts.pool.connection() as conn:
        gid = conn.execute("""insert into plan_grants (uid, plan, starts, ends, source, ref, amount) values ('b', 'medium',
                              now() - interval '1 day', now() + interval '29 days', 'chargily', 'ch_1', 750)
                              returning id""").fetchone()[0]
    assert client.delete(f"/v1/staff/grants/{gid}", headers=STAFF).status_code == 409
    assert client.get("/v1/staff/readers/b/plan", headers=STAFF).json()["plan"]["plan"] == "medium"
    assert client.delete(f"/v1/staff/grants/{gid}?paid=yes", headers=STAFF).json()["plan"]["plan"] == "free"


def test_quota_and_the_trial_again(client):
    client.post("/v1/staff/readers/a/grants", headers=STAFF, json={"plan": "basic", "days": 30})
    d = client.put("/v1/staff/readers/a/quota", headers=STAFF, json={"extra_words_day": 50, "note": "a big test"}).json()
    assert d["plan"]["limits"]["words_day"] == 150 and d["quota"]["extra_words_day"] == 50
    d = client.put("/v1/staff/readers/a/quota", headers=STAFF, json={"unlimited": True}).json()
    assert d["plan"]["limits"] == {"words_day": None, "hours_week": None}
    d = client.delete("/v1/staff/readers/a/quota", headers=STAFF).json()
    assert d["quota"] is None and d["plan"]["limits"]["words_day"] == 100
    with accounts.pool.connection() as conn:
        conn.execute("insert into trials (uid, phone, started) values ('b', 'p', now() - interval '20 days')")
    assert client.get("/v1/staff/readers/b/plan", headers=STAFF).json()["plan"]["trial"]["available"] is False
    d = client.post("/v1/staff/readers/b/trial/reset", headers=STAFF).json()
    assert d["trial"] is None and d["plan"]["trial"]["available"] is True and d["log"][0]["action"] == "trial-reset"
    actions = [x["action"] for x in client.get("/v1/staff/readers/a/plan", headers=STAFF).json()["log"]]
    assert actions == ["quota-removed", "quota", "quota", "give"]


def test_on_the_server(client, capsys):
    staff._cli(["give", "amina@example.com", "medium", "10", "tester"])
    assert "now medium" in capsys.readouterr().out
    staff._cli(["plans"])
    out = capsys.readouterr().out
    assert "medium" in out and "amina@example.com" in out
    staff._cli(["unlimited", "a", "5"])
    staff._cli(["show", "a"])
    out = capsys.readouterr().out
    assert '"unlimited": true' in out and '"by": "server"' in out


def test_an_email_of_two_accounts_finds_the_one_seen_last(client):
    # a Google account deleted and signed in again is a new uid with the same email
    with accounts.pool.connection() as conn:
        conn.execute("""insert into readers (uid, email, seen) values ('old', 'twice@example.com', now() - interval '1 hour'),
                        ('new', 'Twice@example.com', now())""")
        assert staff.find(conn, "twice@example.com") == "new"
        assert staff.find(conn, "old") == "old"  # by its uid, still
