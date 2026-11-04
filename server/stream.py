"""The small streaming model that runs on the reciter's own device (phone or computer, in the browser).

It follows the reciter and finds the ayah there, so the server's model only judges the finished phrases at the
pauses (reciting from memory), and is not needed at all to follow or find. It writes the same sounds as the server's
model; it hears them less exactly, enough to follow but not to judge. The server only hands out its files and the
Quran as sounds (/api/sounds); the page does the rest (web/src/tracker, web/src/useRecitation.ts). Without the model,
everything runs on the server as before.

Setting: STREAM_MODEL_DIR (./run.sh --stream <folder>): a folder with model.int8.onnx and tokens.txt (an icefall
streaming Zipformer CTC exported for sherpa-onnx). Default: models/talqin_stream_v1_0.
"""
import hashlib
import json
import os
from pathlib import Path

from .checker import HARAKA, LETTER, LONG, SHADDA, SUKUN
from .quran import ROOT

DEFAULT = ROOT / "models" / "talqin_stream_v1_0"
MODEL, TOKENS = "model.int8.onnx", "tokens.txt"
BLANK = "<blk>"


class StreamModel:
    def __init__(self, folder, vocab):
        self.dir = Path(folder)
        for f in (MODEL, TOKENS):
            if not (self.dir / f).is_file():
                raise ValueError(f"no {f} in {self.dir}")
        tokens = [line.split()[0] for line in open(self.dir / TOKENS, encoding="utf-8") if line.strip()]
        unknown = [t for t in tokens if t != BLANK and t not in vocab]
        if unknown:  # the device would hear sounds the Quran index does not have: it could never place them
            raise ValueError(f"its sounds differ from the main model's: {unknown[:5]}")
        digest = hashlib.sha1()
        for f in (MODEL, TOKENS):
            digest.update((self.dir / f).read_bytes())
        self.version = digest.hexdigest()[:16]  # in the files' address: a new model is downloaded once, then cached
        # "talqin_stream_v1_0_pass1/model_stream" -> "talqin_stream_v1_0_pass1"
        self.name = self.dir.parent.name if self.dir.name.startswith("model") else self.dir.name
        self.size = (self.dir / MODEL).stat().st_size

    def file(self, version, name):
        """Path of one of its files, if the page asks for this version."""
        return self.dir / name if version == self.version and name in (MODEL, TOKENS) else None

    def info(self):
        return {"name": self.name, "version": self.version, "size": self.size,
                "model": f"/api/stream/{self.version}/{MODEL}", "tokens": f"/api/stream/{self.version}/{TOKENS}"}


def load(vocab):
    """The streaming model of STREAM_MODEL_DIR (or the default folder), or None (with the reason printed)."""
    folder = os.environ.get("STREAM_MODEL_DIR") or DEFAULT
    if not Path(folder).is_dir():
        print(f"device tracking off: no streaming model at {folder} (./run.sh --stream <folder>)", flush=True)
        return None
    try:
        model = StreamModel(folder, vocab)
    except ValueError as ex:
        print(f"device tracking off: the streaming model at {folder} cannot be used: {ex}", flush=True)
        return None
    print(f"device tracking on: streaming model {model.name} ({model.size / 2**20:.0f} MB), {folder}", flush=True)
    return model


def sounds(quran, locator, istiadha):
    """The Quran as the device searches it: the server's own sound stream, word by word, as characters (/api/sounds)."""
    data = {"chars": quran.char, "words": [quran.encode(ts) for ts in quran.toks], "spans": locator.spans,
            "basmala": [w for w, a in enumerate(quran.ayah) if a == 0], "istiadha": istiadha,
            "arabic": {"letters": LETTER, "haraka": HARAKA, "long": LONG, "shadda": SHADDA, "sukun": SUKUN}}
    data["version"] = hashlib.sha1(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
    return data
