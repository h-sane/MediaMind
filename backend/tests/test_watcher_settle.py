"""The watcher's settle step: one folder whose drive doesn't answer (a locked vault) never holds
up the arrivals of every other watched folder."""

import os

from PIL import Image

from mediamind.core import watcher_settle
from mediamind.core.watcher_settle import SettleTracker


def test_a_drive_that_does_not_answer_is_tried_once_per_pass_and_never_blocks_others(tmp_path, monkeypatch):
    local = tmp_path / "new.jpg"
    Image.new("RGB", (8, 8)).save(local)
    vault = [rf"\\vault\share\v{i}.jpg" for i in range(50)]

    calls = []
    real_stat = os.stat

    def stat(path, *a, **k):
        calls.append(str(path))
        if str(path).startswith("\\\\vault"):
            raise OSError("the network name is no longer available")
        return real_stat(path, *a, **k)

    monkeypatch.setattr(watcher_settle.os, "stat", stat)
    clock = [0.0]
    tracker = SettleTracker(settle_seconds=2, clock=lambda: clock[0])
    tracker.hold("vault", vault)
    tracker.hold("inbox", [str(local)])

    assert tracker.release() == {}  # the inbox file's size is seen, not yet steady
    assert sum(c.startswith("\\\\vault") for c in calls) == 1
    clock[0] = 5.0
    assert tracker.release() == {"inbox": [str(local)]}
    assert sum(c.startswith("\\\\vault") for c in calls) == 2  # one try per pass, not 50

    # The vault's files stay held and go on once its drive answers.
    monkeypatch.setattr(watcher_settle.os, "stat", lambda p, *a, **k: real_stat(local))
    monkeypatch.setattr(watcher_settle, "_opens", lambda p: True)
    monkeypatch.setattr(watcher_settle, "unfinished", lambda p: None)
    tracker.release()
    clock[0] = 10.0
    assert sorted(tracker.release()["vault"]) == sorted(vault)
