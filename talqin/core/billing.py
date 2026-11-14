"""Paying for a plan with Chargily Pay V2 (EDAHABIA, CIB), from the website (talqin.app/plans, web.talqin.app) and the
GitHub APK; never from the Google Play build. The reader asks for a checkout here; Chargily's page takes the payment
and calls the webhook; the plan starts. A payment buys 30 days:
  new       no paid plan now: from now
  extend    the same plan: 30 days more, after the ones paid
  upgrade   a higher plan: from now; the unused days of the lower one (by its price) come off the price (at least
            CHARGILY_MIN), and it ends now
  later     a lower plan: after the higher one ends
A webhook received twice does nothing more (the checkout's id).

  GET  /v1/billing/quotes     what each plan costs the reader now, and what it gives: [{plan, price, kind, starts, ends,
                              credit}]
  POST /v1/billing/checkout   {plan, back?} -> {url}: Chargily's page (a signed-in reader), at the quote's price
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
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel

from . import accounts
from .plans import ORDER, PAID, PRICES, iso, now
from .recordings import staff

MODE = os.environ.get("CHARGILY_MODE", "off")
KEY = os.environ.get("CHARGILY_SECRET_KEY", "")
API = os.environ.get("CHARGILY_API") or ("https://pay.chargily.net/api/v2" if MODE == "live"
                                         else "https://pay.chargily.net/test/api/v2")
BACK = os.environ.get("BILLING_BACK", "https://talqin.app/plans")
WEBHOOK = os.environ.get("BILLING_WEBHOOK", "https://core.talqin.app/v1/billing/chargily")
BACKS = ("https://talqin.app", "https://web.talqin.app", "talqin://")  # where a reader may be sent back
MONTH = 30  # days a payment buys
MIN_CHARGE = int(os.environ.get("CHARGILY_MIN", "50"))  # the smallest payment taken, in dinars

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


def paid_plans(conn, uid, at):
    """The reader's paid plans running or to come: [(id, plan, starts, ends)]."""
    return conn.execute("""select id, plan, starts, least(ended, ends) from plan_grants where uid = %s
                           and source = 'chargily' and %s < least(ended, ends) order by starts""", (uid, at)).fetchall()


def quote(conn, uid, plan, at=None):
    """What paying for [plan] now costs and gives (the module's kinds): {plan, price, kind, starts, ends, credit}."""
    at = at or now()
    full, day = PRICES[plan], timedelta(days=1)
    grants = paid_plans(conn, uid, at)
    running = [g for g in grants if g[2] <= at]
    best = max(running, key=lambda g: ORDER[g[1]]) if running else None
    same = [g for g in grants if g[1] == plan]
    if best is None and not same:
        kind, starts, price, extra = "new", at, full, timedelta(0)
    elif best is not None and ORDER[plan] > ORDER[best[1]]:
        lower = [g for g in grants if ORDER[g[1]] < ORDER[plan]]
        credit = sum(PRICES.get(p, 0) * (e - max(s, at)) / (MONTH * day) for _, p, s, e in lower)
        price = max(MIN_CHARGE, round(full - credit))
        left = max(0.0, credit - (full - price))  # more than the price: as days of the new plan
        kind, starts, extra = "upgrade", at, left / full * MONTH * day
        return {"plan": plan, "price": price, "kind": kind, "starts": iso(starts),
                "ends": iso(starts + MONTH * day + extra), "credit": round(credit)}
    elif same:
        kind, starts, price, extra = "extend", max(e for *_, e in same), full, timedelta(0)
    else:  # a lower plan than the one running: after it
        kind, starts, price, extra = "later", max(e for *_, e in grants), full, timedelta(0)
    return {"plan": plan, "price": price, "kind": kind, "starts": iso(starts), "ends": iso(starts + MONTH * day + extra),
            "credit": 0}


@router.get("/v1/billing/quotes")
def quotes(uid: str = Depends(accounts.reader)):
    with accounts.pool.connection() as conn:
        return {"quotes": [quote(conn, uid, p) for p in PAID if p in PRICES], "open": open_now()}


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
    with accounts.pool.connection() as conn:
        q = quote(conn, uid, body.plan)
    c = chargily("/checkouts", {
        "amount": q["price"], "currency": "dzd", "locale": body.locale if body.locale in ("ar", "en", "fr") else "ar",
        "success_url": back, "failure_url": back, "webhook_endpoint": WEBHOOK,
        "description": f"Talqin {body.plan} ({q['kind']}, {MONTH} days)",
        "metadata": {"uid": uid, "plan": body.plan, "kind": q["kind"]}})
    with accounts.pool.connection() as conn:
        conn.execute("""insert into checkouts (id, uid, plan, amount, kind) values (%s, %s, %s, %s, %s)
                        on conflict (id) do nothing""", (c["id"], uid, body.plan, q["price"], q["kind"]))
    return {"url": c["checkout_url"], "price": q["price"], "kind": q["kind"]}


SCHEMA = """
create table if not exists checkouts (
  id text primary key,
  uid text not null,
  plan text not null,
  amount integer not null,
  status text not null default 'pending',
  created timestamptz not null default now(),
  updated timestamptz not null default now());
alter table checkouts add column if not exists kind text;
"""
accounts.more_schema.append(SCHEMA)
# checkouts: each one asked for, and what Chargily said of it (paid, failed, canceled); a paid one is a plan_grants
# row with ref = its id


def signed(body: bytes, signature: str):
    want = hmac.new(KEY.encode(), body, hashlib.sha256).hexdigest()
    return bool(signature) and hmac.compare_digest(want, signature)


def credit(conn, uid, plan, ref, amount, at=None):
    """[plan] paid (checkout [ref]): 30 days as the quote says now (new, extend, upgrade: the lower plans end now,
    later). Nothing when [ref] was credited already."""
    at = at or now()
    if conn.execute("select 1 from plan_grants where ref = %s", (ref,)).fetchone():
        return False
    q = quote(conn, uid, plan, at)
    if q["kind"] == "upgrade":
        conn.execute("""update plan_grants set ended = %s where uid = %s and source = 'chargily' and %s < least(ended, ends)
                        and plan = any(%s)""", (at, uid, at, [p for p in PAID if ORDER[p] < ORDER[plan]]))
    starts = datetime.fromisoformat(q["starts"])
    conn.execute("""insert into plan_grants (uid, plan, starts, ends, source, ref, amount, note)
                    values (%s, %s, %s, %s, 'chargily', %s, %s, %s)""",
                 (uid, plan, starts, datetime.fromisoformat(q["ends"]), ref, amount,
                  f"{q['kind']}" + (f", {q['credit']} DA of the plan before" if q["credit"] else "")))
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
