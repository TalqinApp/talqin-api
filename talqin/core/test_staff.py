"""The staff's tools for a reader's mistake checking (staff.py), on a real PostgreSQL: only with the staff's key; more
minutes a day, no limit, the usual again, what was used, and the log of it all.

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
    monkeypatch.setattr(recordings, "STAFF_TOKEN", "staff-key")
    accounts.open_db()
    with accounts.pool.connection() as conn:
        conn.execute("truncate readers, readers_gone, usage, quota, staff_log cascade")
        conn.execute("insert into readers (uid, email, name) values ('a', 'amina@example.com', 'Amina'), "
                     "('b', 'bilal@example.com', 'Bilal')")
    app = FastAPI()
    app.include_router(staff.router)
    yield TestClient(app)
    accounts.close_db()


def test_only_with_the_staff_key(client):
    assert client.get("/v1/staff/readers").status_code == 401
    assert client.put("/v1/staff/readers/a/quota", json={"unlimited": True}).status_code == 401


def test_a_readers_minutes(client):
    plans.spend("a", 20, 600)
    assert client.get("/v1/staff/readers?q=amina", headers=STAFF).json()["readers"][0]["minutes_today"] == 10
    d = client.get("/v1/staff/readers/a/use", headers=STAFF).json()
    assert (d["today"]["limit"], d["today"]["used"], d["today"]["left"], d["quota"]) == (60, 10, 50, None)
    assert d["usage"][0]["minutes"] == 10
    d = client.put("/v1/staff/readers/a/quota", headers=STAFF, json={"extra_minutes_day": 30, "note": "a teacher"}).json()
    assert d["today"]["limit"] == 90 and d["quota"]["by"] == "salim" and d["log"][0]["action"] == "quota"
    d = client.put("/v1/staff/readers/a/quota", headers=STAFF, json={"unlimited": True}).json()
    assert d["today"]["limit"] is None and d["today"]["left"] is None
    d = client.delete("/v1/staff/readers/a/quota", headers=STAFF).json()
    assert d["quota"] is None and d["today"]["limit"] == 60
    assert [x["action"] for x in d["log"]] == ["quota-removed", "quota", "quota"]
    assert client.put("/v1/staff/readers/zz/quota", headers=STAFF, json={}).status_code == 404


def test_on_the_server(client, capsys):
    staff._cli(["more", "amina@example.com", "45", "10"])
    staff._cli(["show", "a"])
    assert '"extra_minutes_day": 45' in capsys.readouterr().out
    staff._cli(["unlimited", "a", "5"])
    staff._cli(["show", "a"])
    out = capsys.readouterr().out
    assert '"unlimited": true' in out and '"by": "server"' in out
    staff._cli(["usual", "a"])
    staff._cli(["show", "a"])
    assert '"quota": null' in capsys.readouterr().out


def test_an_email_of_two_accounts_finds_the_one_seen_last(client):
    # a Google account deleted and signed in again is a new uid with the same email
    with accounts.pool.connection() as conn:
        conn.execute("""insert into readers (uid, email, seen) values ('old', 'twice@example.com', now() - interval '1 hour'),
                        ('new', 'Twice@example.com', now())""")
        assert staff.find(conn, "twice@example.com") == "new"
        assert staff.find(conn, "old") == "old"  # by its uid, still
