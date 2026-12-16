"""The devices the app runs on (phones, browsers), for statistics: whether each follows recitations itself or needs the
server, and how fast its model runs. Each install has a random id (no name, no account unless signed in); it tells
this server how it is when that changes, and how many recitations it followed itself or through the server.

  PUT /v1/devices/{id}             what the app says of its device: platform, model, system, the model's speed,
                                   recitations followed (a signed-in reader's token links it to them)
  GET /v1/staff/devices/stats      totals by platform (the dashboard's key: TALQIN_STAFF_TOKEN)
  GET /v1/staff/devices?uid=a,b    the devices of these readers

On the server:  python -m talqin.core.devices report
"""
import re
import sys
import time

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field

from . import accounts, limits
from .recordings import staff

SCHEMA = """
create table if not exists devices (
  id text primary key,
  uid text references readers on delete set null,  -- the reader last signed in on it
  platform text not null,  -- android, ios, web, windows, linux
  os text not null default '',  -- the system's version, or the browser
  app text not null default '',  -- the app's version
  ear text not null default '',  -- the model on the device: ready, slow (the server follows), error, off, loading
  speed real not null default 0,  -- times faster than real time the model runs there
  on_device integer not null default 0,  -- recitations it followed itself
  on_server integer not null default 0,  -- recitations the server followed for it
  first_seen timestamptz not null default now(),
  seen timestamptz not null default now());
create index if not exists devices_uid on devices (uid);
alter table devices add column if not exists model text not null default '';  -- the phone's make and model, or the browser
alter table devices add column if not exists seconds real not null default 0;  -- seconds recited on it in all
"""
accounts.more_schema.append(SCHEMA)

ID = re.compile(r"^[0-9a-f]{32}$")
PLATFORMS = {"android", "ios", "web", "windows", "linux"}
EARS = {"ready", "slow", "error", "off", "loading", "starting"}
NEW_PER_HOUR_ADDRESS = 20  # new devices one internet address may add in an hour (each API worker): not made up ones
_new = {}  # an address -> when it added new devices this hour

router = APIRouter(prefix="/v1")


def _too_many_new(address):
    now = time.monotonic()
    if len(_new) > 10_000:
        for a in [a for a, ts in _new.items() if not ts or now - ts[-1] >= 3600]:
            del _new[a]
    times = [t for t in _new.get(address, ()) if now - t < 3600]
    if len(times) >= NEW_PER_HOUR_ADDRESS:
        _new[address] = times
        return True
    _new[address] = [*times, now]
    return False


class Device(BaseModel):
    platform: str
    model: str = Field("", max_length=200)
    os: str = Field("", max_length=300)
    app: str = Field("", max_length=20)
    ear: str = ""
    speed: float = Field(0, ge=0, le=10000)
    on_device: int = Field(0, ge=0, le=10_000_000)
    on_server: int = Field(0, ge=0, le=10_000_000)
    seconds: float = Field(0, ge=0, le=1e9)


@router.put("/devices/{did}")
def put_device(did: str, body: Device, request: Request, authorization: str = Header(default="")):
    if accounts.pool is None:
        raise HTTPException(503, "devices are not kept on this server")
    if not ID.match(did) or body.platform not in PLATFORMS or (body.ear and body.ear not in EARS):
        raise HTTPException(422, "not a device this app describes")
    uid = None
    if authorization.startswith("Bearer "):
        uid = accounts.reader(authorization)  # signed in: their device (401 for a token that is not valid)
    with accounts.pool.connection() as conn:
        if (not conn.execute("select 1 from devices where id = %s", (did,)).fetchone()
                and _too_many_new(limits.address(request.headers, request.client))):
            raise HTTPException(429, "too many new devices from here")
        conn.execute("""insert into devices (id, uid, platform, model, os, app, ear, speed, on_device, on_server,
                                             seconds)
                        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        on conflict (id) do update set uid = coalesce(excluded.uid, devices.uid),
                          platform = excluded.platform, model = excluded.model, os = excluded.os, app = excluded.app,
                          ear = excluded.ear,
                          speed = case when excluded.speed > 0 then excluded.speed else devices.speed end,
                          on_device = greatest(devices.on_device, excluded.on_device),
                          on_server = greatest(devices.on_server, excluded.on_server),
                          seconds = greatest(devices.seconds, excluded.seconds), seen = now()""",
                     (did, uid, body.platform, body.model, body.os, body.app, body.ear, body.speed, body.on_device,
                      body.on_server, body.seconds))
    return {"kept": True}


def stats(conn):
    """By platform: devices (all, seen in the last 30 days, those of guests: never signed in on them), those whose
    model follows, the median speed, the recitations followed on the devices or by the server, and the minutes
    recited (all, and on guests' devices)."""
    rows = conn.execute("""
        select platform, count(*), count(*) filter (where seen > now() - interval '30 days'),
               count(*) filter (where uid is null),
               count(*) filter (where ear = 'ready'), count(*) filter (where ear = 'slow'),
               percentile_cont(0.5) within group (order by speed) filter (where speed > 0),
               coalesce(sum(on_device), 0), coalesce(sum(on_server), 0),
               coalesce(sum(seconds), 0), coalesce(sum(seconds) filter (where uid is null), 0)
        from devices group by platform order by platform""").fetchall()
    return [{"platform": p, "devices": n, "seen_30_days": recent, "guests": guests, "follow_on_device": ready,
             "too_slow": slow, "median_speed": round(speed or 0, 1), "recitations_on_device": dev,
             "recitations_on_server": srv, "minutes": round(secs / 60), "guest_minutes": round(guest_secs / 60)}
            for p, n, recent, guests, ready, slow, speed, dev, srv, secs, guest_secs in rows]


@router.get("/staff/devices/stats", dependencies=[Depends(staff)])
def device_stats():
    with accounts.pool.connection() as conn:
        return {"platforms": stats(conn), "too_slow": slow_models(conn)}


@router.get("/staff/devices", dependencies=[Depends(staff)])
def reader_devices(uid: str = ""):
    uids = [u for u in uid.split(",") if u][:200]
    with accounts.pool.connection() as conn:
        rows = conn.execute("""select uid, platform, model, os, app, ear, speed, on_device, on_server, seconds,
                                      first_seen, seen
                               from devices where uid = any(%s) order by seen desc""", (uids,)).fetchall()
    return {"devices": [{"uid": u, "platform": p, "model": model, "os": os, "app": app, "ear": ear,
                         "speed": round(speed, 1), "on_device": dev, "on_server": srv, "minutes": round(secs / 60),
                         "first_seen": first.isoformat(), "seen": seen.isoformat()}
                        for u, p, model, os, app, ear, speed, dev, srv, secs, first, seen in rows]}


def slow_models(conn, limit=15):
    """The models (or browsers) whose speed is under what following needs, the most common first."""
    rows = conn.execute("""select model, platform, count(*), avg(speed) from devices
                           where speed > 0 and ear = 'slow' and model <> ''
                           group by model, platform order by 3 desc limit %s""", (limit,)).fetchall()
    return [{"model": m, "platform": p, "devices": n, "speed": round(s, 1)} for m, p, n, s in rows]


def report():
    accounts.open_db()
    with accounts.pool.connection() as conn:
        for s in stats(conn):
            followed = s["recitations_on_device"] + s["recitations_on_server"]
            share = f"{100 * s['recitations_on_device'] / followed:.0f}%" if followed else "-"
            print(f"{s['platform']}: {s['devices']} devices ({s['seen_30_days']} in the last 30 days, {s['guests']} "
                  f"of guests), {s['follow_on_device']} follow themselves, {s['too_slow']} too slow, median speed "
                  f"{s['median_speed']}x; recitations followed on the device: {share} of {followed}; "
                  f"{s['minutes']} minutes recited ({s['guest_minutes']} by guests)")
        slow = slow_models(conn)
        if slow:
            print("too slow to follow alone:")
            for m in slow:
                print(f"  {m['model']} ({m['platform']}): {m['devices']} devices, {m['speed']}x")


if __name__ == "__main__":
    if sys.argv[1:2] == ["report"]:
        report()
    else:
        print(__doc__)
