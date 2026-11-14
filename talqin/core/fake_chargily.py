"""A fake Chargily Pay V2, for trying payments end to end before (or without) a Chargily account: it makes checkouts as
Chargily's API does, shows a page with "pay", "fail" and "cancel", then calls the checkout's webhook signed as Chargily
signs it (HMAC-SHA256 of the body, hex, with the secret key, in the "signature" header) and sends the reader back.

Run:  CHARGILY_SECRET_KEY=test_sk_fake python -m talqin.core.fake_chargily [port, 9600]
then core with CHARGILY_MODE=test CHARGILY_SECRET_KEY=test_sk_fake CHARGILY_API=http://127.0.0.1:9600
BILLING_WEBHOOK=http://127.0.0.1:8100/v1/billing/chargily (billing.py).
"""
import hashlib
import hmac
import html
import json
import os
import sys
import time
import urllib.request
import uuid

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

KEY = os.environ.get("CHARGILY_SECRET_KEY", "test_sk_fake")
app = FastAPI(title="fake Chargily")
checkouts = {}


@app.post("/checkouts")
async def create(request: Request, authorization: str = Header(default="")):
    if authorization != f"Bearer {KEY}":
        raise HTTPException(401, "wrong key")
    body = await request.json()
    cid = uuid.uuid4().hex[:26]
    base = str(request.base_url).rstrip("/")
    c = {**body, "id": cid, "entity": "checkout", "livemode": False, "status": "pending",
         "checkout_url": f"{base}/pay/{cid}", "created_at": int(time.time())}
    checkouts[cid] = c
    return c


@app.get("/pay/{cid}", response_class=HTMLResponse)
def page(cid: str):
    c = checkouts.get(cid) or {}
    if not c:
        raise HTTPException(404)
    buttons = "".join(f'<form method="post" action="/pay/{cid}/{r}"><button style="font-size:20px;margin:8px">{r}</button></form>'
                      for r in ("paid", "failed", "canceled"))
    return (f'<html><body style="font-family:sans-serif;padding:24px"><h2>Fake Chargily (test)</h2>'
            f'<p>{html.escape(str(c.get("description", "")))}: {c.get("amount")} DZD</p>{buttons}</body></html>')


@app.post("/pay/{cid}/{result}")
def pay(cid: str, result: str):
    c = checkouts.get(cid)
    if not c or result not in ("paid", "failed", "canceled"):
        raise HTTPException(404)
    c["status"] = result
    event = {"id": f"evt_{uuid.uuid4().hex[:20]}", "entity": "event", "livemode": "false", "type": f"checkout.{result}",
             "data": c, "created_at": int(time.time())}
    body = json.dumps(event).encode()
    sig = hmac.new(KEY.encode(), body, hashlib.sha256).hexdigest()
    if c.get("webhook_endpoint"):
        req = urllib.request.Request(c["webhook_endpoint"], data=body, method="POST",
                                     headers={"signature": sig, "Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=10).close()
        except Exception as ex:
            print("webhook not taken:", ex, flush=True)
    back = c.get("success_url") if result == "paid" else c.get("failure_url") or c.get("success_url")
    return RedirectResponse(back or "/", status_code=303)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]) if len(sys.argv) > 1 else 9600)
