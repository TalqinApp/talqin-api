"""The shared recordings (recordings.py), on a real PostgreSQL and the real streaming model: kept once and only for
their reader, cut at the pauses with each word's time (checked against the reciter's own word times), read by the
dashboard through the feed with its key only, and deleted or only unlinked as the reader asks.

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
from fastapi import FastAPI
from fastapi.testclient import TestClient

from .. import config
from . import accounts, recordings
from .test_accounts import KEY, URL, as_

RECITER = os.environ.get("TALQIN_TEST_RECITER")
STAFF = {"Authorization": "Bearer staff-key-of-the-test"}
SR = 16000
RID = "0123456789abcdef0123456789abcdef-0"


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
        conn.execute("truncate readers, recordings, feed cascade")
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


def meta(pieces):
    return {"riwayah": "warsh", "mode": "follow", "app": "1.1.0", "tracking": "device", "at": "2026-11-07T09:00:00Z",
            "reader": {"sex": "M", "tajweed": "knows"}, "pieces": pieces}


def send(client, rid, audio, pieces, headers):
    return client.put(f"/v1/me/recordings/{rid}", data={"meta": json.dumps(meta(pieces))},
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
