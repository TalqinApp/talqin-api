"""Settings, from the environment (./run.sh sets most of them): where things are, which riwayat to load, who may call
the API from a web page."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]  # the repo
DATA = ROOT / "data"  # per riwayah: the Mushaf text, and the index built from it at the first start
MODELS = ROOT / "models"  # the default model folders (not in git)
INT8 = os.environ.get("INT8") == "1"  # the judging model compressed to 8 bits, on the CPU (./run.sh --int8)
# The riwayat this server loads (TALQIN_RIWAYAT=warsh,hafs); the first one also answers the old /api/... addresses.
RIWAYAT = [r.strip() for r in os.environ.get("TALQIN_RIWAYAT", "warsh").split(",") if r.strip()]
# Web pages at other addresses allowed to call the API (TALQIN_ORIGINS=https://talqin.app,https://...; "*": any page).
# A page at the API's own address (behind the same proxy) is always allowed, and so is an app (no browser). The
# default lets a web page on this computer's port 5173 call an API running here.
ORIGINS = [o.strip().rstrip("/") for o in
           os.environ.get("TALQIN_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",") if o.strip()]


def model_dir(riwayah, kind, default):
    """A riwayah's model folder (kind "judge" or "stream"): <RIWAYAH>_MODEL_DIR / <RIWAYAH>_STREAM_MODEL_DIR; for the
    first riwayah also MODEL_DIR / STREAM_MODEL_DIR (./run.sh <folder>, --stream <folder>); else models/<default>."""
    name = {"judge": "MODEL_DIR", "stream": "STREAM_MODEL_DIR"}[kind]
    path = os.environ.get(f"{riwayah.upper()}_{name}") or (os.environ.get(name) if riwayah == RIWAYAT[0] else None)
    return Path(path or MODELS / default).resolve()
