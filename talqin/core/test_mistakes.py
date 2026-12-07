"""Pro's saved mistakes (mistakes.py): the marked words kept as text (no audio), let go (days, how many), the
history, statistics and deletion, only for the plan that has them. On a real PostgreSQL.

Run:  TALQIN_TEST_DATABASE=postgresql://talqin:test@127.0.0.1:55432/talqin python -m pytest talqin/core/test_mistakes.py
"""
from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from . import accounts, mistakes, plans
from .test_accounts import KEY, URL, as_

def test_the_marked_words():
    piece = {"words": [{"w": 5, "v": "ok", "t0": 0.2, "t1": 0.6},
                       {"w": 6, "v": "letter", "t0": 1.0, "t1": 1.5, "exp": "هَاذَا", "got": "هَاذْءْ"},
                       {"w": 7, "v": "unsure", "t0": 1.6, "t1": 2.0, "kind": "tashkeel"},
                       {"w": 8, "v": "missing"}]}
    sure, unsure = mistakes.marked(piece)  # the mistake, and the unsure word (with the kind it may be): text only
    assert sure == (6, "letter", "هَاذَا", "هَاذْءْ", "letter")
    assert (unsure[0], unsure[1], unsure[4]) == (7, "unsure", "tashkeel")


def test_letters():
    rows = [("letter", "هَاذَا", "هَاذْءْ"), ("tashkeel", "رَّحِيمْ", "رَّحِيمِ"), ("tashkeel", "رَّحِيمْ", "رَّحِيمِ")]
    assert mistakes.letters(rows) == [{"letter": "ْ", "count": 2}, {"letter": "ا", "count": 1}]


@pytest.fixture
def db(monkeypatch, tmp_path):
    if not URL:
        pytest.skip("no TALQIN_TEST_DATABASE")
    monkeypatch.setattr(accounts, "signing_key", lambda t: KEY.public_key())
    monkeypatch.setattr(accounts, "DATABASE", URL)
    monkeypatch.setattr(mistakes, "DIR", tmp_path)
    accounts.open_db()
    with accounts.pool.connection() as conn:
        conn.execute("truncate readers, readers_gone, plan_grants, trials, usage, quota, mistakes cascade")
    app = FastAPI()
    app.include_router(accounts.router)
    app.include_router(mistakes.router)
    yield TestClient(app), tmp_path
    accounts.close_db()


def pro(uid):
    with accounts.pool.connection() as conn:
        conn.execute("""insert into plan_grants (uid, plan, starts, ends, source) values (%s, 'pro', now() - interval
                        '1 day', now() + interval '29 days', 'staff')""", (uid,))


def item(word):
    return (word, "tashkeel", "رَّحِيمْ", "رَّحِيمِ", "tashkeel")


def test_kept_shown_and_deleted(db):
    client, folder = db
    mistakes.save("a", "warsh", [item(10), item(11)])
    assert not (folder / "a").exists()  # no audio kept
    assert client.get("/v1/me/mistakes", headers=as_("a")).status_code == 403  # not Pro: none shown
    pro("a")
    h = client.get("/v1/me/mistakes", headers=as_("a")).json()
    assert [m["word"] for m in h["mistakes"]] == [11, 10] and h["mistakes"][0]["expected"] == "رَّحِيمْ"
    assert client.get(f"/v1/me/mistakes/{h['mistakes'][0]['id']}.flac", headers=as_("a")).status_code in (404, 405, 422)
    plans.spend("a", 40, 60)
    st = client.get("/v1/me/mistakes/stats", headers=as_("a")).json()
    assert st["kinds"] == {"tashkeel": 2} and st["words"][0]["count"] == 1 and st["letters"][0]["count"] == 2
    assert st["weeks"][-1]["mistakes"] == 2 and st["weeks"][-1]["per_100_words"] == 5.0
    assert client.delete("/v1/me/mistakes", headers=as_("a")).json() == {"deleted": 2}


def test_the_cap_and_the_days(db, monkeypatch):
    client, folder = db
    monkeypatch.setattr(mistakes, "MAX", 2)
    mistakes.save("a", "warsh", [item(1)])
    mistakes.save("a", "warsh", [item(2), item(3), item(4)])  # 4 kept would pass the cap: the oldest go
    with accounts.pool.connection() as conn:
        assert [w for (w,) in conn.execute("select word from mistakes where uid = 'a' order by id")] == [3, 4]
        conn.execute("update mistakes set at = now() - interval '100 days' where word = 3")
        assert mistakes.trim(conn) == 1
        assert [w for (w,) in conn.execute("select word from mistakes order by id")] == [4]


def test_deleting_the_account_deletes_them(db):
    client, folder = db
    with accounts.pool.connection() as conn:
        conn.execute("insert into readers (uid) values ('a')")
    mistakes.save("a", "warsh", [item(1)])
    accounts.delete_reader("a")
    with accounts.pool.connection() as conn:
        assert conn.execute("select count(*) from mistakes").fetchone()[0] == 0


def test_weeks_from_sunday():
    sat = datetime(2026, 11, 21, 23, 30, tzinfo=plans.DZ)  # a Saturday night in Algeria: still that week
    assert plans.week_start(plans.day_of(sat)).isoformat() == "2026-11-15"
    assert plans.week_start(plans.day_of(sat + timedelta(hours=1))).isoformat() == "2026-11-22"
