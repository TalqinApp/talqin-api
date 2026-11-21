"""The following session's start message: a lesson's range and the pages in view reach the tracker, each checked as a
first and last word (anything else: none)."""
from types import SimpleNamespace

from . import session as following
from .session import FollowSession, lesson


def test_a_range_is_two_words_in_order():
    assert lesson([10, 40], 100) == (10, 40)
    for bad in (None, "x", 7, [5, 2], [1], [1, 2, 3], [0, 100], [-1, 5], [1.0, 2], ["1", "2"]):
        assert lesson(bad, 100) is None


def test_the_pages_in_view_reach_the_tracker(monkeypatch):
    monkeypatch.setattr(following, "_following", 0)
    started = []
    s = FollowSession.__new__(FollowSession)
    s.core = SimpleNamespace(sounds=SimpleNamespace(n_words=1000))
    s.tracker = SimpleNamespace(start=lambda *a: started.append(a))
    s.hearing = SimpleNamespace(begin=lambda: None)
    s.on, sent = False, []
    s.send = sent.append
    s.handle("control", {"type": "start", "word": None, "near": [120, 560]})
    s.handle("control", {"type": "start", "word": 7, "range": [5, 60], "near": "x"})
    s.handle("control", {"type": "start", "word": None, "near": [560, 120]})
    assert [(a[0], a[2], a[3]) for a in started] == [(None, None, (120, 560)), (7, (5, 60), None), (None, None, None)]
    assert sent == [{"type": "started"}] * 3
