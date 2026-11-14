"""Paying for a plan with Chargily Pay V2 (EDAHABIA, CIB), from the website (talqin.app/plans, web.talqin.app) and the
GitHub APK; never from the Google Play build. The reader asks for a checkout here; Chargily's page takes the payment
and calls the webhook; the plan starts for a month (or goes on a month more). Changing plan: the unused days of the
plan before become days of the new one, by price. A webhook received twice does nothing more (the checkout's id).

  POST /v1/billing/checkout   {plan, back?} -> {url}: Chargily's page (a signed-in reader)
  POST /v1/billing/chargily   Chargily's webhook, checked by its signature (HMAC-SHA256 of the body, the secret key)
  GET  /v1/staff/income       payments by month (the dashboard)

Settings: CHARGILY_MODE (off: no payment yet; test; live), CHARGILY_SECRET_KEY, CHARGILY_API (by mode:
https://pay.chargily.net/test/api/v2 or https://pay.chargily.net/api/v2; a fake one in tests), BILLING_BACK (where the
reader comes back: https://talqin.app/plans), BILLING_WEBHOOK (https://core.talqin.app/v1/billing/chargily).
"""
import hashlib
import hmac
import json
import os
import urllib.error
import urllib.request
from datetime import timedelta

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel

from . import accounts
from .plans import PAID, PRICES, now
from .recordings import staff

MODE = os.environ.get("CHARGILY_MODE", "off")
KEY = os.environ.get("CHARGILY_SECRET_KEY", "")
API = os.environ.get("CHARGILY_API") or ("https://pay.chargily.net/api/v2" if MODE == "live"
                                         else "https://pay.chargily.net/test/api/v2")
BACK = os.environ.get("BILLING_BACK", "https://talqin.app/plans")
WEBHOOK = os.environ.get("BILLING_WEBHOOK", "https://core.talqin.app/v1/billing/chargily")
BACKS = ("https://talqin.app", "https://web.talqin.app", "talqin://")  # where a reader may be sent back
MONTH = 30  # days a payment buys

router = APIRouter()


def open_now():
    return MODE in ("test", "live") and bool(KEY)


def chargily(path, body):
    """A request to Chargily's API with the secret key: its JSON answer."""
    req = urllib.request.Request(f"{API.rstrip('/')}{path}", data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json",
                                          "Accept": "application/json", "User-Agent": "talqin-core"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise HTTPException(502, f"chargily: HTTP {e.code}") from e
    except OSError as e:
        raise HTTPException(502, f"chargily: {e}") from e


class Checkout(BaseModel):
    plan: str
    back: str = ""
    locale: str = "ar"


@router.post("/v1/billing/checkout")
def checkout(body: Checkout, uid: str = Depends(accounts.reader)):
    if not open_now():
        raise HTTPException(503, "payment opens soon")
    if body.plan not in PAID or body.plan not in PRICES:
        raise HTTPException(422, "no such plan")
    back = body.back if body.back.startswith(BACKS) else BACK
    c = chargily("/checkouts", {
        "amount": PRICES[body.plan], "currency": "dzd", "locale": body.locale if body.locale in ("ar", "en", "fr") else "ar",
        "success_url": back, "failure_url": back, "webhook_endpoint": WEBHOOK,
        "description": f"Talqin {body.plan} ({MONTH} days)", "metadata": {"uid": uid, "plan": body.plan}})
    with accounts.pool.connection() as conn:
        conn.execute("""insert into checkouts (id, uid, plan, amount) values (%s, %s, %s, %s)
                        on conflict (id) do nothing""", (c["id"], uid, body.plan, PRICES[body.plan]))
    return {"url": c["checkout_url"]}


SCHEMA = """
create table if not exists checkouts (
  id text primary key,
  uid text not null,
  plan text not null,
  amount integer not null,
  status text not null default 'pending',
  created timestamptz not null default now(),
  updated timestamptz not null default now());
"""
accounts.more_schema.append(SCHEMA)
# checkouts: each one asked for, and what Chargily said of it (paid, failed, canceled); a paid one is a plan_grants
# row with ref = its id


def signed(body: bytes, signature: str):
    want = hmac.new(KEY.encode(), body, hashlib.sha256).hexdigest()
    return bool(signature) and hmac.compare_digest(want, signature)


def credit(conn, uid, plan, ref, amount, at=None):
    """A month of [plan] from now, paid (checkout [ref]); the days left of another paid plan become days of this one,
    by price; the same plan goes on a month more. Nothing when [ref] was credited already."""
    at = at or now()
    if conn.execute("select 1 from plan_grants where ref = %s", (ref,)).fetchone():
        return False
    running = conn.execute("""select id, plan, ends from plan_grants where uid = %s and source = 'chargily'
                              and starts <= %s and %s < least(ended, ends) order by ends desc""", (uid, at, at)).fetchall()
    starts, extra = at, timedelta(0)
    for gid, p, ends in running:
        if p == plan:
            starts = max(starts, ends)  # the same plan: a month more, after this one
        elif p in PRICES and plan in PRICES:
            left = ends - at  # its value, as days of the new plan
            extra += left * PRICES[p] / PRICES[plan]
            conn.execute("update plan_grants set ended = %s where id = %s", (at, gid))
    conn.execute("""insert into plan_grants (uid, plan, starts, ends, source, ref, amount, note)
                    values (%s, %s, %s, %s, 'chargily', %s, %s, %s)""",
                 (uid, plan, starts, starts + timedelta(days=MONTH) + extra, ref, amount,
                  f"+{round(extra.total_seconds() / 86400, 1)} days from the plan before" if extra else None))
    return True


@router.post("/v1/billing/chargily")
async def webhook(request: Request, signature: str = Header(default="")):
    body = await request.body()
    if not KEY:
        raise HTTPException(503, "no payment here")
    if not signature:
        raise HTTPException(400, "no signature")
    if not signed(body, signature):
        raise HTTPException(403, "not Chargily's signature")
    event = json.loads(body)
    kind, c = event.get("type", ""), event.get("data") or {}
    ref = str(c.get("id", ""))
    with accounts.pool.connection() as conn:
        row = conn.execute("select uid, plan, amount from checkouts where id = %s", (ref,)).fetchone()
        if row is None:
            return {"ok": True, "known": False}  # not one of ours
        uid, plan, amount = row
        state = {"checkout.paid": "paid", "checkout.failed": "failed", "checkout.canceled": "canceled"}.get(kind)
        if state:
            conn.execute("update checkouts set status = %s, updated = now() where id = %s", (state, ref))
        if state == "paid":
            if int(c.get("amount", 0)) < amount:
                raise HTTPException(422, "paid less than the plan's price")
            credit(conn, uid, plan, ref, amount)
    return {"ok": True}


@router.get("/v1/staff/income", dependencies=[Depends(staff)])
def income():
    """Payments by month (Algeria time), by plan: how many and how much."""
    with accounts.pool.connection() as conn:
        rows = conn.execute("""select to_char(created at time zone 'Africa/Algiers', 'YYYY-MM') as month, plan, count(*),
                               sum(amount) from plan_grants where source = 'chargily' group by 1, 2 order by 1 desc, 2""").fetchall()
    months = {}
    for m, plan, n, total in rows:
        x = months.setdefault(m, {"month": m, "payments": 0, "dzd": 0, "plans": {}})
        x["payments"] += n
        x["dzd"] += int(total or 0)
        x["plans"][plan] = {"payments": n, "dzd": int(total or 0)}
    return {"months": list(months.values())}
