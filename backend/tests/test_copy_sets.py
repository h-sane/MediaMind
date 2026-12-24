"""Every copy of a file in one set, wherever it lies; videos matched across folders; one rule for
which copy stays (the maintainer, 2026-12-20)."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from PIL import Image

from mediamind.core import copies, keeper, video_signature
from mediamind.core.dedupe import find_duplicates
from mediamind.core.scanner import scan_folder
from mediamind.store.db import open_library_db
from test_arrival_summary import _index, _picture, _register
from test_copies_elsewhere import _check, _page, client  # noqa: F401  (fixture)
from test_video_signature import _video
from test_watch_flow import _wait


@pytest.fixture(autouse=True)
def bin_(monkeypatch):
    """The Recycle Bin, as a list: what is sent there leaves the disk."""
    sent: list[str] = []

    def send(p):
        sent.append(str(p))
        os.unlink(p)

    monkeypatch.setattr("mediamind.core.video_copies.CALM_SECONDS", 0.0)
    monkeypatch.setattr("mediamind.core.video_copies.Filler.start", lambda self: None)  # run by the test that is about it
    monkeypatch.setattr("send2trash.send2trash", send)
    monkeypatch.setattr("mediamind.core.safety.recycle_bin_supported", lambda p: True)
    return sent


def _saved_again(src: Path, dest: Path) -> Path:
    """The same video with another creation date in its header, as a messenger writes it."""
    data = bytearray(src.read_bytes())
    at = data.index(b"mvhd") + 8  # version and flags, then the creation time
    data[at:at + 4] = (int.from_bytes(data[at:at + 4], "big") + 3600).to_bytes(4, "big")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    assert dest.stat().st_size == src.stat().st_size and dest.read_bytes() != src.read_bytes()
    return dest


def _role(client, lib_id: str, role: str) -> None:
    assert client.put(f"/v1/libraries/{lib_id}/role", json={"role": role}).status_code == 200


def _answer(client, lib_id: str, group: dict, root: Path, keep: set[str]) -> dict:
    file = lambda f: {"path": f["path"] if f["folder"] else str(root / f["path"]), "size": f["size"], "mtime": f["mtime"]}
    name = lambda f: Path(f["path"]).name
    body = {"sets": [{"id": group["id"], "keep": [file(f) for f in group["files"] if name(f) in keep],
                      "remove": [file(f) for f in group["files"] if name(f) not in keep]}]}
    job = client.post(f"/v1/libraries/{lib_id}/duplicates/sets/remove", json=body).json()["job_id"]
    snap = _wait(client, lib_id, job)
    assert snap["state"] == "succeeded", snap["error"]
    return snap["result"]


def _names(group: dict) -> list[str]:
    return sorted(Path(f["path"]).name for f in group["files"])


# --- the same video saved twice --------------------------------------------------------------

def test_a_video_saved_twice_is_an_exact_copy_and_a_reencoded_one_is_not(tmp_path):
    a = _video(tmp_path / "a.mp4", 1)
    _saved_again(a, tmp_path / "b.mp4")
    (group,) = find_duplicates(list(scan_folder(tmp_path)))
    assert group.match == "exact"
    _video(tmp_path / "c.mp4", 1, gop=12, bit_rate=150_000)
    (group,) = find_duplicates(list(scan_folder(tmp_path)))
    assert len(group.files) == 3 and group.match == "near"


def test_the_digest_is_about_the_video_data(tmp_path):
    a = _video(tmp_path / "a.mp4", 1)
    b = _saved_again(a, tmp_path / "b.mp4")
    data = bytearray(a.read_bytes())
    sig = video_signature.compute(a)
    assert video_signature.same_stream(sig, video_signature.compute(b))
    assert video_signature.decode(video_signature.encode(sig)) == sig
    old = video_signature.encode(sig).rsplit(":", 1)[0]  # stored before there was a digest
    assert video_signature.decode(old).stream is None
    assert video_signature.with_stream(a, video_signature.decode(old)).stream == sig.stream
    other = video_signature.compute(_video(tmp_path / "c.mp4", 1, gop=12))
    assert not video_signature.same_stream(sig, other) and len(data) > 0


def test_sets_of_an_earlier_check_are_corrected_without_a_new_one(client, tmp_path):
    root = tmp_path / "INBOX"
    lib_id = _register(client, root)
    _saved_again(_video(root / "a.mp4", 1), root / "b.mp4")
    _check(client, lib_id)
    conn = open_library_db(root)
    conn.execute("UPDATE main.duplicate_groups SET match = 'near'")  # as the check called it before
    conn.commit()
    conn.close()
    copies.record_folder(client.app.state.registry, lib_id)
    assert [g["match"] for g in _page(client, lib_id)["groups"]] == ["exact"]


# --- videos in other folders -----------------------------------------------------------------

def test_videos_are_matched_across_folders(client, tmp_path):
    inbox, far = tmp_path / "INBOX", tmp_path / "KESTREL"
    inbox_id, far_id = _register(client, inbox), _register(client, far)
    _video(far / "same.mp4", 1)
    _saved_again(far / "same.mp4", inbox / "same again.mp4")
    _video(far / "big.mp4", 2)
    _video(inbox / "small.mp4", 2, size=(80, 60), bit_rate=150_000)
    _video(far / "short.mp4", 5)
    _video(inbox / "long.mp4", 5, frames=180, then_seed=7)
    _video(inbox / "alone.mp4", 9)
    _check(client, far_id)
    assert _check(client, inbox_id)["elsewhere"] == 3
    groups = {tuple(_names(g)): g for g in _page(client, inbox_id)["groups"]}
    assert {k: g["match"] for k, g in groups.items()} == {
        ("same again.mp4", "same.mp4"): "exact", ("big.mp4", "small.mp4"): "near", ("long.mp4", "short.mp4"): "longer"}
    for g in groups.values():
        assert all(f["width"] and f["height"] for f in g["files"])  # both sides say their size
    kept = {Path(f["path"]).name for g in groups.values() for f in g["files"] if f["suggested_keep"]}
    assert {"big.mp4", "long.mp4"} <= kept  # the larger picture, and the one that has the rest of the video
    assert _check(client, inbox_id)["elsewhere"] == 0


def test_a_longer_version_is_only_removed_against_a_copy_that_stays(client, tmp_path, bin_):
    inbox, far = tmp_path / "INBOX", tmp_path / "KESTREL"
    inbox_id, far_id = _register(client, inbox), _register(client, far)
    _video(far / "short.mp4", 5)
    _video(inbox / "long.mp4", 5, frames=180, then_seed=7)
    _check(client, far_id), _check(client, inbox_id)
    (group,) = _page(client, inbox_id)["groups"]
    assert _answer(client, inbox_id, group, inbox, {"long.mp4"}) == {"planned": 1, "removed": 1, "skipped": []}
    assert bin_ == [str(far / "short.mp4")]


def test_missing_fingerprints_are_taken_in_the_background(client, tmp_path):
    from mediamind.core.video_copies import Filler
    from mediamind.store import video_prints

    root = tmp_path / "KESTREL"
    _register(client, root)
    _index(root, _video(root / "a.mp4", 1))  # read for its faces only: no fingerprint
    conn = open_library_db(root)
    assert [v[0] for v in video_prints.videos_without(conn)] == ["a.mp4"]
    told = []
    Filler(client.app.state.registry, client.app.state.job_manager, done=lambda: told.append(1)).round()
    assert video_prints.videos_without(conn) == [] and told == [1]
    conn.close()


def test_a_drive_that_stalls_is_left_alone_for_a_while(client, tmp_path, monkeypatch):
    from mediamind.core import video_copies

    for name in ("KESTREL", "WILLOW"):
        _register(client, tmp_path / name)
        _index(tmp_path / name, _video(tmp_path / name / "a.mp4", 1))
    asked = []

    def stalls(root, files, ctx, give_way):
        asked.append(root)
        return {"videos": len(files), "fingerprinted": 0, "slow": len(files)}, []

    monkeypatch.setattr(video_copies, "fingerprint", stalls)
    filler = video_copies.Filler(client.app.state.registry, client.app.state.job_manager)
    assert filler.round() and len(asked) == 1  # both folders are on one drive: the second is not tried


def test_fingerprints_stop_for_another_job_and_go_on_after_it(client, tmp_path):
    from mediamind.core import video_copies

    folder = tmp_path / "KESTREL"
    lib_id = _register(client, folder)
    for n in range(4):
        _index(folder, _video(folder / f"v{n}.mp4", n + 1))
    looks = iter([False, False, True, False, False])  # calm, calm, then another job after the first video
    seen = []

    def busy():
        seen.append(len(client.app.state.job_manager.active_jobs()))
        return next(looks, False)

    filler = video_copies.Filler(client.app.state.registry, client.app.state.job_manager, busy=busy)
    assert filler.round() is False
    assert filler._missing(client.app.state.registry.get(lib_id)) == []
    jobs = [j for j in client.app.state.job_manager._jobs.values() if j.type == "video-fingerprints"]
    assert [j.result["videos"] for j in jobs] == [1, 3]


def test_roots_are_found_from_the_path(tmp_path):
    from mediamind.core.copies import Roots

    outer, inner = str(tmp_path / "A"), str(tmp_path / "A" / "B")
    roots = Roots([outer, inner, str(tmp_path / "AB")])
    assert roots.above(str(tmp_path / "A" / "B" / "c.png")) == [inner, outer]
    assert roots.above(str(tmp_path / "A" / "BC" / "c.png")) == [outer]
    assert roots.above(inner) == [outer] and roots.above(str(tmp_path / "x.png")) == []


# --- every copy in one set -------------------------------------------------------------------

@pytest.fixture
def four(client, tmp_path):
    """One picture twice in INBOX and once in each of KESTREL and WILLOW."""
    inbox, kestrel, willow = tmp_path / "INBOX", tmp_path / "KESTREL", tmp_path / "WILLOW"
    ids = [_register(client, p) for p in (inbox, kestrel, willow)]
    a = _picture(inbox / "a.png", 731)
    for to in (inbox / "b.png", kestrel / "k.png", willow / "w.png"):
        shutil.copy(a, to)
    _index(kestrel, kestrel / "k.png")
    _index(willow, willow / "w.png")
    _check(client, ids[0])
    return inbox, kestrel, willow, ids[0]


def test_every_copy_is_in_one_set(client, four):
    inbox, kestrel, willow, inbox_id = four
    (group,) = _page(client, inbox_id)["groups"]
    assert _names(group) == ["a.png", "b.png", "k.png", "w.png"] and group["match"] == "exact"
    assert group["id"] > 0  # still the folder's own set, so the Studio opens it
    assert len({f["id"] for f in group["files"]}) == 4
    assert sum(f["suggested_keep"] for f in group["files"]) == 1
    (far,) = [f for f in group["files"] if f["path"].endswith("k.png")]
    assert client.get(f"/v1/inbox/copies/{far['pair']}/thumbnail", params={"side": far["side"]}).status_code == 200


def test_keeping_one_removes_the_rest_everywhere(client, four, bin_):
    inbox, kestrel, willow, inbox_id = four
    (group,) = _page(client, inbox_id)["groups"]
    assert _answer(client, inbox_id, group, inbox, {"k.png"})["removed"] == 3
    assert sorted(bin_) == sorted(map(str, (inbox / "a.png", inbox / "b.png", willow / "w.png")))
    assert (kestrel / "k.png").exists() and _page(client, inbox_id)["groups"] == []


def test_keeping_several_leaves_them_alone_for_good(client, four, bin_):
    inbox, kestrel, willow, inbox_id = four
    (group,) = _page(client, inbox_id)["groups"]
    _answer(client, inbox_id, group, inbox, {"a.png", "b.png", "k.png"})
    assert bin_ == [str(willow / "w.png")]
    assert _page(client, inbox_id)["groups"] == []
    _check(client, inbox_id)
    assert _page(client, inbox_id)["groups"] == []


def test_not_duplicates_ends_the_set_and_a_later_copy_is_still_shown(client, four):
    inbox, kestrel, willow, inbox_id = four
    (group,) = _page(client, inbox_id)["groups"]
    paths = [f["path"] if f["folder"] else str(inbox / f["path"]) for f in group["files"]]
    assert client.post(f"/v1/libraries/{inbox_id}/duplicates/sets/keep", json={"paths": paths}).status_code == 200
    assert _page(client, inbox_id)["groups"] == []
    shutil.copy(inbox / "a.png", willow / "later.png")
    _index(willow, willow / "later.png")
    _check(client, inbox_id)
    assert [_names(g) for g in _page(client, inbox_id)["groups"]] == [["a.png", "b.png", "later.png"]]


def test_one_file_that_changed_keeps_the_whole_set(client, four, bin_):
    inbox, kestrel, willow, inbox_id = four
    (group,) = _page(client, inbox_id)["groups"]
    with open(kestrel / "k.png", "ab") as fh:
        fh.write(b"more")
    result = _answer(client, inbox_id, group, inbox, {"k.png"})
    assert result["removed"] == 0 and "changed" in result["skipped"][0]["reason"] and bin_ == []


def test_a_kept_copy_with_other_content_saves_the_rest(client, four, bin_):
    """Same size and date, other bytes: only comparing the files as they are now can tell."""
    inbox, kestrel, willow, inbox_id = four
    (group,) = _page(client, inbox_id)["groups"]
    st = (kestrel / "k.png").stat()
    (kestrel / "k.png").write_bytes(os.urandom(st.st_size))
    os.utime(kestrel / "k.png", (st.st_atime, st.st_mtime))
    result = _answer(client, inbox_id, group, inbox, {"k.png"})
    assert result["removed"] == 0 and len(result["skipped"]) == 1 and bin_ == []


def test_files_outside_the_sets_are_never_removed(client, four, tmp_path, bin_):
    inbox, _, _, inbox_id = four
    other = _picture(tmp_path / "private" / "x.png", 5)
    body = {"sets": [{"id": 1, "keep": [], "remove": [{"path": str(other), "size": other.stat().st_size}]}]}
    job = client.post(f"/v1/libraries/{inbox_id}/duplicates/sets/remove", json=body).json()["job_id"]
    assert len(_wait(client, inbox_id, job)["result"]["skipped"]) == 1
    assert other.exists() and bin_ == []


# --- which copy stays ------------------------------------------------------------------------

def test_the_sorted_copy_stays_unless_the_new_one_is_clearly_better():
    c = keeper.Candidate
    rank = lambda p: 3 if "KESTREL" in p else 0
    home = lambda **k: c("D:/KESTREL/a.mp4", **{"pixels": 854 * 480, "size": 1_000_000, "mtime": 2.0, "duration": 60.0, **k})
    new = lambda **k: c("D:/INBOX/b.mp4", **{"pixels": 854 * 480, "size": 1_000_000, "mtime": 1.0, "duration": 60.0, **k})
    stays = lambda a, b: keeper.choose([a, b], rank) == 0
    assert stays(home(), new())
    assert stays(home(), new(size=1_000_020))  # a few bytes
    assert stays(home(), new(duration=60.2))
    assert not stays(home(duration=30.0), new())  # the new one is twice as long
    assert not stays(home(), new(pixels=1920 * 1080))  # sharper
    assert stays(home(size=790_000), new())  # the same picture in another encoding (2026-12-25)
    assert not stays(new(size=790_000), new())  # in equally settled places the bigger file stays
    assert not stays(home(size=400_000), new())  # much less compressed
    assert stays(home(pixels=0), new())  # a size nobody knows is no reason


def test_the_persons_folder_is_kept_on_the_page(client, tmp_path):
    inbox, kestrel = tmp_path / "INBOX", tmp_path / "KESTREL"
    inbox_id, kestrel_id = _register(client, inbox), _register(client, kestrel)
    _role(client, inbox_id, "inbox"), _role(client, kestrel_id, "people")
    old = _picture(inbox / "new.png", 1)
    os.utime(old, (1, 1))  # older than the sorted one, which used to decide
    shutil.copyfile(old, kestrel / "k.png")
    _index(kestrel, kestrel / "k.png")
    _check(client, inbox_id)
    (group,) = _page(client, inbox_id)["groups"]
    assert [Path(f["path"]).name for f in group["files"] if f["suggested_keep"]] == ["k.png"]


def test_a_picture_indexed_before_sizes_were_kept_says_its_size(client, tmp_path):
    inbox, kestrel = tmp_path / "INBOX", tmp_path / "KESTREL"
    inbox_id, _ = _register(client, inbox), _register(client, kestrel)
    with Image.open(_picture(kestrel / "k.png", 1)) as im:
        im.resize((48, 48)).resize((96, 96)).save(inbox / "look.png")
    _index(kestrel, kestrel / "k.png")
    conn = open_library_db(kestrel)
    conn.execute("UPDATE main.files SET width = NULL, height = NULL")
    conn.commit()
    conn.close()
    _check(client, inbox_id)
    for g in _page(client, inbox_id)["groups"]:
        assert [(f["width"], f["height"]) for f in g["files"]] == [(96, 96), (96, 96)]
