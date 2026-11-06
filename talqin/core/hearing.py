"""The streaming model through sherpa-onnx (Python): audio in, the sounds it heard out, each with its time in the
recording. The Python copy of packages/tracker/src/hearing.ts: it hears 0.32 s slices and writes a sound about
0.3-0.5 s after it is said."""
import numpy as np
import sherpa_onnx

from .tracker import SR, Token


def recognizer(folder, threads=1):
    """The model in `folder` (model.int8.onnx, tokens.txt), shared by every recitation on this server process."""
    return sherpa_onnx.OnlineRecognizer.from_zipformer2_ctc(
        tokens=f"{folder}/tokens.txt", model=f"{folder}/model.int8.onnx", num_threads=threads, sample_rate=SR,
        feature_dim=80, decoding_method="greedy_search", provider="cpu")


class Hearing:
    def __init__(self, rec, sounds):
        self.rec, self.sounds = rec, sounds
        self.stream = rec.create_stream()
        self.fed_s = 0.0  # seconds of audio given to the model since the start
        self.segment_tokens = 0  # sounds written since the model last started afresh
        self.shown = 0  # sounds of the current result already handed out

    def begin(self):
        """A new recitation: a fresh stream, times from 0 again."""
        self.stream = self.rec.create_stream()
        self.fed_s = 0.0
        self.shown = self.segment_tokens = 0

    def feed(self, pcm):
        """New audio (16 kHz float32); returns the sounds the model wrote meanwhile."""
        self.stream.accept_waveform(SR, pcm)
        self.fed_s += len(pcm) / SR
        decoded = False
        while self.rec.is_ready(self.stream):
            self.rec.decode_stream(self.stream)
            decoded = True
        return self.collect() if decoded else []

    def flush(self):
        """The recitation ended: half a second of silence and the end of input, so the last sounds come out too."""
        self.stream.accept_waveform(SR, np.zeros(SR // 2, np.float32))
        self.stream.input_finished()
        while self.rec.is_ready(self.stream):
            self.rec.decode_stream(self.stream)
        return self.collect()

    def restart(self):
        """Start afresh, in a long silence: the model's training pieces start after a pause, and its result stays short."""
        self.rec.reset(self.stream)
        self.shown = self.segment_tokens = 0

    def collect(self):
        r = self.rec.get_result_all(self.stream)
        out = []
        for i in range(self.shown, len(r.tokens)):
            c = self.sounds.code(r.tokens[i])
            if c is not None:
                out.append(Token(c, r.start_time + r.timestamps[i]))
        self.shown = self.segment_tokens = len(r.tokens)
        return out
