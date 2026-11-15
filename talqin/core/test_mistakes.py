"""Pro's saved mistakes (mistakes.py): the clips cut from the audio sent to the judge, kept and let go (days, size),
the history, statistics and deletion, only for the plan that has them. On a real PostgreSQL.

Run:  TALQIN_TEST_DATABASE=postgresql://talqin:test@127.0.0.1:55432/talqin python -m pytest talqin/core/test_mistakes.py
"""
from datetime import datetime, timedelta

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from . import accounts, mistakes, plans
from .test_accounts import KEY, URL, as_

SR = 16000


def ramp(seconds, start=0):
    """Samples that say where they are: sample i is (start + i) % 30000."""
    return ((np.arange(int(seconds * SR)) + start) % 30000).astype("<i2")


def test_the_clip_of_a_marked_word():
    c = mistakes.Clips("a", "warsh", int16=True)
    for k in range(30):  # 3 s in 0.1 s frames
        c.add(ramp(0.1, k * 1600).tobytes())
    pcm = c.cut(1.0, 1.5)
    assert pcm[0] == int((1.0 - mistakes.PAD_S) * SR) and len(pcm) == int((0.5 + 2 * mistakes.PAD_S) * SR)
    piece = {"words": [{"w": 5, "v": "ok", "t0": 0.2, "t1": 0.6},
                       {"w": 6, "v": "letter", "t0": 1.0, "t1": 1.5, "exp": "هَاذَا", "got": "هَاذْءْ"},
                       {"w": 7, "v": "unsure", "t0": 1.6, "t1": 2.0, "kind": "tashkeel"},
                       {"w": 8, "v": "missing"}]}
    sure, unsure = c.marked(piece)  # the mistake, and the unsure word (with the kind it may be)
    word, verdict, exp, got, clip, kind = sure
    assert (word, verdict, exp, got, kind) == (6, "letter", "هَاذَا", "هَاذْءْ", "letter") and np.array_equal(clip, pcm)
    assert (unsure[0], unsure[1], unsure[5]) == (7, "unsure", "tashkeel")


def test_float_audio_and_the_kept_seconds():
    c = mistakes.Clips("a", "warsh", int16=False)
    c.add((np.ones(SR, "<f4") * 0.5).tobytes())
    assert c.cut(0.2, 0.4)[0] == 16384
    for _ in range(mistakes.KEEP_S + 5):
        c.add(np.zeros(SR, "<f4").tobytes())
    assert c.cut(0.2, 0.4) is None  # gone from what is kept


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


def item(word, seconds=0.5):
    return (word, "tashkeel", "رَّحِيمْ", "رَّحِيمِ", ramp(seconds))


def test_kept_shown_and_deleted(db):
    client, folder = db
    mistakes.save("a", "warsh", [item(10), item(11)])
    assert len(list((folder / "a").glob("*.flac"))) == 2
    assert client.get("/v1/me/mistakes", headers=as_("a")).status_code == 403  # not Pro: none shown
    pro("a")
    h = client.get("/v1/me/mistakes", headers=as_("a")).json()
    assert [m["word"] for m in h["mistakes"]] == [11, 10] and h["mistakes"][0]["expected"] == "رَّحِيمْ"
    r = client.get(f"/v1/me/mistakes/{h['mistakes'][0]['id']}.flac", headers=as_("a"))
    assert r.status_code == 200 and r.content[:4] == b"fLaC"
    assert client.get(f"/v1/me/mistakes/{h['mistakes'][0]['id']}.flac", headers=as_("b")).status_code == 403
    pro("b")
    assert client.get(f"/v1/me/mistakes/{h['mistakes'][0]['id']}.flac", headers=as_("b")).status_code == 404
    plans.spend("a", 40, 60)
    st = client.get("/v1/me/mistakes/stats", headers=as_("a")).json()
    assert st["kinds"] == {"tashkeel": 2} and st["words"][0]["count"] == 1 and st["letters"][0]["count"] == 2
    assert st["weeks"][-1]["mistakes"] == 2 and st["weeks"][-1]["per_100_words"] == 5.0
    assert client.delete("/v1/me/mistakes", headers=as_("a")).json() == {"deleted": 2}
    assert not (folder / "a").exists()


def test_the_cap_and_the_days(db, monkeypatch):
    client, folder = db
    mistakes.save("a", "warsh", [item(1)])
    one = sum(f.stat().st_size for f in (folder / "a").glob("*.flac"))
    monkeypatch.setattr(mistakes, "CAP", int(one * 2.5))
    mistakes.save("a", "warsh", [item(2), item(3), item(4)])  # 4 kept would pass the cap: the oldest go
    with accounts.pool.connection() as conn:
        assert [w for (w,) in conn.execute("select word from mistakes where uid = 'a' order by id")] == [3, 4]
        conn.execute("update mistakes set at = now() - interval '100 days' where word = 3")
        assert mistakes.trim(conn) == 1
        assert [w for (w,) in conn.execute("select word from mistakes order by id")] == [4]
    assert len(list((folder / "a").glob("*.flac"))) == 1


def test_deleting_the_account_deletes_them(db):
    client, folder = db
    with accounts.pool.connection() as conn:
        conn.execute("insert into readers (uid) values ('a')")
    mistakes.save("a", "warsh", [item(1)])
    accounts.delete_reader("a")
    assert not (folder / "a").exists()
    with accounts.pool.connection() as conn:
        assert conn.execute("select count(*) from mistakes").fetchone()[0] == 0


def test_weeks_from_sunday():
    sat = datetime(2026, 11, 21, 23, 30, tzinfo=plans.DZ)  # a Saturday night in Algeria: still that week
    assert plans.week_start(plans.day_of(sat)).isoformat() == "2026-11-15"
    assert plans.week_start(plans.day_of(sat + timedelta(hours=1))).isoformat() == "2026-11-22"
