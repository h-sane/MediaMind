"""A check of copies across folders comes to an end: pairs of videos that had left their folder were
found, saved slowly and closed again in every round (2026-12-25)."""

from __future__ import annotations

from contextlib import closing
from types import SimpleNamespace

from mediamind.core import arrivals, copies, video_copies
from mediamind.core.libraries import LibraryRegistry
from mediamind.store import global_people as gp_store
from mediamind.store.fingerprints import Arrival, Copy
from mediamind.store.video_prints import VideoPrint


def test_a_video_that_left_the_folder_is_no_copy_of_anything(monkeypatch):
    prints = [VideoPrint(p, lib, lib, p, 1, 1.0, None, p) for p, lib in (("here", "a"), ("left", "a"), ("other", "b"))]
    here, left, other = prints
    monkeypatch.setattr(video_copies.video_prints, "load", lambda libraries: prints)
    monkeypatch.setattr(video_copies, "_candidates", lambda mine, others: [(here, other, "lookalike"), (left, other, "lookalike")])
    monkeypatch.setattr(video_copies.video_signature, "may_share_stream", lambda a, b: False)
    found = video_copies.find(SimpleNamespace(list=lambda: []), "a", lambda key: key != "other", {},
                              lambda path, library_id: path != "left", size_of=lambda path: 1)
    assert [c.arrival.path for c in found] == ["here"]


def test_a_slow_drive_is_asked_about_new_pairs_for_a_limited_time(tmp_path, monkeypatch):
    clock, asked = [0.0], []

    def missing(self, path):
        asked.append(path)
        clock[0] += 10.0
        return False

    monkeypatch.setattr(copies.Presence, "missing", missing)
    monkeypatch.setattr(arrivals, "time", SimpleNamespace(time=lambda: 1.0, monotonic=lambda: clock[0]))
    found = [Copy(Arrival(str(tmp_path / f"{i}.mp4"), "", 1, None, "a"), "lookalike", str(tmp_path / f"o{i}.mp4"), None)
             for i in range(50)]
    with closing(gp_store.open_global_db()) as gp:
        assert len(arrivals.record_copies(gp, LibraryRegistry(), "a", found)) == 50
    assert len(asked) == 3
