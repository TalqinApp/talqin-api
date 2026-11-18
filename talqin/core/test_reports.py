"""Readers' reports on verdicts (reports.py), on a real PostgreSQL: Medium and Pro only; a recitation's word with its
sound, or a saved mistake with its clip; once per word; the team's list, sound and review; a phrase labelled for a
reader who does not share their recitations.

Run:  TALQIN_TEST_DATABASE=postgresql://talqin:test@127.0.0.1:55432/talqin python -m pytest talqin/core/test_reports.py
"""
import io
import json
import wave

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from . import accounts, mistakes, recordings, reports
from .test_accounts import KEY, URL, as_
from .test_mistakes import item

STAFF = {"Authorization": "Bearer staff-key"}


@pytest.fixture
def client(monkeypatch, tmp_path):
    if not URL:
        pytest.skip("no TALQIN_TEST_DATABASE")
    monkeypatch.setattr(accounts, "signing_key", lambda t: KEY.public_key())
    monkeypatch.setattr(accounts, "DATABASE", URL)
    monkeypatch.setattr(recordings, "STAFF_TOKEN", "staff-key")
    monkeypatch.setattr(mistakes, "DIR", tmp_path)
    accounts.open_db()
    with accounts.pool.connection() as conn:
        conn.execute("truncate readers, readers_gone, plan_grants, trials, usage, quota, mistakes, reports, recordings, feed cascade")
    app = FastAPI()
    app.include_router(reports.router)
    yield TestClient(app)
    accounts.close_db()


def plan(uid, name):
    with accounts.pool.connection() as conn:
        conn.execute("""insert into plan_grants (uid, plan, starts, ends, source) values (%s, %s, now() - interval '1 day',
                        now() + interval '29 days', 'staff')""", (uid, name))


def wav(seconds=0.3):
    """A word's sound as the app sends it: 16 kHz mono 16-bit WAV."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\0\0" * int(seconds * 16000))
    return buf.getvalue()


WORD = wav()


def send(client, uid, audio=WORD, **data):
    data = {"word": 64875, "verdict": "letter", "kind": "letter", "expected": "a", "heard": "b", "conf": 61,
            "details": {"ways": [{"got": "a", "when": "..."}], "app": "1.3.0"}, "reason": "heard_wrong", **data}
    files = {"audio": ("word.wav", audio, "audio/wav")} if audio else None
    return client.post("/v1/me/reports", headers=as_(uid), data={"data": json.dumps(data)}, files=files)


def test_medium_and_pro_only(client):
    plan("b", "basic")
    assert send(client, "b", session="r1:64875").status_code == 403
    plan("m", "medium")
    assert send(client, "m", session="r1:64875", reason="because").status_code == 422
    assert send(client, "m").status_code == 422  # neither a recitation's word nor a saved mistake


def test_a_word_reported_once_with_its_sound(client, tmp_path):
    plan("m", "medium")
    r = send(client, "m", session="r1:64875", note="I said it right")
    assert r.json()["reported"] and r.json()["id"]
    assert send(client, "m", session="r1:64875").json() == {"reported": True, "again": True}
    assert send(client, "m", session="r1:64876").json()["id"] != r.json()["id"]  # another word: another report
    got = client.get("/v1/staff/reports?status=new", headers=STAFF).json()
    assert got["counts"] == {"new": 2} and got["reports"][1]["note"] == "I said it right"
    assert got["reports"][1]["details"]["ways"][0]["got"] == "a" and got["reports"][1]["audio"]
    a = client.get(f"/v1/staff/reports/{r.json()['id']}/audio", headers=STAFF)
    assert a.status_code == 200 and a.content.startswith(b"RIFF")
    assert client.post(f"/v1/staff/reports/{r.json()['id']}", headers=STAFF, json={"status": "fixed"}).json()["ok"]
    assert client.get("/v1/staff/reports?status=fixed", headers=STAFF).json()["counts"] == {"new": 1, "fixed": 1}
    assert client.get("/v1/staff/reports", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_a_saved_mistake(client, tmp_path):
    plan("p", "pro")
    mistakes.save("p", "warsh", [item(64875)])
    with accounts.pool.connection() as conn:
        mid = conn.execute("select id from mistakes where uid = 'p'").fetchone()[0]
    r = send(client, "p", audio=None, mistake=mid)
    assert r.status_code == 200
    a = client.get(f"/v1/staff/reports/{r.json()['id']}/audio", headers=STAFF)
    assert a.content[:4] == b"fLaC"  # its own copy of the clip
    plan("q", "pro")
    assert send(client, "q", audio=None, mistake=mid).status_code == 404  # not theirs


def test_a_word_judged_correct(client):
    # read wrong, judged correct: reported with its sound like any other
    plan("m", "medium")
    r = send(client, "m", session="r2:64875", verdict="ok", kind=None, reason="missed")
    assert r.status_code == 200
    got = client.get("/v1/staff/reports", headers=STAFF).json()["reports"][0]
    assert (got["reason"], got["verdict"], got["audio"]) == ("missed", "ok", True)


def test_words_of_one_phrase_share_its_sound(client):
    # a second word of the same phrase points to the first one's sound: kept once, for both
    plan("m", "medium")
    first = send(client, "m", session="r3:64875", details={"words": [{"w": 64875, "t0": 0.2, "t1": 0.6}]}).json()
    assert first["audio"]
    second = send(client, "m", audio=None, session="r3:64876", audio_of=first["id"]).json()
    assert second["audio"] and second["id"] != first["id"]
    a = client.get(f"/v1/staff/reports/{second['id']}/audio", headers=STAFF)
    assert a.status_code == 200 and a.content == WORD
    assert len(list(reports.folder().iterdir())) == 1  # one file
    got = client.get("/v1/staff/reports", headers=STAFF).json()["reports"]
    assert got[1]["details"]["words"][0]["t1"] == 0.6
    # not another reader's sound, nor a report that has none
    plan("q", "pro")
    assert send(client, "q", audio=None, session="r4:1", audio_of=first["id"]).status_code == 409
    bare = send(client, "m", audio=None, session="r3:64877").json()
    assert bare["audio"] is False
    assert send(client, "m", audio=None, session="r3:64878", audio_of=bare["id"]).status_code == 409
    # the account deleted: the sound goes once, both reports stay without it
    with accounts.pool.connection() as conn:
        reports.forget(conn, "m", False)
    assert not list(reports.folder().iterdir())
    assert not any(r["audio"] for r in client.get("/v1/staff/reports", headers=STAFF).json()["reports"])


def about(uid, share, details=None):
    """The reader's choices as the app keeps them with the account (the "reader" document)."""
    with accounts.pool.connection() as conn:
        conn.execute("""insert into docs (uid, kind, version, data) values (%s, 'reader', 1, %s)
                        on conflict (uid, kind) do update set data = excluded.data""",
                     (uid, json.dumps({"share": share, "details": details or {}})))


def test_a_phrase_labelled_for_a_reader_who_does_not_share(client, monkeypatch, tmp_path):
    monkeypatch.setattr(recordings, "DIR", tmp_path / "recordings")
    plan("m", "medium")
    words = [{"w": 64874, "text": "a", "v": "ok", "t0": 0.1, "t1": 0.4}, {"w": 64875, "text": "b", "v": "letter", "t0": 0.4, "t1": 0.7}]
    r = send(client, "m", session="1763460000000:64875",
             details={"clip": [12.5, 16.0], "word_at": 0.4, "words": words, "mode": "memorize", "app": "1.3.2"}).json()
    about("m", False, {"sex": "F", "age": "26_35", "secret": "x"})
    staff_list = lambda: {x["id"]: x for x in client.get("/v1/staff/reports", headers=STAFF).json()["reports"]}
    assert (staff_list()[r["id"]]["recording"], staff_list()[r["id"]]["shares"]) == (None, False)
    got = client.post(f"/v1/staff/reports/{r['id']}/label", headers=STAFF).json()
    rec = got["recording"]
    assert recordings.ID.match(rec) and recordings.incoming(rec).read_bytes() == WORD
    with accounts.pool.connection() as conn:
        uid, publish, guest, meta = conn.execute("select uid, publish, guest, meta from recordings where id = %s", (rec,)).fetchone()
    assert (uid, publish, guest) == ("m", False, False)  # never published, theirs
    assert (meta["source"], meta["report"], meta["tracking"], meta["reader"]) == ("report", r["id"], "report", {"sex": "F", "age": "26_35"})
    assert meta["at"].startswith("2025-11-18T10:00:12.5")  # the recitation's start, and the phrase's place in it
    assert [(p["w0"], p["w1"], p["heard"]) for p in meta["pieces"]] == [(64874, 64875, None)]
    assert meta["pieces"][0]["verdicts"] == [{"w": 64874, "v": "ok"}, {"w": 64875, "v": "letter"}]
    assert client.post(f"/v1/staff/reports/{r['id']}/label", headers=STAFF).json() == {"recording": rec, "again": True}
    assert staff_list()[r["id"]]["recording"] == rec
    assert client.post(f"/v1/staff/reports/{r['id']}/label").status_code == 401
    # a reader who shares (theirs comes with their recitations), a saved mistake, no such report: not labelled here
    plan("s", "pro")
    shared = send(client, "s", session="1763460000000:64875").json()
    about("s", True)
    assert staff_list()[shared["id"]]["shares"] is True
    assert client.post(f"/v1/staff/reports/{shared['id']}/label", headers=STAFF).status_code == 409
    mistakes.save("m", "warsh", [item(64875)])
    with accounts.pool.connection() as conn:
        mid = conn.execute("select id from mistakes where uid = 'm'").fetchone()[0]
    saved = send(client, "m", audio=None, mistake=mid).json()
    assert client.post(f"/v1/staff/reports/{saved['id']}/label", headers=STAFF).status_code == 409
    assert client.post("/v1/staff/reports/999999/label", headers=STAFF).status_code == 404
    # the account deleted, even keeping its recordings: the phrase goes (the reader never shared it)
    with accounts.pool.connection() as conn:
        recordings._forget(conn, "m", True)
        assert conn.execute("select count(*) from recordings where id = %s", (rec,)).fetchone()[0] == 0
        assert conn.execute("select kind from feed where ref = %s", (rec,)).fetchone() == ("recording_gone",)
    assert not recordings.incoming(rec).exists()
