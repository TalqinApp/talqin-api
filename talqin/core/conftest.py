# For every test here: files are kept whatever the disk's free space (the tests' folders are small: /run/user is a
# tmpfs); test_security.py checks the guard itself (limits.py).
import pytest

from . import limits


@pytest.fixture(autouse=True)
def room_on_disk(monkeypatch):
    monkeypatch.setattr(limits, "MIN_FREE", 0)
