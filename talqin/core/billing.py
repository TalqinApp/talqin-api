"""Paying for a plan with Chargily Pay V2 (EDAHABIA, CIB), from the website (talqin.app/plans, web.talqin.app) and the
GitHub APK; never from the Google Play build. The reader asks for a checkout here; Chargily's page takes the payment
and calls the webhook; the plan starts. A payment buys 30 days:
  new       no paid plan now: from now
  extend    the same plan: 30 days more, after the ones paid
  upgrade   a higher plan: from now; the unused days of the lower one (by its price) come off the price (at least
            CHARGILY_MIN), and it ends now
  later     a lower plan: after the higher one ends
A webhook received twice does nothing more (the checkout's id). A checkout's quote holds when it is paid within 2 hours
and the reader's paid plans have not changed since (another payment, say); else, when it paid less than the plan costs
now, what was paid buys days of the plan at its full price (two upgrades paid at the upgrade price: the second one
gives days for what it paid, not another month).

  GET  /v1/billing/quotes     what each plan costs the reader now, and what it gives: [{plan, price, kind, starts, ends,
                              credit}]
  POST /v1/billing/checkout   {plan, back?} -> {url}: Chargily's page (a signed-in reader), at the quote's price
  POST /v1/billing/chargily   Chargily's webhook, checked by its signature (HMAC-SHA256 of the body, the secret key)
  GET  /v1/staff/income       payments by month (the dashboard)

Settings: CHARGILY_MODE (off: no payment yet; test; live), CHARGILY_SECRET_KEY, CHARGILY_API (by mode:
https://pay.chargily.net/test/api/v2 or https://pay.chargily.net/api/v2; a fake one in tests), BILLING_BACK (where the
reader comes back: https://talqin.app/plans), BILLING_WEBHOOK (https://core.talqin.app/v1/billing/chargily),
CHARGILY_TESTERS (emails; in test mode, they and the readers given a plan by the staff may pay: the test page pays
without money). Test payments are kept apart from the income.
"""
import asyncio
import hashlib
import hmac
import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from urllib.parse import urlsplit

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
BACK_HOSTS = ("talqin.app", "web.talqin.app")  # where a reader may be sent back (https), or the app (talqin://)
MONTH = 30  # days a payment buys
MIN_CHARGE = int(os.environ.get("CHARGILY_MIN", "50"))  # the smallest payment taken, in dinars
FRESH = timedelta(hours=2)  # a checkout's quote holds this long (when nothing changed meanwhile)
PER_HOUR = 10  # checkouts a reader may ask for in an hour
# Chargily's test page pays without money: in test mode only the testers may ask for a checkout (a plan given by the
# staff, now or before, or their email here); the others are told payment opens soon
TESTERS = {e.strip().lower() for e in os.environ.get("CHARGILY_TESTERS", "").split(",") if e.strip()}


def may_pay(conn, uid):
    if MODE != "test":
        return True
    if conn.execute("select 1 from plan_grants where uid = %s and source = 'staff' limit 1", (uid,)).fetchone():
        return True
    row = conn.execute("select lower(email) from readers where uid = %s", (uid,)).fetchone()
    return bool(row and row[0] in TESTERS)


def back_ok(url):
    """Is this a page of ours to come back to after paying (never another site's, whatever it starts with)?"""
    try:
        u = urlsplit(url)
    except ValueError:
        return False
    if u.scheme == "talqin":
        return True
    return u.scheme == "https" and u.netloc.lower() in BACK_HOSTS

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
        try:
            why = e.read()[:500].decode("utf-8", "replace")
        except Exception:
            why = ""
        print(json.dumps({"billing": {"chargily": e.code, "path": path, "why": why}}), flush=True)  # the log only
        raise HTTPException(502, f"chargily: HTTP {e.code}") from e
    except OSError as e:
        raise HTTPException(502, f"chargily: {e}") from e


def paid_plans(conn, uid, at):
    """The reader's paid plans running or to come: [(id, plan, starts, ends)]."""
    return conn.execute("""select id, plan, starts, least(ended, ends) from plan_grants where uid = %s
                           and source = 'chargily' and %s < least(ended, ends) order by starts""", (uid, at)).fetchall()


def basis(conn, uid):
    """The reader's paid plans as they are (each one's id and end), in short: a quote holds while it stays the same."""
    rows = conn.execute("""select id, extract(epoch from least(ended, ends))::bigint from plan_grants where uid = %s
                           and source = 'chargily' order by id""", (uid,)).fetchall()
    return hashlib.sha256(",".join(f"{i}:{e}" for i, e in rows).encode()).hexdigest()[:32]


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
        return {"quotes": [quote(conn, uid, p) for p in PAID if p in PRICES],
                "open": open_now() and may_pay(conn, uid), "mode": MODE}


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
    back = body.back if back_ok(body.back) else BACK
    with accounts.pool.connection() as conn:
        if not may_pay(conn, uid):
            raise HTTPException(503, "payment opens soon")
        if conn.execute("select count(*) from checkouts where uid = %s and created > now() - interval '1 hour'",
                        (uid,)).fetchone()[0] >= PER_HOUR:
            raise HTTPException(429, "too many checkouts this hour")
        q = quote(conn, uid, body.plan)
        held = basis(conn, uid)
    c = chargily("/checkouts", {
        "amount": q["price"], "currency": "dzd", "locale": body.locale if body.locale in ("ar", "en", "fr") else "ar",
        "success_url": back, "failure_url": back, "webhook_endpoint": WEBHOOK,
        "description": f"Talqin {body.plan} ({q['kind']}, {MONTH} days)",
        "metadata": {"uid": uid, "plan": body.plan, "kind": q["kind"]}})
    if not isinstance(c, dict) or not isinstance(c.get("id"), str) or not isinstance(c.get("checkout_url"), str):
        raise HTTPException(502, "chargily: no checkout")
    with accounts.pool.connection() as conn:
        conn.execute("""insert into checkouts (id, uid, plan, amount, kind, basis, mode) values (%s, %s, %s, %s, %s, %s, %s)
                        on conflict (id) do nothing""", (c["id"], uid, body.plan, q["price"], q["kind"], held, MODE))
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
alter table checkouts add column if not exists basis text;
alter table checkouts add column if not exists mode text;  -- test (Chargily's test mode: no money) or live
create index if not exists checkouts_uid on checkouts (uid, created);
"""
accounts.more_schema.append(SCHEMA)
# checkouts: each one asked for, and what Chargily said of it (paid, failed, canceled); a paid one is a plan_grants
# row with ref = its id


def signed(body: bytes, signature: str):
    want = hmac.new(KEY.encode(), body, hashlib.sha256).hexdigest()
    return bool(signature) and hmac.compare_digest(want, signature)


def credit(conn, uid, plan, ref, amount, at=None, held=None, asked=None):
    """[plan] paid (checkout [ref], [amount] dinars; held: the reader's paid plans when it was asked for, at [asked]):
    30 days as the quote says now (new, extend, upgrade: the lower plans end now, later), when the checkout's quote
    still holds or [amount] pays the price now; else days for what was paid, at the plan's full price. Nothing when
    [ref] was credited already. One reader's payments one at a time (a lock until the commit)."""
    at = at or now()
    conn.execute("select pg_advisory_xact_lock(hashtext(%s))", (f"billing:{uid}",))
    if conn.execute("select 1 from plan_grants where ref = %s", (ref,)).fetchone():
        return False
    q = quote(conn, uid, plan, at)
    holds = held is not None and held == basis(conn, uid) and asked is not None and at - asked <= FRESH
    if not holds and amount < q["price"]:
        days = MONTH * amount / PRICES[plan]  # the plans before go on as they were
        starts = at if q["kind"] in ("new", "upgrade") else datetime.fromisoformat(q["starts"])
        conn.execute("""insert into plan_grants (uid, plan, starts, ends, source, ref, amount, note)
                        values (%s, %s, %s, %s, 'chargily', %s, %s, %s)""",
                     (uid, plan, starts, starts + timedelta(days=days), ref, amount,
                      f"{q['kind']}: paid {amount} DA of {q['price']} (plans changed since the checkout), {days:.1f} days"))
        return True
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
    return await asyncio.to_thread(event_in, body, signature)  # the database in a thread: the recitations go on


def event_in(body, signature):
    """Chargily's event: checked by its signature, then the checkout's state, and the plan when it is paid."""
    if not KEY:
        raise HTTPException(503, "no payment here")
    if not signature:
        raise HTTPException(400, "no signature")
    if not signed(body, signature):
        raise HTTPException(403, "not Chargily's signature")
    try:
        event = json.loads(body)
        kind, c = str(event.get("type", "")), event.get("data") or {}
        ref, paid = str(c.get("id", "")), int(c.get("amount") or 0)
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(422, "not a checkout event")
    print(json.dumps({"billing": {"event": kind[:40], "checkout": ref[:40], "livemode": event.get("livemode")}}),
          flush=True)
    with accounts.pool.connection() as conn:
        # the checkout held until the commit: the same event sent twice at once is credited once
        row = conn.execute("select uid, plan, amount, basis, created from checkouts where id = %s for update",
                           (ref,)).fetchone()
        if row is None:
            return {"ok": True, "known": False}  # not one of ours
        uid, plan, amount, held, asked = row
        state = {"checkout.paid": "paid", "checkout.failed": "failed", "checkout.canceled": "canceled",
                 "checkout.expired": "expired"}.get(kind)
        if state == "paid" and paid < amount:
            raise HTTPException(422, "paid less than the plan's price")
        if state:  # a paid one stays paid, whatever comes after
            conn.execute("update checkouts set status = %s, updated = now() where id = %s and status <> 'paid'",
                         (state, ref))
        if state == "paid":
            credit(conn, uid, plan, ref, amount, held=held, asked=asked)
    return {"ok": True}


@router.get("/v1/staff/income", dependencies=[Depends(staff)])
def income():
    """Payments by month (Algeria time), by plan: how many and how much; those of Chargily's test mode apart (no
    money)."""
    with accounts.pool.connection() as conn:
        rows = conn.execute("""select to_char(g.created at time zone 'Africa/Algiers', 'YYYY-MM') as month, g.plan,
                               count(*), sum(g.amount) from plan_grants g left join checkouts c on c.id = g.ref
                               where g.source = 'chargily' and coalesce(c.mode, 'live') <> 'test'
                               group by 1, 2 order by 1 desc, 2""").fetchall()
        test = conn.execute("""select count(*), coalesce(sum(g.amount), 0) from plan_grants g join checkouts c
                               on c.id = g.ref where g.source = 'chargily' and c.mode = 'test'""").fetchone()
    months = {}
    for m, plan, n, total in rows:
        x = months.setdefault(m, {"month": m, "payments": 0, "dzd": 0, "plans": {}})
        x["payments"] += n
        x["dzd"] += int(total or 0)
        x["plans"][plan] = {"payments": n, "dzd": int(total or 0)}
    return {"months": list(months.values()), "test": {"payments": test[0], "dzd": int(test[1])}}
