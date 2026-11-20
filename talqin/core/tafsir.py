"""The tafsirs, a surah at a time: what the app shows when the reader asks what an ayah means (beside the one it has in
it, al-Muyassar). From Tafsir Center's database (CC BY 4.0, tafsir.net), made by talqin-mobile's tool/make_tafsir.py:
data/tafsir/<version>/<id>/<surah>.json.gz, each a list of the surah's ayahs' texts, numbered as Hafs counts them (the
app maps its riwayah's ayahs to these). Sent as they are kept (compressed), under /v1/files/: cached for good.
"""
import re

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from .. import config

DIR = config.DATA / "tafsir"
router = APIRouter()


@router.get("/v1/files/tafsir/{version}/{tid}/{sura}")
def tafsir(version: str, tid: str, sura: int):
    if not re.fullmatch(r"v\d{1,3}", version) or not re.fullmatch(r"[a-z_]{1,32}", tid) or not 1 <= sura <= 114:
        raise HTTPException(404)
    path = DIR / version / tid / f"{sura}.json.gz"
    if not path.is_file():
        raise HTTPException(404)
    return Response(path.read_bytes(), media_type="application/json; charset=utf-8",
                    headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
