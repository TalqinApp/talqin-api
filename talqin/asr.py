"""The model: loads the model folder once and turns 16 kHz audio into the sounds it heard.

This is the only file that knows the model. Its folder comes from the riwayah (riwayat/, config.py); to run another
model folder:  ./run.sh /path/to/model. To run it compressed to 8 bits (less memory, a little faster on slow
computers):  ./run.sh --int8
"""
import ctypes
import gc
import json
import math
import threading
import types
from pathlib import Path
import numpy as np
import torch
from transformers import AutoFeatureExtractor, Wav2Vec2BertForCTC

from .config import INT8
from .riwayat import served

SR = 16000


def quietest(wav, lo, hi, win=320):
    """Sample index of the quietest 20 ms in wav[lo:hi]: where to split audio that is too long."""
    seg = wav[lo:hi]
    energy = np.convolve(seg ** 2, np.ones(win), "valid")
    return lo + int(energy.argmin()) + win // 2


def fbank(fe, waveform):
    """SeamlessM4TFeatureExtractor._extract_fbank_features with its Python loop over the 10 ms frames done by numpy
    for all frames at once: the same numbers bit for bit, about 3 times faster (8 s of audio: 30 ms -> 10 ms)."""
    if len(waveform.shape) == 2:
        waveform = waveform[0]
    w = (np.squeeze(waveform) * (2**15)).astype(np.float64)  # Kaldi compliance: 16-bit integer scale
    n = int(1 + np.floor((w.size - 400) / 160))
    if n < 1:  # shorter than one frame
        return type(fe)._extract_fbank_features(fe, waveform)
    frames = np.lib.stride_tricks.sliding_window_view(w, 400)[::160][:n]
    frames = frames - frames.mean(axis=1, keepdims=True)  # remove_dc_offset
    frames[:, 1:] -= 0.97 * frames[:, :-1]  # preemphasis
    frames[:, 0] *= 1 - 0.97
    frames *= fe.window.astype(np.float64)
    spec = np.fft.rfft(frames, n=512, axis=1).astype(np.complex64)
    spec = np.abs(spec, dtype=np.float64) ** 2.0
    spec = np.maximum(1.192092955078125e-07, np.dot(fe.mel_filters.T, spec.T))
    return np.asarray(np.log(spec), np.float32).T


def relative_key_attention(self, hidden_states, attention_mask=None, relative_position_embeddings=None,
                           output_attentions=False):
    """transformers' Wav2Vec2BertSelfAttention.forward for "relative_key" positions, the same math with less work.
    transformers looks up a position vector (64 numbers) for every pair of frames, a time x time x 64 table in each
    of the 24 layers, and scores each query against it. There are only 73 different vectors (a key 64 frames
    before the query to 8 after; farther keys share the end ones), so this scores each query against the 73 once,
    then picks each pair's score. On a GTX 1050 Ti: 1.2 times faster for 8 s of audio, 1.4 for 16-25 s, and less
    GPU memory. Tested on 66 clips: the same sounds; a confidence may differ by 1% (rounding)."""
    b, n, _ = hidden_states.size()
    h, d = self.num_heads, self.head_size
    query = self.linear_q(hidden_states).view(b, -1, h, d).transpose(1, 2)
    key = self.linear_k(hidden_states).view(b, -1, h, d).transpose(1, 2)
    value = self.linear_v(hidden_states).view(b, -1, h, d).transpose(1, 2)
    scores = torch.matmul(query, key.transpose(-2, -1)) / math.sqrt(d)
    left, right = self.left_max_position_embeddings, self.right_max_position_embeddings
    pos = torch.arange(n, device=hidden_states.device)
    dist = (pos.view(1, -1) - pos.view(-1, 1)).clamp(-left, right) + left  # which of the 73 vectors, per pair
    rel = torch.matmul(query, self.distance_embedding.weight.to(query.dtype).t()) / math.sqrt(d)
    scores = scores + rel.gather(-1, dist.expand(b, h, n, n))
    if attention_mask is not None:
        scores = scores + attention_mask
    probs = self.dropout(torch.softmax(scores, dim=-1))
    out = torch.matmul(probs, value).transpose(1, 2).reshape(b, -1, h * d)
    return self.linear_out(out), probs


def faster_features(fe):
    """Use fbank() in the feature extractor, if it gives exactly its numbers (a newer transformers could differ)."""
    if type(fe).__name__ != "SeamlessM4TFeatureExtractor":
        return False
    test = np.random.default_rng(0).normal(0, 0.1, SR).astype(np.float32)
    if not np.array_equal(fe._extract_fbank_features(test), fbank(fe, test)):
        return False
    fe._extract_fbank_features = types.MethodType(fbank, fe)
    return True


def faster_attention(model):
    """Use relative_key_attention in every relative_key attention layer, if it gives what transformers' own code
    gives on random input (a newer transformers could differ)."""
    layers = [m for m in model.modules() if type(m).__name__ == "Wav2Vec2BertSelfAttention"
              and getattr(m, "position_embeddings_type", None) == "relative_key"]
    if not layers:
        return False
    m, w = layers[0], layers[0].distance_embedding.weight
    x = torch.randn(1, 50, m.num_heads * m.head_size, generator=torch.Generator().manual_seed(0)).to(w.device, w.dtype)
    with torch.inference_mode(), torch.autocast(w.device.type, dtype=torch.float16, enabled=w.device.type == "cuda"):
        want, got = m(x)[0].float(), relative_key_attention(m, x)[0].float()
    if not torch.allclose(got, want, rtol=0.01, atol=0.01 * want.abs().max().item()):
        return False
    for m in layers:
        m.forward = types.MethodType(relative_key_attention, m)
    return True


class Ear:
    def __init__(self, model_dir=None, int8=INT8):
        model_dir = model_dir or served()[0].model_dir()  # the default riwayah's judging model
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
        for name, ok in (("features", faster_features(self.fe)), ("attention", faster_attention(self.model))):
            if not ok:
                print(f"note: the faster {name} code does not fit this model or transformers version; using the original")
        self.lock = threading.Lock()  # one model, one job at a time
        # The first run is slower (CUDA sets itself up, ~0.2 s on a GPU): done now, not on the first recitation.
        self.hear(np.random.default_rng(0).normal(0, 1e-3, 2 * SR).astype(np.float32))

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
