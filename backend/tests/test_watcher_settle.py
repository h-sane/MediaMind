"""The watcher's settle step: one folder whose drive doesn't answer (a locked vault) never holds
up the arrivals of every other watched folder."""

import os
import threading

from PIL import Image

from mediamind.core import watcher_settle
from mediamind.core.watcher_settle import SettleTracker


def test_a_drive_that_does_not_answer_is_tried_once_per_pass_and_never_blocks_others(tmp_path, monkeypatch):
    local = tmp_path / "new.jpg"
    Image.new("RGB", (8, 8)).save(local)
    vault = [f"//vault/share/v{i}.jpg" for i in range(50)]  # with "/", a folder can be told from its file on Linux too

    calls = []
    real_stat = os.stat

    def stat(path, *a, **k):
        calls.append(str(path))
        if str(path).startswith("//vault"):
            raise OSError("the network name is no longer available")
        return real_stat(path, *a, **k)

    monkeypatch.setattr(watcher_settle.os, "stat", stat)
    clock = [0.0]
    tracker = SettleTracker(settle_seconds=2, clock=lambda: clock[0])
    tracker.hold("vault", vault)
    tracker.hold("inbox", [str(local)])

    assert tracker.release() == {}  # the inbox file's size is seen, not yet steady
    assert sum(c.startswith("//vault") for c in calls) == 2  # the file, then its folder
    clock[0] = 5.0
    assert tracker.release() == {"inbox": [str(local)]}
    assert sum(c.startswith("//vault") for c in calls) == 4  # one file tried per pass, not 50

    # The vault's files stay held and go on once its drive answers.
    monkeypatch.setattr(watcher_settle.os, "stat", lambda p, *a, **k: real_stat(local))
    monkeypatch.setattr(watcher_settle, "_opens", lambda p: True)
    monkeypatch.setattr(watcher_settle, "unfinished", lambda p: None)
    tracker.release()
    clock[0] = 10.0
    assert sorted(tracker.release()["vault"]) == sorted(vault)


def test_a_damaged_file_holds_up_only_itself(tmp_path, monkeypatch):
    """One damaged video on a vault kept every waiting file of its folder unread, at every start."""
    good, bad = tmp_path / "good.jpg", tmp_path / "bad.mp4"
    Image.new("RGB", (8, 8)).save(good)
    bad.write_bytes(b"x")
    real_stat, broken, calls, me = os.stat, [True], [], threading.get_ident()

    def stat(path, *a, **k):
        if str(path) == str(bad):
            if threading.get_ident() == me:  # not a watcher some earlier test left running
                calls.append(path)
            if broken[0]:
                raise OSError(22, "I/O device error")
        return real_stat(path, *a, **k)

    monkeypatch.setattr(watcher_settle.os, "stat", stat)
    clock = [0.0]
    tracker = SettleTracker(settle_seconds=2, clock=lambda: clock[0])
    tracker.hold("vault", [str(bad), str(good)])
    assert tracker.release() == {}
    clock[0] = 5.0
    assert tracker.release() == {"vault": [str(good)]}
    assert len(calls) == 1 and tracker.held() == []  # not asked every pass, and not "on its way in"

    monkeypatch.setattr(watcher_settle, "unfinished", lambda p: None)
    broken[0], clock[0] = False, 700.0  # it can be read again
    tracker.release()
    clock[0] = 710.0
    assert tracker.release() == {"vault": [str(bad)]}
