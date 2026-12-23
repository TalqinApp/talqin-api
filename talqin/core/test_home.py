"""The home server's copies (home.py), on a real PostgreSQL: only its key opens them, a recording is confirmed only
when every piece is the same there, and only confirmed audio is let go here, the oldest first, while room is short.

Run (the database as for test_accounts.py):
  TALQIN_TEST_DATABASE=postgresql://talqin:test@127.0.0.1:55432/talqin python -m pytest talqin/core/test_home.py
"""
import hashlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from . import accounts, home, recordings
from .test_accounts import URL

KEY = {"Authorization": "Bearer home-key"}
sha = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731


@pytest.fixture
def client(monkeypatch, tmp_path):
    if not URL:
        pytest.skip("no TALQIN_TEST_DATABASE")
    monkeypatch.setattr(accounts, "DATABASE", URL)
    monkeypatch.setattr(recordings, "DIR", tmp_path)
    monkeypatch.setattr(recordings, "STAFF_TOKEN", "staff-key")
    monkeypatch.setattr(home, "TOKEN", "home-key")
    accounts.open_db()
    with accounts.pool.connection() as conn:
        conn.execute("truncate readers, readers_gone, recordings, feed, home_pulls cascade")
    app = FastAPI()
    app.include_router(recordings.router)
    app.include_router(home.router)
    yield TestClient(app)
    accounts.close_db()


def rid(k):
    return f"{k:032x}-0"


def keep(k, pieces=(b"one", b"two"), state="done"):
    folder = recordings.files_of(rid(k))
    folder.mkdir(parents=True)
    for n, b in enumerate(pieces):
        (folder / f"{n}.flac").write_bytes(b)
    with accounts.pool.connection() as conn:
        data = {"pieces": [{"n": n} for n in range(len(pieces))]}
        conn.execute("""insert into recordings (id, seconds, meta, state, data, created)
                        values (%s, 1, '{}', %s, %s, now() + make_interval(secs => %s))""", (rid(k), state, Jsonb(data), k))
        accounts.log(conn, "recording", rid(k), data)


def test_only_homes_key(client):
    keep(1)
    for h in ({}, {"Authorization": "Bearer staff-key"}):
        assert client.get("/v1/home/feed", headers=h).status_code == 401
        assert client.get(f"/v1/home/audio/{rid(1)}/0.flac", headers=h).status_code == 401
        assert client.post("/v1/home/saved", json={"id": rid(1), "pieces": {}}, headers=h).status_code == 401
        assert client.post("/v1/home/done", json={}, headers=h).status_code == 401
    assert client.get("/v1/staff/feed", headers=KEY).status_code == 401  # nor does home's open the staff's


def test_the_feed_has_only_recordings(client):
    with accounts.pool.connection() as conn:
        accounts.log(conn, "reader", "u1", {"email": "a@example.com"})
    keep(1)
    with accounts.pool.connection() as conn:
        accounts.log(conn, "recording_gone", rid(1))
    got = client.get("/v1/home/feed", headers=KEY).json()
    assert [e["kind"] for e in got["events"]] == ["recording", "recording_gone"]
    assert client.get(f"/v1/home/feed?after={got['after']}", headers=KEY).json()["events"] == []


def test_confirmed_only_when_every_piece_is_the_same(client):
    keep(1)
    say = lambda pieces, r=rid(1): client.post("/v1/home/saved", json={"id": r, "pieces": pieces}, headers=KEY)  # noqa: E731
    assert client.get(f"/v1/home/audio/{rid(1)}/1.flac", headers=KEY).content == b"two"
    assert say({"0": sha(b"one")}).json() == {"saved": False, "wrong": [1]}
    assert say({"0": sha(b"one"), "1": sha(b"cut sho")}).json() == {"saved": False, "wrong": [1]}
    assert client.post("/v1/home/done", json={"recordings": 1}, headers=KEY).json() == {"waiting": 1}
    assert say({"0": sha(b"one"), "1": sha(b"two")}).json() == {"saved": True}
    assert client.post("/v1/home/done", json={"recordings": 1, "hf_gb": 81.5}, headers=KEY).json() == {"waiting": 0}
    with accounts.pool.connection() as conn:  # what the watch reads (talqin-deploy's watch.sh)
        assert conn.execute("select data->>'hf_gb' from home_pulls order by at desc limit 1").fetchone() == ("81.5",)
    # a piece lost here: not confirmed any more, so what is left here is never let go
    (recordings.files_of(rid(1)) / "1.flac").unlink()
    assert say({"0": sha(b"one"), "1": sha(b"two")}).json() == {"saved": False, "wrong": [1]}
    assert client.post("/v1/home/done", json={}, headers=KEY).json() == {"waiting": 1}
    assert say({}, rid(9)).json() == {"gone": True}
    assert say({"0": "x"}).status_code == 422
    assert say({}, "../etc").status_code == 422


def test_only_audio_confirmed_in_both_places_is_let_go(client):
    for k in (1, 2, 3, 4):
        keep(k)
    pieces = {"0": sha(b"one"), "1": sha(b"two")}
    say = lambda k, **more: client.post(  # noqa: E731
        "/v1/home/saved", json={"id": rid(k), "pieces": pieces, **more}, headers=KEY).json()["saved"]
    assert say(1)  # at home only: never let go
    for k in (2, 3, 4):
        assert say(k, hf=True)
    assert say(2)  # said again without Hugging Face: still there
    here = lambda: [k for k in (1, 2, 3, 4) if recordings.files_of(rid(k)).exists()]  # noqa: E731
    assert home.let_go() == 3 and here() == [1]  # the first is at home only
    assert home.let_go() == 0
    r = client.get(f"/v1/home/audio/{rid(2)}/0.flac", headers=KEY)
    assert r.status_code == 410
    assert client.get(f"/v1/home/audio/{rid(9)}/0.flac", headers=KEY).status_code == 404
    assert client.post("/v1/home/saved", json={"id": rid(2), "pieces": {}}, headers=KEY).json() == {"saved": True}
    assert say(1, hf=True) and home.let_go() == 1 and here() == []
