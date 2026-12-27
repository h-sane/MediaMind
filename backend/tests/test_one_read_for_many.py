"""Lists of many files, faces or people are read at once, never one question per item: twice as many
of them must not mean more questions to the index."""

from __future__ import annotations

import random
from pathlib import Path

import numpy as np
import pytest

from conftest import insert
from mediamind.core import placement, reindex
from mediamind.store import duplicates, face_assignments, face_writes, persons, unprocessed
from mediamind.store.db import open_library_db

P = "fake"


class _Questions:
    """The statements a connection runs while the block does."""

    def __init__(self, conn):
        self.conn, self.asked = conn, []

    def __enter__(self):
        self.conn.set_trace_callback(self.asked.append)
        return self

    def __exit__(self, *_):
        self.conn.set_trace_callback(None)

    def __len__(self):
        return len(self.asked)


def _person(conn, label: str) -> int:
    return insert(conn, "INSERT INTO persons (auto_label, provider_id) VALUES (?, ?)", (label, P)).lastrowid


def _file(conn, name: str, content_hash: str | None) -> int:
    return insert(conn, "INSERT INTO files (path, kind, size, mtime, content_hash, decoded_ok)"
                        " VALUES (?, 'image', 1, 0, ?, 1)", (name, content_hash)).lastrowid


def _face(conn, file_id: int, person_id: int | None, side: float = 50.0) -> int:
    return insert(conn, "INSERT INTO faces (file_id, provider_id, bbox_x1, bbox_y1, bbox_x2, bbox_y2, embedding, person_id)"
                        " VALUES (?, ?, 0, 0, ?, ?, ?, ?)",
                  (file_id, P, side, side, np.ones(4, dtype=np.float32).tobytes(), person_id)).lastrowid


def _open(tmp_path: Path, name: str):
    (tmp_path / name).mkdir()
    return open_library_db(tmp_path / name)


def test_a_persons_files_are_one_read_however_many_there_are(tmp_path):
    asked = {}
    for n in (5, 40):
        conn = _open(tmp_path, f"folder{n}")
        who = _person(conn, "Person_001")
        for i in range(n):
            _face(conn, _file(conn, f"{i:03}.jpg", f"h{i}"), who)
        copy = _file(conn, "zz_copy.jpg", "h0")       # the same picture again: shown once
        _face(conn, copy, who)
        unread = [_file(conn, f"no_hash_{i}.jpg", None) for i in range(2)]  # never folded together
        for f in unread:
            _face(conn, f, who, side=10)
            _face(conn, f, who, side=80)
        conn.commit()
        with _Questions(conn) as questions:
            media = persons.person_media(conn, who)
        asked[n] = len(questions)
        assert [m.path for m in media] == [f"{i:03}.jpg" for i in range(n)] + ["no_hash_0.jpg", "no_hash_1.jpg"]
        assert {m.bbox[2] for m in media if m.path.startswith("no_hash")} == {80.0}  # the largest face
        conn.close()
    assert asked[5] == asked[40]


def test_every_set_of_copies_is_one_read(tmp_path):
    asked = {}
    for n in (3, 30):
        conn = _open(tmp_path, f"folder{n}")
        scan = f"scan-{n}"
        insert(conn, "INSERT INTO scans (id, type, state, started_at, params, summary) VALUES (?, 'dedupe', 'done', 1, '{}', '{}')", (scan,))
        for g in range(n):
            group = insert(conn, "INSERT INTO duplicate_groups (scan_id, match) VALUES (?, 'exact')", (scan,)).lastrowid
            for m in range(3):
                insert(conn, "INSERT INTO duplicate_members (group_id, path, size, mtime, kind, suggested_keep, content_hash)"
                             " VALUES (?, ?, 1, 0, 'image', ?, ?)", (group, f"{g}_{m}.jpg", int(m == 1), f"h{g}"))
        conn.commit()
        with _Questions(conn) as questions:
            found = duplicates.load_scan(conn)
        asked[n] = len(questions)
        assert [[m.path for m in g.files] for g in found.groups] == [
            [f"{g}_1.jpg", f"{g}_0.jpg", f"{g}_2.jpg"] for g in range(n)]  # the one to keep first
        conn.close()
    assert asked[3] == asked[30]


@pytest.mark.parametrize("seed", range(6))
def test_answers_recorded_from_one_read_are_the_same_as_one_read_per_face(tmp_path, seed):
    """`Recorded` against `record_assignment`, over the same random run of a sort's writes."""
    rng = random.Random(seed)
    boxes = [(0.0, 0.0, 50.0, 50.0), (2.0, 0.0, 52.0, 50.0), (200.0, 0.0, 250.0, 50.0)]  # the first two are one face
    start = [(f"h{rng.randrange(4)}", rng.choice(boxes), rng.randrange(3), rng.choice(["user", "cluster"]),
              rng.choice([None, 0, 1])) for _ in range(6)]
    run = [(rng.choice(["record", "record", "drop"]), f"h{rng.randrange(5)}", rng.choice(boxes), rng.randrange(4),
            rng.choice([None, 0, 1])) for _ in range(60)]

    kept = {}
    for way in ("one read", "a read each"):
        conn = _open(tmp_path, way)
        own = {f"h{i}": f"{way} h{i}" for i in range(5)}  # in the one index both folders share its tables
        people = [_person(conn, f"Person_{i:03}") for i in range(4)]
        for i in range(5):  # everyone is in this folder, everyone's file too
            for who in people:
                _face(conn, _file(conn, f"{i}_{who}.jpg", own[f"h{i}"]), who)
        for h, box, who, source, frame in start:
            face_assignments.record_assignment(conn, own[h], P, box, people[who], source, frame_no=frame)
        recorded = face_assignments.Recorded(conn, P, own.values())
        for what, h, box, who, frame in run:
            if what == "drop":
                face_writes.drop_cluster_assignments(conn, own[h], P, people[who], frame)
                recorded.dropped(own[h], people[who], frame)
            elif way == "one read":
                recorded.record(own[h], box, people[who], "cluster", frame)
            else:
                face_assignments.record_assignment(conn, own[h], P, box, people[who], "cluster", frame_no=frame)
        conn.commit()
        kept[way] = [(r["content_hash"][-2:], r["bbox_x1"], people.index(r["person_id"]), r["source"], r["frame_no"], r["learn"])
                     for r in conn.execute("SELECT * FROM main.face_assignments WHERE content_hash LIKE ? ORDER BY id", (f"{way} %",))]
        conn.close()
    assert kept["one read"] == kept["a read each"]
    assert kept["one read"]


def test_files_are_counted_once_and_only_in_this_folder(tmp_path):
    here, there = _open(tmp_path, "here"), _open(tmp_path, "there")
    who, other = _person(here, "Person_001"), _person(here, "Person_002")
    for i in range(3):
        file_id = _file(here, f"{i}.jpg", f"h{i}")
        _face(here, file_id, who)
        _face(here, file_id, who)  # twice in one picture is one picture
    here.commit()
    away = _person(there, "Person_001")
    _face(there, _file(there, "far.jpg", "h9"), away)
    there.commit()
    assert persons.files_per_person(here, [who, other]) == {who: 3}
    if away != who:  # one index: numbers are shared, files are not
        assert persons.files_per_person(here, [who, away]) == {who: 3}
    here.close()
    there.close()


def _steps(conn, act) -> int:
    """How much work SQLite did for `act`, in hundreds of its steps."""
    steps = [0]

    def step():
        steps[0] += 1
        return 0

    conn.set_progress_handler(step, 100)
    act()
    conn.set_progress_handler(None, 0)
    return steps[0]


ONE_FACE = "SELECT f.id, fi.path FROM faces f JOIN files fi ON fi.id = f.file_id WHERE f.id = ?"
OF_ONE_FILE = {
    "a face": lambda conn, face: conn.execute(ONE_FACE, (face,)).fetchall(),
    "a rename": lambda conn, _: face_writes.move_file_path(conn, "7.jpg", "People/seven.jpg"),
    "a file that is gone": lambda conn, _: face_writes.forget_file(conn, "7.jpg"),
}


@pytest.mark.parametrize("what", OF_ONE_FILE)
def test_one_file_is_found_without_reading_the_folder(tmp_path, what):
    """Naming 200 faces asks about one face 600 times, and organizing renames thousands of files:
    the size of the folder must not matter."""
    work = {}
    for n in (20, 3000):
        conn = _open(tmp_path, f"folder{n}")
        face = [_face(conn, _file(conn, f"{i}.jpg", f"{n}-{i}"), None) for i in range(n)][7]
        conn.commit()
        work[n] = _steps(conn, lambda: OF_ONE_FILE[what](conn, face))
        conn.commit()
        conn.close()
    assert work[3000] <= work[20] + 2


def test_a_renamed_file_replaces_only_the_record_at_its_new_place(tmp_path):
    here, there = _open(tmp_path, "here"), _open(tmp_path, "there")
    for conn in (here, there):
        for name in ("a.jpg", "b.jpg", "c.jpg"):
            _file(conn, name, name)
        conn.commit()
    assert face_writes.move_file_path(here, "a.jpg", "b.jpg") == 1  # over a record of a file no longer there
    assert face_writes.move_file_path(here, "c.jpg", "C.jpg") == 1  # only its capitals change
    assert face_writes.move_file_path(here, "none.jpg", "d.jpg") == 0
    here.commit()
    assert {(r["path"], r["content_hash"]) for r in here.execute("SELECT * FROM files")} == {("b.jpg", "a.jpg"), ("C.jpg", "c.jpg")}
    assert face_writes.forget_file(here, "b.jpg") == 1
    here.commit()
    assert [r["path"] for r in there.execute("SELECT path FROM files ORDER BY path")] == ["a.jpg", "b.jpg", "c.jpg"]
    here.close()
    there.close()


@pytest.mark.parametrize("what", ["tag", "keep", "mark"])
def test_an_answer_about_many_files_is_saved_once(tmp_path, what):
    conn = _open(tmp_path, "folder")
    who = _person(conn, "Person_001")
    paths = [f"{i}.jpg" for i in range(30)]
    insert(conn, "INSERT INTO scans (id, type, state, started_at, params, summary) VALUES ('s', 'dedupe', 'done', 1, '{}', '{}')", ())
    group = insert(conn, "INSERT INTO duplicate_groups (scan_id, match) VALUES ('s', 'exact')", ()).lastrowid
    members = [insert(conn, "INSERT INTO duplicate_members (group_id, path, size, mtime, kind, suggested_keep, content_hash)"
                            " VALUES (?, ?, 1, 0, 'image', 0, 'h')", (group, p)).lastrowid for p in paths]
    conn.commit()
    with _Questions(conn) as questions:
        if what == "tag":
            assert unprocessed.tag_files(conn, paths, who)
        elif what == "keep":
            placement.keep_no_face(conn, paths)
        else:
            assert duplicates.upsert_resolutions(conn, [(m, "trash") for m in members] + [(10**9, "trash")]) == 30
    assert questions.asked.count("COMMIT") == 1
    assert sum("persons" in q and q.lstrip().startswith("SELECT") for q in questions.asked) <= 1
    table = {"tag": "manual_tags", "keep": "no_face_kept", "mark": "duplicate_members WHERE resolution = 'trash'"}[what]
    assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 30
    conn.close()


def test_nobody_is_tagged_when_the_person_is_gone(tmp_path):
    conn = _open(tmp_path, "folder")
    assert not unprocessed.tag_files(conn, ["a.jpg", "b.jpg"], 12345)
    assert conn.execute("SELECT COUNT(*) FROM manual_tags").fetchone()[0] == 0
    conn.close()


def test_index_changes_are_saved_before_another_folder_writes(tmp_path, monkeypatch):
    """In the one index every folder's connection waits for the same lock: two of them with unsaved
    changes would wait for each other for ever."""
    a, b = _open(tmp_path, "a"), _open(tmp_path, "b")
    writes = reindex._Writes()

    def write(conn, path):
        placement.face_writes.keep_no_face(writes.by(conn), path, 1.0)

    write(a, "1.jpg")
    write(a, "2.jpg")
    assert a.in_transaction  # saved together
    write(b, "3.jpg")
    assert not a.in_transaction and b.in_transaction
    monkeypatch.setattr(writes, "EVERY_S", -1.0)  # held long enough: saved before the next change (Windows' clock moves in steps of 16 ms)
    with _Questions(b) as questions:
        write(b, "4.jpg")
    assert questions.asked.count("COMMIT") == 1
    writes.save()
    assert not b.in_transaction
    assert (a.execute("SELECT COUNT(*) FROM no_face_kept").fetchone()[0],
            b.execute("SELECT COUNT(*) FROM no_face_kept").fetchone()[0]) == (2, 2)
    a.close()
    b.close()


def test_a_selection_of_faces_is_ignored_at_once(tmp_path):
    from mediamind.store.rejected_faces import regions_for, reject_faces

    conn = _open(tmp_path, "folder")
    faces = [_face(conn, _file(conn, f"{i}.jpg", f"h{i}"), None) for i in range(12)]
    kept = _face(conn, _file(conn, "kept.jpg", "kept"), None)
    conn.commit()
    with _Questions(conn) as questions:
        gone = reject_faces(conn, [*faces, faces[0], 10**9])  # one twice, one that is gone already
    assert gone == faces
    assert questions.asked.count("COMMIT") == 1
    assert [r["id"] for r in conn.execute("SELECT id FROM faces")] == [kept]
    assert all(regions_for(conn, f"h{i}", P) for i in range(12)) and not regions_for(conn, "kept", P)
    conn.close()
