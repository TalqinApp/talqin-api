"""Paying for a plan (billing.py), on a real PostgreSQL, with Chargily faked: no payment before the keys; a checkout
for a signed-in reader; the webhook only with Chargily's signature; a month of the plan, once per checkout; changing
plan keeps the days paid; the income by month.

Run:  TALQIN_TEST_DATABASE=postgresql://talqin:test@127.0.0.1:55432/talqin python -m pytest talqin/core/test_billing.py
"""
import hashlib
import hmac
import json
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from . import accounts, billing, fake_chargily, plans, recordings
from .test_accounts import KEY, URL, as_

SECRET = "test_sk_fake"
REAL_CHARGILY = billing.chargily  # the real request (the fixture puts a fake in its place)


@pytest.fixture
def client(monkeypatch):
    if not URL:
        pytest.skip("no TALQIN_TEST_DATABASE")
    monkeypatch.setattr(accounts, "signing_key", lambda t: KEY.public_key())
    monkeypatch.setattr(accounts, "DATABASE", URL)
    monkeypatch.setattr(recordings, "STAFF_TOKEN", "staff-key")
    monkeypatch.setattr(billing, "MODE", "live")  # (test mode: only testers, test_security.py)
    # the sums below are worked out with these prices (the real ones are a setting)
    old = {"basic": 300, "medium": 750, "pro": 850}
    monkeypatch.setattr(plans, "PRICES", old)
    monkeypatch.setattr(billing, "PRICES", old)
    monkeypatch.setattr(billing, "KEY", SECRET)
    asked = []

    def fake_chargily(path, body):  # Chargily's API, as it answers a new checkout
        asked.append((path, body))
        cid = f"01hj{len(asked):04d}"
        return {"id": cid, "status": "pending", "checkout_url": f"https://pay.chargily.dz/test/checkouts/{cid}/pay"}

    monkeypatch.setattr(billing, "chargily", fake_chargily)
    accounts.open_db()
    with accounts.pool.connection() as conn:
        conn.execute("truncate readers, readers_gone, plan_grants, trials, usage, quota, staff_log, checkouts cascade")
    app = FastAPI()
    app.include_router(billing.router)
    app.include_router(plans.router)
    c = TestClient(app)
    c.asked = asked
    yield c
    accounts.close_db()


def hook(client, cid, kind="checkout.paid", amount=850, secret=SECRET, signature=None):
    body = json.dumps({"id": "evt_1", "entity": "event", "livemode": "false", "type": kind,
                       "data": {"id": cid, "entity": "checkout", "amount": amount, "status": kind.split(".")[1]}}).encode()
    sig = signature if signature is not None else hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post("/v1/billing/chargily", content=body, headers={"signature": sig} if sig else {})


def buy(client, uid, plan):
    r = client.post("/v1/billing/checkout", headers=as_(uid), json={"plan": plan, "back": "https://talqin.app/plans"})
    assert r.status_code == 200, r.text
    return r.json()["url"].split("/")[-2]


def test_no_payment_before_the_keys(client, monkeypatch):
    monkeypatch.setattr(billing, "MODE", "off")
    r = client.post("/v1/billing/checkout", headers=as_("a"), json={"plan": "pro"})
    assert (r.status_code, r.json()["detail"]) == (503, "payment opens soon")


def test_a_checkout(client):
    assert client.post("/v1/billing/checkout", json={"plan": "pro"}).status_code == 401
    assert client.post("/v1/billing/checkout", headers=as_("a"), json={"plan": "gold"}).status_code == 422
    cid = buy(client, "a", "pro")
    path, body = client.asked[-1]
    assert path == "/checkouts" and body["amount"] == 850 and body["currency"] == "dzd"
    assert body["metadata"] == {"uid": "a", "plan": "pro", "kind": "new"} and body["success_url"] == "https://talqin.app/plans"
    client.post("/v1/billing/checkout", headers=as_("a"), json={"plan": "basic", "back": "https://evil.example"})
    assert client.asked[-1][1]["success_url"] == billing.BACK  # only our own pages
    assert cid


def test_the_webhook_only_from_chargily_and_once(client):
    cid = buy(client, "a", "pro")
    assert hook(client, cid, signature="").status_code == 400
    assert hook(client, cid, secret="another key").status_code == 403
    assert hook(client, cid).status_code == 200
    assert hook(client, cid).status_code == 200  # again: nothing more
    with accounts.pool.connection() as conn:
        rows = conn.execute("select plan, source, amount, ends - starts from plan_grants where uid = 'a'").fetchall()
        assert rows == [("pro", "chargily", 850, timedelta(days=30))]
        assert conn.execute("select status from checkouts where id = %s", (cid,)).fetchone()[0] == "paid"
    assert client.get("/v1/me/plan", headers=as_("a")).json()["plan"] == "pro"


def test_failed_and_short_payments_give_nothing(client):
    cid = buy(client, "a", "medium")
    assert hook(client, cid, kind="checkout.failed").status_code == 200
    assert hook(client, buy(client, "a", "medium"), amount=100).status_code == 422
    assert hook(client, "not-ours").json()["known"] is False
    with accounts.pool.connection() as conn:
        assert conn.execute("select count(*) from plan_grants").fetchone()[0] == 0


def test_more_of_the_same_upgrades_and_later(client):
    hook(client, buy(client, "a", "medium"), amount=750)
    q = {x["plan"]: x for x in client.get("/v1/billing/quotes", headers=as_("a")).json()["quotes"]}
    assert (q["medium"]["kind"], q["medium"]["price"]) == ("extend", 750)
    assert q["basic"]["kind"] == "later" and q["pro"]["kind"] == "upgrade"
    assert q["pro"]["price"] == 850 - 750 + 0  # 30 days of Medium unused: all of it off the price (at least the minimum)
    hook(client, buy(client, "a", "medium"), amount=750)  # 30 days more, after the first
    with accounts.pool.connection() as conn:
        assert conn.execute("select max(ends) - min(starts) from plan_grants where uid = 'a'").fetchone()[0] == timedelta(days=60)
        conn.execute("update plan_grants set starts = starts - interval '40 days', ends = ends - interval '40 days'"
                     " where uid = 'a'")  # 20 days of Medium left
    q = {x["plan"]: x for x in client.get("/v1/billing/quotes", headers=as_("a")).json()["quotes"]}
    assert q["pro"]["kind"] == "upgrade" and q["pro"]["credit"] == 500 and q["pro"]["price"] == 350
    hook(client, buy(client, "a", "pro"), amount=350)
    with accounts.pool.connection() as conn:
        pro = conn.execute("select ends - starts, amount from plan_grants where uid = 'a' and plan = 'pro'").fetchone()
        medium_left = conn.execute("select count(*) from plan_grants where uid = 'a' and plan = 'medium' and "
                                   "least(ended, ends) > now()").fetchone()[0]
    assert pro == (timedelta(days=30), 350) and medium_left == 0  # Medium ends now; Pro 30 days from now
    assert client.get("/v1/me/plan", headers=as_("a")).json()["plan"] == "pro"


def test_more_credit_than_the_price_becomes_days(client):
    for _ in range(3):  # 90 days of Basic (900 DA) bought ahead
        hook(client, buy(client, "b", "basic"), amount=300)
    q = {x["plan"]: x for x in client.get("/v1/billing/quotes", headers=as_("b")).json()["quotes"]}
    assert q["pro"]["price"] == billing.MIN_CHARGE  # the least Chargily takes
    hook(client, buy(client, "b", "pro"), amount=billing.MIN_CHARGE)
    with accounts.pool.connection() as conn:
        days = conn.execute("select ends - starts from plan_grants where uid = 'b' and plan = 'pro'").fetchone()[0]
    assert days > timedelta(days=30)  # the rest of the 900 DA as more days of Pro


def test_income(client, monkeypatch):
    monkeypatch.setattr(billing, "MODE", "test")
    monkeypatch.setattr(billing, "may_pay", lambda conn, uid: True)  # a tester
    hook(client, buy(client, "t", "pro"), amount=850)  # Chargily's test mode: no money, apart
    monkeypatch.setattr(billing, "MODE", "live")
    hook(client, buy(client, "a", "pro"))
    hook(client, buy(client, "b", "basic"))
    assert client.get("/v1/staff/income").status_code == 401
    got = client.get("/v1/staff/income", headers={"Authorization": "Bearer staff-key"}).json()
    m = got["months"][0]
    assert (m["payments"], m["dzd"], m["plans"]["pro"]) == (2, 1150, {"payments": 1, "dzd": 850})
    assert got["test"] == {"payments": 1, "dzd": 850}


def serve(app):
    """An app served over HTTP on this computer, in a thread: its port."""
    import threading
    import time

    import uvicorn
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.02)
    return server, server.servers[0].sockets[0].getsockname()[1]


def test_the_whole_way_through_the_fake_chargily(client, monkeypatch):
    """Over HTTP: core asks the fake Chargily for a checkout, "pay" is pressed on its page, its signed webhook reaches
    core, the plan starts, and the reader is sent back."""
    import http.client
    from urllib.parse import urlsplit
    monkeypatch.setattr(fake_chargily, "KEY", SECRET)
    core_app = FastAPI()
    core_app.include_router(billing.router)
    fake, fake_port = serve(fake_chargily.app)
    core, core_port = serve(core_app)
    try:
        monkeypatch.setattr(billing, "chargily", REAL_CHARGILY)
        monkeypatch.setattr(billing, "API", f"http://127.0.0.1:{fake_port}")
        monkeypatch.setattr(billing, "WEBHOOK", f"http://127.0.0.1:{core_port}/v1/billing/chargily")
        url = client.post("/v1/billing/checkout", headers=as_("a"), json={"plan": "basic"}).json()["url"]
        page = urlsplit(url)
        conn = http.client.HTTPConnection(page.hostname, page.port, timeout=10)
        conn.request("GET", page.path)
        assert "300 DZD" in conn.getresponse().read().decode()
        conn.request("POST", f"{page.path}/paid")
        r = conn.getresponse()
        assert (r.status, r.getheader("location")) == (303, billing.BACK)
        assert client.get("/v1/me/plan", headers=as_("a")).json()["plan"] == "basic"
    finally:
        fake.should_exit = core.should_exit = True
