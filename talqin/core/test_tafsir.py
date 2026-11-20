"""The tafsirs sent a surah at a time (tafsir.py), and nothing else from the disk.

Run:  python -m pytest talqin/core/test_tafsir.py
"""
import gzip
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from . import tafsir


def test_a_surah_and_nothing_else(monkeypatch, tmp_path):
    folder = tmp_path / "v1" / "muyassar"
    folder.mkdir(parents=True)
    (folder / "112.json.gz").write_bytes(gzip.compress(json.dumps(["قل", "الله", "لم", "ولم"]).encode()))
    (tmp_path / "secret.json.gz").write_bytes(gzip.compress(b'"no"'))
    monkeypatch.setattr(tafsir, "DIR", tmp_path)
    app = FastAPI()
    app.include_router(tafsir.router)
    c = TestClient(app)
    r = c.get("/v1/files/tafsir/v1/muyassar/112")
    assert r.status_code == 200 and r.headers["content-encoding"] == "gzip"
    assert r.json() == ["قل", "الله", "لم", "ولم"]  # as the app reads it (its client opens the gzip)
    for bad in ["v1/muyassar/113", "v1/muyassar/0", "v1/muyassar/115", "v1/Muyassar/112", "v2/muyassar/112",
                "v1/..%2Fsecret/112", "x/muyassar/112", "v1/muyassar/112.json"]:
        assert c.get(f"/v1/files/tafsir/{bad}").status_code in (404, 422), bad
