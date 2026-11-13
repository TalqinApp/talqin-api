"""A recitation's audio frames read from its WebSocket (web.py: feed): float32 as apps always sent, or 16-bit PCM when
the start message says "audio": "int16", the same samples either way; a new start without it is float32 again.

Run:  python -m pytest talqin/test_web.py
"""
import asyncio
import json
import queue

import numpy as np

from .web import feed, pcm


class Socket:
    """What the client sends, in order, then it goes."""

    def __init__(self, *msgs):
        self.msgs = [*msgs, {"type": "websocket.disconnect"}]

    async def receive(self):
        return self.msgs.pop(0)


def text(m):
    return {"type": "websocket.receive", "text": json.dumps(m)}


def frame(b):
    return {"type": "websocket.receive", "bytes": b}


def read(*msgs):
    inbox = queue.Queue()
    asyncio.run(feed(Socket(*msgs), inbox))
    return [inbox.get_nowait() for _ in range(inbox.qsize())]


# a 16-bit microphone's samples (the app's float32 are these / 32768), the extremes too
MIC = np.array([0, 1, -1, 12345, -23456, 32767, -32768], np.int16)
AS_FLOAT = MIC.astype(np.float32) / 32768


def test_int16_gives_the_same_samples_as_float32():
    assert np.array_equal(pcm(MIC.astype("<i2").tobytes(), True), AS_FLOAT)
    assert np.array_equal(pcm(AS_FLOAT.astype("<f4").tobytes(), False), AS_FLOAT)
    assert pcm(MIC.astype("<i2").tobytes(), True).dtype == np.float32


def test_float32_without_the_field_int16_with_it_per_start():
    start = {"type": "start", "source": "mic", "word": 5, "check": False}
    got = read(
        frame(AS_FLOAT.tobytes()),  # before any start (and an old app): float32
        text({**start, "audio": "int16"}),
        frame(MIC.astype("<i2").tobytes()),
        text({"type": "stop"}),
        text(start),  # the next recitation on the same socket, from an app that sends float32
        frame(AS_FLOAT.tobytes()),
    )
    kinds = [k for k, _ in got]
    assert kinds == ["audio", "control", "audio", "control", "control", "audio", "close"]
    for k, data in got:
        if k == "audio":
            assert np.array_equal(data, AS_FLOAT)
    assert got[1][1]["audio"] == "int16"


def test_a_cut_frame_keeps_its_whole_samples():
    b = MIC.astype("<i2").tobytes()
    assert np.array_equal(pcm(b[:-1], True), AS_FLOAT[:-1])
