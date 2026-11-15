"""The devices' statistics (devices.py), on a real PostgreSQL: each install kept once by its id, linked to a reader
only with their valid sign-in, its counts never going back, and the totals and a reader's devices read by the
dashboard with its key only.

Run:  TALQIN_TEST_DATABASE=postgresql://talqin:test@127.0.0.1:55432/talqin python -m pytest talqin/core/test_devices.py
"""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from . import accounts, devices, recordings
from .test_accounts import KEY, URL, as_

STAFF = {"Authorization": "Bearer staff-key-of-the-test"}
PHONE, BROWSER = "a" * 32, "b" * 32


@pytest.fixture
def client(monkeypatch):
    if not URL:
        pytest.skip("no TALQIN_TEST_DATABASE")
    monkeypatch.setattr(accounts, "signing_key", lambda t: KEY.public_key())
    monkeypatch.setattr(accounts, "DATABASE", URL)
    monkeypatch.setattr(recordings, "STAFF_TOKEN", "staff-key-of-the-test")
    accounts.open_db()
    with accounts.pool.connection() as conn:
        conn.execute("truncate readers, readers_gone, devices cascade")
    app = FastAPI()
    app.include_router(accounts.router)
    app.include_router(devices.router)
    yield TestClient(app)
    accounts.close_db()


def device(**kw):
    return {"platform": "android", "model": "samsung SM-A515F", "os": "Android 14", "app": "1.1.0", "ear": "ready",
            "speed": 12.5, **kw}


def test_kept_once_and_linked_only_by_a_valid_sign_in(client):
    assert client.put(f"/v1/devices/{PHONE}", json=device()).json() == {"kept": True}  # a guest
    assert client.put("/v1/devices/not-an-id", json=device()).status_code == 422
    assert client.put(f"/v1/devices/{PHONE}", json=device(platform="toaster")).status_code == 422
    assert client.put(f"/v1/devices/{PHONE}", json=device(), headers={"Authorization": "Bearer nope"}).status_code == 401
    client.put(f"/v1/devices/{PHONE}", json=device(on_device=3), headers=as_("reader-a"))  # signed in later
    client.put(f"/v1/devices/{PHONE}", json=device(on_device=2, speed=0))  # an older count, no speed measured: kept
    client.put(f"/v1/devices/{BROWSER}", json=device(platform="web", os="Chrome", ear="slow", speed=1.2, on_server=4),
               headers=as_("reader-a"))
    with accounts.pool.connection() as conn:
        rows = conn.execute("select id, uid, speed, on_device, on_server from devices order by id").fetchall()
    assert rows == [(PHONE, "reader-a", 12.5, 3, 0), (BROWSER, "reader-a", 1.2, 0, 4)]


def test_the_dashboard_reads_totals_and_a_readers_devices(client):
    client.put(f"/v1/devices/{PHONE}", json=device(on_device=5, on_server=1, seconds=600), headers=as_("reader-a"))
    client.put(f"/v1/devices/{BROWSER}", json=device(platform="web", model="firefox", ear="slow", speed=1.2,
                                                     on_server=4, seconds=300))  # a guest's
    assert client.get("/v1/staff/devices/stats").status_code == 401
    got = {p["platform"]: p for p in client.get("/v1/staff/devices/stats", headers=STAFF).json()["platforms"]}
    assert (got["android"]["devices"], got["android"]["follow_on_device"], got["android"]["median_speed"]) == (1, 1, 12.5)
    assert (got["android"]["recitations_on_device"], got["android"]["recitations_on_server"]) == (5, 1)
    assert (got["web"]["too_slow"], got["web"]["recitations_on_server"]) == (1, 4)
    assert (got["android"]["guests"], got["android"]["minutes"], got["web"]["guests"], got["web"]["guest_minutes"]) == (
        0, 10, 1, 5)
    assert client.get("/v1/staff/devices/stats", headers=STAFF).json()["too_slow"] == [
        {"model": "firefox", "platform": "web", "devices": 1, "speed": 1.2}]
    mine = client.get("/v1/staff/devices?uid=reader-a,reader-b", headers=STAFF).json()["devices"]
    assert [(d["uid"], d["model"], d["on_device"]) for d in mine] == [("reader-a", "samsung SM-A515F", 5)]  # not the guest's
    # deleting the account: the device stays for the statistics, linked to no one
    client.delete("/v1/me", headers=as_("reader-a"))
    assert client.get("/v1/staff/devices?uid=reader-a", headers=STAFF).json()["devices"] == []
    with accounts.pool.connection() as conn:
        assert conn.execute("select count(*) from devices where uid is null").fetchone()[0] == 2
