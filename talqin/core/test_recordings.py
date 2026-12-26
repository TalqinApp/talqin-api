"""The shared recordings (recordings.py), on a real PostgreSQL and the real streaming model: kept once and only for
their reader (or a guest's install, a few an hour), cut at the pauses with each word's time (checked against the
reciter's own word times), read by the dashboard through the feed with its key only, and deleted or only unlinked as
the reader asks.

Run (the database as for test_accounts.py; a reciter's ayah files and word times from cut_ayahs.py and word_times.py):
  TALQIN_TEST_DATABASE=postgresql://talqin:test@127.0.0.1:55432/talqin \
  TALQIN_TEST_RECITER=/path/to/reciters/warsh/mahmoud_khalil_hussary \
  STREAM_MODEL_DIR=<the streaming model's folder> python -m pytest talqin/core/test_recordings.py
"""
import io
import json
import os
import subprocess
import time
import wave
from pathlib import Path

import jwt
import numpy as np
import pytest
import soundfile
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from .. import config
from . import accounts, recordings
from .test_accounts import KEY, URL, as_

RECITER = os.environ.get("TALQIN_TEST_RECITER")
STAFF = {"Authorization": "Bearer staff-key-of-the-test"}
SR = 16000
RID = "0123456789abcdef0123456789abcdef-0"
PHONE, OTHER = "c" * 32, "d" * 32  # two installs' ids


def wav(pcm16):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm16.astype("<i2").tobytes())
    return out.getvalue()


def signed_in(uid, name, email):
    now = int(time.time())
    t = jwt.encode({"iss": f"https://securetoken.google.com/{accounts.PROJECT}", "aud": accounts.PROJECT, "sub": uid,
                    "iat": now, "exp": now + 3600, "auth_time": now, "name": name, "email": email}, KEY,
                   algorithm="RS256", headers={"kid": "test"})
    return {"Authorization": f"Bearer {t}"}


@pytest.fixture
def client(monkeypatch, tmp_path):
    if not URL:
        pytest.skip("no TALQIN_TEST_DATABASE")
    monkeypatch.setattr(accounts, "signing_key", lambda t: KEY.public_key())
    monkeypatch.setattr(accounts, "DATABASE", URL)
    monkeypatch.setattr(recordings, "DIR", tmp_path)
    monkeypatch.setattr(recordings, "STAFF_TOKEN", "staff-key-of-the-test")
    accounts.open_db()
    with accounts.pool.connection() as conn:
        conn.execute("truncate readers, readers_gone, recordings, feed, device_keys, publish_choices cascade")
    app = FastAPI()
    app.include_router(accounts.router)
    app.include_router(recordings.router)
    yield TestClient(app)
    accounts.close_db()


@pytest.fixture(scope="module")
def recitation():
    """Al-Ikhlas from the reciter's ayah files, a second between ayahs (a reader's pauses), over a room's quiet hiss;
    and the pieces a phone's tracker sends: each ayah's words, its first and last sounds about where they are."""
    if not RECITER:
        pytest.skip("no TALQIN_TEST_RECITER")
    quran = json.load(open(config.DATA / "warsh/core/quran.json", encoding="utf-8"))["words"]
    folder = Path(RECITER)
    starts = json.load(open(folder / "words/112.json"))
    parts, pieces, ayahs, at = [np.zeros(SR, np.int16)], [], [], 1.0
    for ayah in range(1, 5):
        r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(folder / f"112{ayah:03d}.mp3"), "-ac", "1", "-ar",
                            str(SR), "-f", "s16le", "-"], capture_output=True, check=True)
        pcm = np.frombuffer(r.stdout, "<i2")
        words = [w for w, (_, s, a) in enumerate(quran) if s == 112 and a == ayah]
        t = starts[str(ayah)]
        pieces.append({"t0": round(at + t[0], 2), "t1": round(at + t[-1] + 0.1, 2),
                       "w0": words[0], "w1": words[-1], "heard": "..."})
        ayahs.append((at, len(pcm) / SR, words, t))
        parts += [pcm, np.zeros(SR, np.int16)]
        at += len(pcm) / SR + 1
    audio = np.concatenate(parts).astype(np.float64)
    audio += np.random.default_rng(1).normal(0, 20, len(audio))  # about -64 dB: a quiet room
    return wav(np.clip(audio, -32768, 32767).astype(np.int16)), pieces, ayahs


def meta(pieces, publish=False):
    return {"riwayah": "warsh", "mode": "follow", "app": "1.1.0", "tracking": "device", "at": "2026-11-07T09:00:00Z",
            "device": PHONE, "publish": publish, "reader": {"sex": "M", "tajweed": "knows"}, "pieces": pieces,
            "screen": "lesson", "context": {"step": "recite"}}


def test_where_it_was_recited_checked():
    """The screen a short word, the context a few short values: anything else is refused (422)."""
    piece = [{"t0": 0, "t1": 1, "w0": 1, "w1": 2}]
    def ok(**extra):
        try:
            recordings.check_meta({"riwayah": "warsh", "pieces": piece, **extra}, 2)
            return True
        except HTTPException as e:
            assert e.status_code == 422
            return False
    assert ok() and ok(screen="challenge", context={"game": "hidden", "level": "hard"}) and ok(screen="find")
    assert not ok(screen="Lesson!") and not ok(screen="x" * 21) and not ok(screen=3)
    assert not ok(context={"step": {"nested": 1}}) and not ok(context={"k": "v" * 41}) and not ok(context=["a"])
    assert not ok(context={f"k{i}": i for i in range(9)})


def send(client, rid, audio, pieces, headers, guest=None, publish=False):
    """A reader's recording (with their headers), or a guest's from the install [guest]."""
    address = f"/v1/devices/{guest}/recordings/{rid}" if guest else f"/v1/me/recordings/{rid}"
    return client.put(address, data={"meta": json.dumps(meta(pieces, publish))},
                      files={"audio": ("r.wav", audio, "audio/wav")}, headers=headers)


def events(client, after=0):
    return client.get(f"/v1/staff/feed?after={after}", headers=STAFF).json()["events"]


def test_only_its_reader_and_only_once(client, recitation):
    audio, pieces, _ = recitation
    assert send(client, RID, audio, pieces, {}).status_code == 401
    assert send(client, "not-an-id", audio, pieces, as_("a")).status_code == 422
    assert send(client, RID, b"RIFF....not audio", pieces, as_("a")).status_code == 422
    assert send(client, RID, audio, [{"t0": 5, "t1": 999, "w0": 1, "w1": 2}], as_("a")).status_code == 422
    assert send(client, RID, audio, pieces, as_("a")).json() == {"kept": True}
    assert send(client, RID, audio, pieces, as_("a")).json() == {"kept": True}  # the answer was lost: sent again
    assert send(client, RID, audio, pieces, as_("b")).status_code == 409  # another reader's id
    with accounts.pool.connection() as conn:
        assert conn.execute("select count(*) from recordings").fetchone()[0] == 1


def test_cut_at_the_pauses_with_each_words_time(client, recitation):
    if not (Path(recordings.served()[0].stream_dir()) / "model.int8.onnx").is_file():
        pytest.skip("no streaming model (STREAM_MODEL_DIR)")
    audio, pieces, ayahs = recitation
    send(client, RID, audio, pieces, signed_in("reader-a", "Abdullah", "reader@example.com"))
    assert recordings.work_one({}) and not recordings.work_one({})
    assert not recordings.incoming(RID).exists()  # only the pieces are kept

    got = events(client)
    assert [(e["kind"], e["ref"]) for e in got] == [("reader", "reader-a"), ("recording", RID)]
    assert got[0]["data"] == {"name": "Abdullah", "email": "reader@example.com"}
    rec = got[1]["data"]
    assert rec["uid"] == "reader-a" and rec["reader"] == {"sex": "M", "tajweed": "knows"} and rec["mode"] == "follow"
    assert (rec["guest"], rec["device"], rec["publish"]) == (False, PHONE, False)  # a reader's, from this install
    assert (rec["screen"], rec["context"]) == ("lesson", {"step": "recite"})  # where it was recited
    assert len(rec["pieces"]) == 4
    end = 0
    for p, (at, seconds, words, starts) in zip(rec["pieces"], ayahs):
        assert (p["sura"], p["ayah0"], p["ayah1"], p["w0"], p["w1"]) == (112, p["n"] + 1, p["n"] + 1, words[0], words[-1])
        assert p["at"] >= end - 0.01  # never into the piece before
        end = p["at"] + p["seconds"]
        assert p["at"] <= at + starts[0] - 0.2 and end >= at + starts[-1] + 0.5  # the whole ayah's voice, and quiet
        flac, sr = soundfile.read(recordings.files_of(RID) / f"{p['n']}.flac", dtype="int16")
        assert sr == SR and abs(len(flac) / SR - p["seconds"]) < 0.01
        # the first word as the voice starts; the others where the model heard them in the reciter's own ayah file
        # (word_times.py's times, less the 0.22 s it added and the model's delay)
        assert abs(p["words"][0][1] - p["voice"][0]) < 0.15, p["n"]
        for (w, s, e), want in list(zip(p["words"], starts))[1:]:
            assert abs(p["at"] + s - (at + want - 0.22 - recordings.DELAY)) < 0.15, (p["n"], w)
        for w, s, e in p["words"]:
            assert s <= e <= p["seconds"]
    assert p["at"] + p["seconds"] <= len(audio) / 2 / SR + 0.01

    r = client.get(f"/v1/staff/audio/{RID}/0.flac", headers=STAFF)
    assert r.status_code == 200 and r.headers["content-type"] == "audio/flac" and r.content[:4] == b"fLaC"
    assert client.get(f"/v1/staff/audio/{RID}/0.flac").status_code == 401
    assert client.get("/v1/staff/feed", headers={"Authorization": "Bearer guess"}).status_code == 401
    assert client.get(f"/v1/staff/audio/{RID}/9.flac", headers=STAFF).status_code == 404

    # the reader asks for their recordings to go: here, and the dashboard told
    assert client.delete("/v1/me/recordings", headers=as_("reader-a")).json() == {"deleted": 1}
    assert not recordings.files_of(RID).exists()
    assert [(e["kind"], e["ref"]) for e in events(client, got[-1]["seq"])][-1] == ("recording_gone", RID)


def test_deleting_the_account_keeps_or_deletes_its_recordings(client, recitation):
    audio, pieces, _ = recitation
    keep, gone = "a" * 32 + "-0", "b" * 32 + "-0"
    send(client, keep, audio, pieces, as_("keeper"))
    send(client, gone, audio, pieces, as_("leaver"))
    assert client.delete("/v1/me?recordings=keep", headers=as_("keeper")).status_code == 200
    assert client.delete("/v1/me", headers=as_("leaver")).status_code == 200  # by default, the recordings go too
    with accounts.pool.connection() as conn:
        assert conn.execute("select id, uid from recordings").fetchall() == [(keep, None)]  # kept, linked to no one
        assert conn.execute("select count(*) from readers").fetchone()[0] == 0
    assert recordings.incoming(keep).exists() and not recordings.incoming(gone).exists()
    kinds = [(e["kind"], e["ref"]) for e in events(client)]
    assert ("reader_gone", "keeper") in kinds and ("recording_gone", gone) in kinds
    assert kinds.index(("recording_gone", gone)) < kinds.index(("reader_gone", "leaver"))


def test_published_only_as_they_agree(client, recitation):
    audio, pieces, _ = recitation
    r1, r2, g1 = "1" * 32 + "-0", "2" * 32 + "-0", "3" * 32 + "-0"
    send(client, r1, audio, pieces, as_("reader-a"), publish=True)
    send(client, r2, audio, pieces, as_("reader-b"))
    send(client, g1, audio, pieces, {}, guest=PHONE, publish=True)

    def published():
        with accounts.pool.connection() as conn:
            return dict(conn.execute("select id, publish from recordings").fetchall())

    assert published() == {r1: True, r2: False, g1: True}
    # they change their minds: on all they shared (a guest's from that install)
    assert client.put("/v1/me/publish", json={"publish": False}, headers=as_("reader-a")).json() == {"updated": 1}
    assert client.put(f"/v1/devices/{PHONE}/publish", json={"publish": False}).json() == {"updated": 1}
    assert client.put("/v1/me/publish", json={"publish": True}, headers=as_("reader-b")).json() == {"updated": 1}
    assert client.put("/v1/me/publish", json={"publish": True}, headers=as_("reader-c")).json() == {"updated": 0}
    assert published() == {r1: False, r2: True, g1: False}
    assert client.put("/v1/me/publish", json={"publish": True}).status_code == 401
    assert client.put("/v1/devices/not-an-id/publish", json={"publish": True}).status_code == 422
    got = [(e["ref"], e["data"]) for e in events(client) if e["kind"] == "publish"]  # nothing told for reader-c
    assert got == [("reader-a", {"publish": False}), (PHONE, {"publish": False, "guest": True}),
                   ("reader-b", {"publish": True})]
    if (Path(recordings.served()[0].stream_dir()) / "model.int8.onnx").is_file():
        assert recordings.work_one({})  # cut after the change: the feed tells the choice as it is now
        rec = next(e["data"] for e in events(client) if e["kind"] == "recording")
        assert rec["publish"] is False


def test_a_guests_recordings(client, recitation, monkeypatch):
    audio, pieces, _ = recitation
    g1, g2, mine = "e" * 32 + "-0", "e" * 32 + "-1", "f" * 32 + "-0"
    assert send(client, g1, audio, pieces, {}, guest=PHONE).json() == {"kept": True}  # no account
    assert send(client, g1, audio, pieces, {}, guest=PHONE).json() == {"kept": True}  # sent again: kept once
    assert send(client, g1, audio, pieces, {}, guest=OTHER).status_code == 409  # another install's id
    assert send(client, g1, audio, pieces, as_("reader-a")).status_code == 409  # nor a reader's
    assert send(client, g1, audio, pieces, {}, guest="not-an-id").status_code == 422
    monkeypatch.setattr(recordings, "GUEST_PER_HOUR", 1)
    assert send(client, g2, audio, pieces, {}, guest=PHONE).status_code == 429  # a second one this hour
    monkeypatch.setattr(recordings, "GUEST_PER_HOUR", 30)
    assert send(client, g2, audio, pieces, {}, guest=PHONE).json() == {"kept": True}
    send(client, mine, audio, pieces, as_("reader-a"))  # signed in on the same install later
    with accounts.pool.connection() as conn:
        rows = conn.execute("select id, uid, device, guest from recordings order by id").fetchall()
    assert rows == [(g1, None, PHONE, True), (g2, None, PHONE, True), (mine, "reader-a", PHONE, False)]
    # the guest deletes what they shared from this install: their own only, not what they sent signed in
    assert client.delete(f"/v1/devices/{PHONE}/recordings").json() == {"deleted": 2}
    with accounts.pool.connection() as conn:
        assert conn.execute("select id from recordings").fetchall() == [(mine,)]
    assert not recordings.incoming(g1).exists() and recordings.incoming(mine).exists()
    assert [e["ref"] for e in events(client) if e["kind"] == "recording_gone"] == [g1, g2]
    # and a few an hour from one internet address, whatever installs it claims (the address nginx saw, not one the
    # client wrote itself)
    recordings._recent.clear()
    monkeypatch.setattr(recordings, "GUEST_PER_HOUR_ADDRESS", 1)
    there, elsewhere = {"X-Real-IP": "203.0.113.5"}, {"X-Real-IP": "203.0.113.6"}
    assert send(client, "d" * 32 + "-0", audio, pieces, there, guest=OTHER).json() == {"kept": True}
    faked = {**there, "X-Forwarded-For": "198.51.100.9"}
    assert send(client, "d" * 32 + "-1", audio, pieces, faked, guest="a" * 32).status_code == 429
    assert send(client, "d" * 32 + "-2", audio, pieces, elsewhere, guest="a" * 32).json() == {"kept": True}



def test_a_reports_phrase_cut_like_a_shared_one(client, recitation, monkeypatch, tmp_path):
    # a reader who does not share: the phrase of their report (reports.py label), cut by the worker like any piece,
    # each word timed, and what the model heard written as the app writes it (the app sends none with a report)
    if not (Path(recordings.served()[0].stream_dir()) / "model.int8.onnx").is_file():
        pytest.skip("no streaming model (STREAM_MODEL_DIR)")
    from . import mistakes, reports
    monkeypatch.setattr(mistakes, "DIR", tmp_path / "mistakes")
    audio, pieces, ayahs = recitation
    words = [w for _, _, ws, _ in ayahs for w in ws]
    client.get("/v1/me", headers=as_("reporter"))  # the account
    reports.folder().mkdir(parents=True)
    (reports.folder() / "1.wav").write_bytes(audio)
    with accounts.pool.connection() as conn:
        conn.execute("truncate reports")
        rid = conn.execute("""insert into reports (uid, word, details, reason, session, audio) values
                              ('reporter', %s, %s, 'heard_wrong', '1763460000000:1', '1.wav') returning id""",
                           (words[3], json.dumps({"clip": [3.0, 3.0 + len(audio) / 2 / SR], "mode": "memorize",
                                                  "words": [{"w": w, "v": "ok", "t0": 0, "t1": 0} for w in words]}))).fetchone()[0]
    rec = reports.label(rid)["recording"]
    assert recordings.work_one({}) and not recordings.work_one({})
    got = [e for e in events(client) if e["kind"] == "recording"]
    assert [e["ref"] for e in got] == [rec]
    data = got[0]["data"]
    assert (data["uid"], data["publish"], data["tracking"], data["mode"]) == ("reporter", False, "report", "memorize")
    p = data["pieces"][0]
    assert (p["w0"], p["w1"], p["sura"]) == (words[0], words[-1], 112)
    assert [w for w, _, _ in p["words"]] == words and all(s <= e for _, s, e in p["words"])
    starts = [s for _, s, _ in p["words"]]
    assert starts == sorted(starts) and starts[-1] > starts[0] + 5  # timed through the whole phrase
    assert p["heard"] and any("ء" <= ch <= "ي" for ch in p["heard"]), p["heard"]  # Arabic letters


def test_the_last_choice_told_counts_for_what_comes_after(client):
    """Publishing turned off on a new install: a recording sent later from an older install, which still says yes, is
    not published (the server keeps the last choice it was told, a guest install's apart)."""
    quiet, piece = wav(np.zeros(3 * SR, np.int16)), [{"t0": 0.5, "t1": 2.5, "w0": 1, "w1": 2}]
    r1, r2, g1 = "4" * 32 + "-0", "5" * 32 + "-0", "6" * 32 + "-0"
    assert client.put("/v1/me/publish", json={"publish": False}, headers=as_("reader-a")).json() == {"updated": 0}
    assert send(client, r1, quiet, piece, as_("reader-a"), publish=True).json() == {"kept": True}
    assert client.put("/v1/me/publish", json={"publish": True}, headers=as_("reader-b")).json() == {"updated": 0}
    send(client, r2, quiet, piece, as_("reader-b"))  # their yes, from another install: this one's too
    send(client, g1, quiet, piece, {}, guest=PHONE, publish=True)  # a guest: as it says (nothing told for it)
    with accounts.pool.connection() as conn:
        assert dict(conn.execute("select id, publish from recordings").fetchall()) == {r1: False, r2: True, g1: True}
    assert client.delete("/v1/me", headers=as_("reader-a")).json() == {"deleted": True}
    with accounts.pool.connection() as conn:  # their choice goes with the account
        assert conn.execute("select count(*) from publish_choices where ref = 'reader-a'").fetchone()[0] == 0


def test_a_deleted_account_forgotten_in_the_feed(client):
    """What the feed told of a deleted reader (their email and name; whose their recordings were) goes; their
    deletions stay for the copies made from it."""
    quiet, piece = wav(np.zeros(3 * SR, np.int16)), [{"t0": 0.5, "t1": 2.5, "w0": 1, "w1": 2}]
    keep, gone = "7" * 32 + "-0", "8" * 32 + "-0"
    with accounts.pool.connection() as conn:
        for uid in ("keeper", "leaver"):
            conn.execute("insert into readers (uid, email, name) values (%s, %s, 'A Reader')", (uid, f"{uid}@example.invalid"))
            accounts.log(conn, "reader", uid, {"email": f"{uid}@example.invalid", "name": "A Reader"})
    send(client, keep, quiet, piece, as_("keeper"))
    send(client, gone, quiet, piece, as_("leaver"))
    with accounts.pool.connection() as conn:  # as when they were cut (work_one)
        for rid, uid in ((keep, "keeper"), (gone, "leaver")):
            accounts.log(conn, "recording", rid, {"uid": uid, "device": PHONE, "publish": False, "pieces": piece})
    accounts.delete_reader("keeper", keep_recordings=True)
    accounts.delete_reader("leaver")
    feed = events(client)
    assert "example.invalid" not in json.dumps(feed) and "A Reader" not in json.dumps(feed)
    told = {e["ref"]: e["data"] for e in feed if e["kind"] == "recording"}
    assert told[keep] == {"publish": False, "pieces": piece} and told[gone] is None
    kinds = [(e["kind"], e["ref"]) for e in feed]
    assert ("reader_gone", "keeper") in kinds and ("reader_gone", "leaver") in kinds and ("recording_gone", gone) in kinds


def test_a_guest_install_by_its_own_key(client):
    """A guest's install that sent a key: what it shared is sent, changed or deleted only with it (its id alone, seen
    in the statistics, no longer does); one that never sent a key, by its id as before."""
    quiet, piece = wav(np.zeros(3 * SR, np.int16)), [{"t0": 0.5, "t1": 2.5, "w0": 1, "w1": 2}]
    key, other = {"X-Talqin-Device-Key": "a" * 32}, {"X-Talqin-Device-Key": "b" * 32}
    g1, g2, old = "9" * 32 + "-0", "9" * 32 + "-1", "0" * 32 + "-0"
    assert send(client, g1, quiet, piece, key, guest=PHONE).json() == {"kept": True}
    assert send(client, g2, quiet, piece, {}, guest=PHONE).status_code == 403  # its id alone
    assert send(client, g2, quiet, piece, other, guest=PHONE).status_code == 403
    assert client.put(f"/v1/devices/{PHONE}/publish", json={"publish": True}).status_code == 403
    assert client.put(f"/v1/devices/{PHONE}/publish", json={"publish": True}, headers=key).json() == {"updated": 1}
    assert client.delete(f"/v1/devices/{PHONE}/recordings", headers=other).status_code == 403
    assert client.delete(f"/v1/devices/{PHONE}/recordings", headers={"X-Talqin-Device-Key": "x"}).status_code == 422
    assert send(client, old, quiet, piece, {}, guest=OTHER).json() == {"kept": True}  # an older app: no key
    assert client.delete(f"/v1/devices/{OTHER}/recordings").json() == {"deleted": 1}
    assert client.delete(f"/v1/devices/{PHONE}/recordings", headers=key).json() == {"deleted": 1}


def test_an_upload_waits_for_a_change_of_mind_going_on(client):
    """A recording sent as the reader turns publishing off elsewhere: kept after the change, so not published (never
    the yes read before it and kept after it)."""
    import threading
    quiet, piece = wav(np.zeros(3 * SR, np.int16)), [{"t0": 0.5, "t1": 2.5, "w0": 1, "w1": 2}]
    r1 = "a" * 32 + "-0"
    assert client.put("/v1/me/publish", json={"publish": True}, headers=as_("reader-a")).json() == {"updated": 0}
    got = {}
    with accounts.pool.connection() as conn:  # the change of mind, not committed yet
        recordings.set_publish(conn, False, uid="reader-a")
        upload = threading.Thread(target=lambda: got.update(r=send(client, r1, quiet, piece, as_("reader-a"),
                                                                   publish=True)))
        upload.start()
        upload.join(1.0)
        assert upload.is_alive()  # waits for it
    upload.join(10)
    assert got["r"].json() == {"kept": True}
    with accounts.pool.connection() as conn:
        assert conn.execute("select publish from recordings where id = %s", (r1,)).fetchone()[0] is False
