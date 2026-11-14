"""The judge's own safety, for the live judge at home (deploy/private/README.md): how many recitations run, the GPU's and
the CPU's temperatures, and whether new recitations are taken. New ones are refused at GPU 80 C or CPU 82 C, and while
the drain file exists (deploy/private/send.sh: an update waits until the running ones end). Core's line (talqin/core/
line.py) reads all of it at GET /v1/health and lowers the places before that (its heat brake).

Settings: JUDGE_GPU_MAX (80), JUDGE_CPU_MAX (82), JUDGE_DRAIN_FILE (none: never drained), JUDGE_STARTS_LOG (a line
per start, so power cuts show; none: not kept), JUDGE_NEED_GPU=1 (refuse to start on the CPU).
"""
import glob
import os
import subprocess
import threading
import time
from pathlib import Path

GPU_MAX = float(os.environ.get("JUDGE_GPU_MAX", "80"))
CPU_MAX = float(os.environ.get("JUDGE_CPU_MAX", "82"))
DRAIN = os.environ.get("JUDGE_DRAIN_FILE", "")
STARTS_LOG = os.environ.get("JUDGE_STARTS_LOG", "")
NEED_GPU = os.environ.get("JUDGE_NEED_GPU") == "1"
EVERY_S = 3  # temperatures are read again at most this often

_lock = threading.Lock()
_running = 0
_read = (0.0, None, None)  # (when, GPU C, CPU C)
_since = time.time()


def gpu_c():
    """The hottest GPU's temperature (nvidia-smi), or None."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=5).stdout
        return max(float(x) for x in out.split())
    except Exception:
        return None


def cpu_c():
    """The CPU's temperature: AMD's k10temp (Tctl) or Intel's coretemp, else the hottest thermal zone; None if none."""
    best = []
    for h in glob.glob("/sys/class/hwmon/hwmon*"):
        try:
            name = open(f"{h}/name").read().strip()
        except OSError:
            continue
        if name in ("k10temp", "coretemp", "zenpower"):
            for f in glob.glob(f"{h}/temp*_input"):
                try:
                    best.append(int(open(f).read()) / 1000)
                except (OSError, ValueError):
                    pass
    if not best:
        for f in glob.glob("/sys/class/thermal/thermal_zone*/temp"):
            try:
                best.append(int(open(f).read()) / 1000)
            except (OSError, ValueError):
                pass
    return max(best) if best else None


def temps():
    """(GPU C, CPU C), read again when older than EVERY_S."""
    global _read
    with _lock:
        if time.time() - _read[0] < EVERY_S:
            return _read[1], _read[2]
    g, c = gpu_c(), cpu_c()
    with _lock:
        _read = (time.time(), g, c)
    return g, c


def draining():
    return bool(DRAIN) and Path(DRAIN).exists()


def refusing():
    """Why new recitations are refused now: [] when they are taken; "hot", "draining"."""
    g, c = temps()
    why = []
    if (g is not None and g >= GPU_MAX) or (c is not None and c >= CPU_MAX):
        why.append("hot")
    if draining():
        why.append("draining")
    return why


class Running:
    """Counts a recitation's WebSocket while it is open:  with guard.Running(): ..."""

    def __enter__(self):
        global _running
        with _lock:
            _running += 1

    def __exit__(self, *exc):
        global _running
        with _lock:
            _running -= 1


def running():
    return _running


def health(device):
    """GET /v1/health: what core's line needs (device: where the model runs, "cuda" or "cpu")."""
    g, c = temps()
    return {"ok": True, "device": device, "running": _running, "gpu_c": g, "cpu_c": c, "refusing": refusing(),
            "up_s": round(time.time() - _since)}


def started(engines):
    """At the start: refuse the CPU when the GPU is needed (JUDGE_NEED_GPU=1), and note the start (JUDGE_STARTS_LOG)."""
    devices = sorted({e.ear.device for e in engines})
    if NEED_GPU and devices != ["cuda"]:
        raise SystemExit(f"the judge needs the GPU (JUDGE_NEED_GPU=1), the model is on {devices}")
    if STARTS_LOG:
        with open(STARTS_LOG, "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} started on {', '.join(devices)}\n")
