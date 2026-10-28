"""The model: loads the model folder once and turns 16 kHz audio into the sounds it heard.

This is the only file that knows the model. To run another model folder:  ./run.sh /path/to/model
To run it compressed to 8 bits (less memory, a little faster on slow computers):  ./run.sh --int8
"""
import ctypes
import gc
import json
import os
import threading
from pathlib import Path

import numpy as np
import torch
from transformers import AutoFeatureExtractor, Wav2Vec2BertForCTC

ROOT = Path(__file__).resolve().parents[1]
MODEL_DIR = Path(os.environ.get("MODEL_DIR", ROOT / "models" / "talqin_model_v1_0")).resolve()
INT8 = os.environ.get("INT8") == "1"
SR = 16000


def quietest(wav, lo, hi, win=320):
    """Sample index of the quietest 20 ms in wav[lo:hi]: where to split audio that is too long."""
    seg = wav[lo:hi]
    energy = np.convolve(seg ** 2, np.ones(win), "valid")
    return lo + int(energy.argmin()) + win // 2


class Ear:
    def __init__(self, model_dir=MODEL_DIR, int8=INT8):
        self.name, self.int8 = model_dir.name, int8
        self.vocab = json.load(open(model_dir / "vocab_beta.json", encoding="utf-8"))
        self.tokens = {i: t for t, i in self.vocab.items()}
        self.fe = AutoFeatureExtractor.from_pretrained(model_dir)
        self.device = "cuda" if torch.cuda.is_available() and not int8 else "cpu"  # 8-bit models run on the CPU only
        # A GPU runs in fp16 (half the memory, about the same speed); a CPU runs in fp32.
        dtype = torch.float16 if self.device == "cuda" else torch.float32
        self.model = Wav2Vec2BertForCTC.from_pretrained(model_dir, torch_dtype=dtype).to(self.device).eval()
        if int8:  # the encoder's layers to 8 bits (most of the work); the output layer that scores each sound stays
            torch.ao.quantization.quantize_dynamic(self.model.wav2vec2_bert, {torch.nn.Linear}, dtype=torch.qint8,
                                                   inplace=True)
            gc.collect()  # the full-size layers are only freed by the garbage collector
            try:  # give their memory back to the system (Linux keeps it otherwise)
                ctypes.CDLL("libc.so.6").malloc_trim(0)
            except (OSError, AttributeError):  # not Linux
                pass
        self.lock = threading.Lock()  # one model, one job at a time

    def hear(self, wav):
        """(tokens, confidence % of each, time in s of each from the start of wav) for 16 kHz float audio."""
        try:
            return self._hear(wav)
        except torch.OutOfMemoryError:  # not enough free GPU memory: split at a quiet point and hear each half
            torch.cuda.empty_cache()
            if len(wav) < 4 * SR:
                raise
            cut = quietest(wav, len(wav) // 3, 2 * len(wav) // 3)
            a, b = self.hear(wav[:cut]), self.hear(wav[cut:])
            return a[0] + b[0], a[1] + b[1], a[2] + [t + cut / SR for t in b[2]]

    def memory(self):
        """Memory use for the server log: GPU memory held by the model, its peak during the last call, the whole
        card (other programs use it too), and this process's RAM (Linux only)."""
        proc = Path("/proc/self/status")
        ram = (f"RAM {int(next(x for x in open(proc) if x.startswith('VmRSS')).split()[1]) / 2**20:.1f} GB"
               if proc.exists() else "")
        if self.device != "cuda":
            return ram or "CPU"
        free, total = torch.cuda.mem_get_info()
        return (f"VRAM model {torch.cuda.memory_reserved() / 2**30:.2f} GB (peak this call "
                f"{torch.cuda.max_memory_allocated() / 2**30:.2f}) · card {(total - free) / 2**30:.1f}/"
                f"{total / 2**30:.1f} GB" + (f" · {ram}" if ram else ""))

    def _hear(self, wav):
        feats = self.fe(wav, sampling_rate=SR, return_tensors="pt").input_features
        if self.device == "cuda":
            torch.cuda.reset_peak_memory_stats()
        with self.lock, torch.inference_mode(), \
                torch.autocast(self.device, dtype=torch.float16, enabled=self.device == "cuda"):
            logits = self.model(input_features=feats.to(self.device, self.model.dtype)).logits[0].float()
        p, ids = logits.softmax(-1).max(-1)
        step = len(wav) / SR / max(len(ids), 1)  # seconds per output frame (about 0.04)
        out, conf, times, last = [], [], [], 0
        for f, (i, q) in enumerate(zip(ids.tolist(), p.tolist())):
            if i and i == last:
                conf[-1] = max(conf[-1], q)
            elif i:
                out.append(self.tokens[i])
                conf.append(q)
                times.append(round(f * step, 3))
            last = i
        return out, [round(q * 100) for q in conf], times


_w = np.ones(SR, np.float32)
_w[8000:8320] = 0
assert 8000 <= quietest(_w, 0, SR) <= 8320
