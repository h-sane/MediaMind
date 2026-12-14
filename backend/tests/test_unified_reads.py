"""The same questions asked of the folder indexes and of the app-wide index (MEDIAMIND_INDEX)."""

from __future__ import annotations

import json
import re

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.core.libraries import LibraryRegistry
from mediamind.store import file_lookup, unified_views
from mediamind.store.db import open_library_db
from mediamind.store.migrate_index import migrate

P = "fake"
VECTORS = np.eye(8, dtype=np.float32)


@pytest.fixture(autouse=True)
def _seed_folder_indexes(monkeypatch):
    """These tests fill folder indexes and migrate them, whatever the run's own mode."""
    monkeypatch.delenv("MEDIAMIND_INDEX", raising=False)


def _person(conn, name, vector, home=None, membership=None) -> int:
    return conn.execute(
        "INSERT INTO persons (auto_label, name, provider_id, centroid, primary_folder_path, membership) "
        "VALUES ('P', ?, ?, ?, ?, ?)", (name, P, VECTORS[vector].tobytes(), home, membership)).lastrowid


def _face(conn, rel, person, vector=0) -> tuple[int, int]:
    file_id = conn.execute(
        "INSERT INTO files (path, kind, size, mtime, content_hash, decoded_ok) VALUES (?, 'image', 1, 1, ?, 1)",
        (rel, f"hash of {rel}")).lastrowid
    face_id = conn.execute(
        "INSERT INTO faces (file_id, provider_id, bbox_x1, bbox_y1, bbox_x2, bbox_y2, embedding, person_id) "
        "VALUES (?, ?, 0, 0, 100, 100, ?, ?)", (file_id, P, VECTORS[vector].tobytes(), person)).lastrowid
    if person:
        conn.execute(
            "INSERT INTO face_assignments (content_hash, provider_id, bbox_x1, bbox_y1, bbox_x2, bbox_y2, "
            "person_id, source, created_at) VALUES (?, ?, 0, 0, 100, 100, ?, 'user', 1)",
            (f"hash of {rel}", P, person))
    return file_id, face_id


def _seed(root, tag) -> None:
    """One folder with a little of everything a read touches. `tag` keeps two folders apart."""
    conn = open_library_db(root)
    asha = _person(conn, f"Asha {tag}", 0, home=f"People/Asha {tag}", membership="member")
    bina = _person(conn, f"Bina {tag}", 1, membership="guest")
    _face(conn, f"{tag}/Mix_ed/one.jpg", asha, 0)
    _face(conn, f"{tag}/two.jpg", asha, 0)
    file_id, maybe = _face(conn, f"{tag}/three.jpg", bina, 1)
    _, loose = _face(conn, f"{tag}/four.jpg", None, 2)
    conn.execute("INSERT INTO pending_matches (face_id, person_id, confidence) VALUES (?, ?, 0.4)", (loose, asha))
    conn.execute("INSERT INTO route_choices VALUES (?, ?, 1)", (file_id, bina))
    binding = conn.execute(
        "INSERT INTO folder_bindings (folder_rel, kind, provider_id, accepted_outlier_file_ids, created_at) "
        "VALUES (?, 'person', ?, ?, 1)", (f"People/{tag}", P, json.dumps([file_id]))).lastrowid
    conn.execute("INSERT INTO folder_binding_members (binding_id, person_id) VALUES (?, ?)", (binding, asha))
    conn.execute(
        "INSERT INTO binding_suggestions (folder_rel, kind, provider_id, file_count, coverage, person_ids, "
        "outlier_file_ids, created_at) VALUES (?, 'group', ?, 2, 0.5, ?, ?, 1)",
        (f"G/{tag}", P, json.dumps([bina, asha]), json.dumps([file_id])))
    conn.execute("INSERT INTO manual_tags VALUES (?, ?, 1)", (f"{tag}/five.jpg", bina))
    conn.execute("INSERT INTO unprocessed_files VALUES (?, 'image', 1, 'read_error', 'No.', 1, NULL, 1)",
                 (f"{tag}/six.jpg",))
    conn.execute("INSERT INTO scans (id, type, state, params, started_at, finished_at, summary) "
                 "VALUES (?, 'faces', 'done', ?, 1, 2, '{}')", (f"scan-{tag}", json.dumps({"provider_id": P})))
    conn.execute("INSERT INTO scans (id, type, state, started_at, finished_at, summary) "
                 "VALUES (?, 'dedupe', 'done', 1, 2, '{}')", (f"dupes-{tag}",))
    group = conn.execute("INSERT INTO duplicate_groups (scan_id, match) VALUES (?, 'exact')", (f"dupes-{tag}",)).lastrowid
    for rel, keep in ((f"{tag}/two.jpg", 1), (f"{tag}/three.jpg", 0)):
        conn.execute("INSERT INTO duplicate_members (group_id, path, size, mtime, kind, suggested_keep, content_hash) "
                     "VALUES (?, ?, 1, 1, 'image', ?, 'same')", (group, rel, keep))
    conn.commit()
    conn.close()


def _register(*roots) -> None:
    for root in roots:
        root.mkdir(parents=True, exist_ok=True)
        LibraryRegistry().add(root)


ROUTES = ("persons", "people-tree", "files", "pending", "bindings", "bindings/suggestions", "unprocessed",
          "teach/faces", "teach/people", "teach/stats", "teach/no-faces", "teach/groups", "teach/names",
          "duplicate-flags", "organize/audit",
          "duplicates", "persons/merge-suggestions", "recurring-unnamed")


def _ask(client) -> dict:
    answers = {}
    for library in client.get("/v1/libraries").json():
        for route in ROUTES:
            reply = client.get(f"/v1/libraries/{library['id']}/{route}")
            answers[library["name"], route] = (reply.status_code, reply.json())
        # Person ids are numbered afresh by migration, so a person's page is asked for by name.
        for person in client.get(f"/v1/libraries/{library['id']}/persons").json()["persons"]:
            reply = client.get(f"/v1/libraries/{library['id']}/persons/{person['id']}/media")
            answers[library["name"], "media of", person["name"]] = (reply.status_code, reply.json())
    return answers


def test_one_folder_answers_the_same_from_both(tmp_path, monkeypatch):
    root = tmp_path / "Ra_vi's 100% Pics"  # quote, underscore, percent and capitals reach the SQL
    _register(root)
    _seed(root, "x")
    with TestClient(create_app()) as client:
        before = _ask(client)
        assert [k for k, (code, _) in before.items() if code != 200] == []
        migrate(LibraryRegistry(), apply=True)
        monkeypatch.setenv("MEDIAMIND_INDEX", "unified")
        after = _ask(client)
    # Migration numbers people afresh; nothing else may differ.
    strip = lambda value: json.loads(re.sub(  # new person numbers start at a million
        r"\b10{5}(\d)\b", r"\1", json.dumps(value).replace("Person_001", "P").replace("Person_002", "P")))
    for key in before:
        assert strip(after[key]) == strip(before[key]), key


def test_a_folder_sees_only_its_own_files_and_its_ids_are_translated(tmp_path, monkeypatch):
    outer, inner = tmp_path / "all", tmp_path / "all" / "deep_er"
    beside = tmp_path / "all_but_not"  # shares the text of the outer path, not the folder
    _register(outer, inner, beside)
    _seed(outer, "o")
    _seed(inner, "i")
    _seed(beside, "b")
    migrate(LibraryRegistry(), apply=True)
    monkeypatch.setenv("MEDIAMIND_INDEX", "unified")

    def paths(root) -> list[str]:
        conn = open_library_db(root)
        found = sorted(r["path"] for r in conn.execute("SELECT path FROM files"))
        conn.close()
        return found

    own = lambda tag: [f"{tag}/Mix_ed/one.jpg", f"{tag}/four.jpg", f"{tag}/three.jpg", f"{tag}/two.jpg"]
    assert paths(inner) == sorted(own("i"))
    assert paths(beside) == sorted(own("b"))
    assert paths(outer) == sorted(own("o") + [f"deep_er/{p}" for p in own("i")])

    conn = open_library_db(inner)
    names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM persons")}
    assert sorted(names.values()) == ["Asha i", "Bina i"]
    # Lookups by path ignore capitals and go through the key index.
    file_id = file_lookup.file_id_for(conn, "I/MIX_ED/ONE.JPG")
    assert file_id is not None and file_lookup.newest_face_id_in(conn, "i/Mix_ed/one.jpg") is not None
    pending = conn.execute("SELECT p.person_id, fi.path FROM pending_matches p JOIN faces f ON f.id = p.face_id "
                           "JOIN files fi ON fi.id = f.file_id").fetchall()
    assert [(names[r["person_id"]], r["path"]) for r in pending] == [("Asha i", "i/four.jpg")]
    suggestion = conn.execute("SELECT person_ids FROM binding_suggestions").fetchone()
    assert [names[i] for i in json.loads(suggestion["person_ids"])] == ["Bina i", "Asha i"]
    assert conn.execute("SELECT primary_folder_path FROM persons WHERE name = 'Asha i'").fetchone()[0] == "People/Asha i"

    conn.close()


def test_every_folder_table_has_a_treatment_and_keeps_its_columns(tmp_path, monkeypatch):
    root = tmp_path / "lib"
    _register(root)
    old = open_library_db(root)
    columns = lambda conn, table: [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]
    tables = [r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    expected = {t: columns(old, t) for t in tables}
    old.close()
    assert set(tables) == {*unified_views.NARROWED, *unified_views.OF_A_FOLDER, *unified_views.FROM_TEMPLATE,
                           *unified_views.SHARED}

    migrate(LibraryRegistry(), apply=True)
    monkeypatch.setenv("MEDIAMIND_INDEX", "unified")
    conn = open_library_db(root)
    assert {t: columns(conn, t) for t in tables} == expected
    conn.close()


def test_a_face_lookup_does_not_list_the_folder_first(monkeypatch, tmp_path):
    """Looking up one face's name must cost the same in a folder of ten faces and of ten
    thousand: rebuilding the folder's people for every lookup made a scan take minutes."""
    from mediamind.store.db import open_library_db

    monkeypatch.setenv("MEDIAMIND_INDEX", "unified")
    conn = open_library_db(tmp_path)
    try:
        plan = " | ".join(r[3] for r in conn.execute(
            "EXPLAIN QUERY PLAN SELECT id FROM face_assignments_of_content"
            " WHERE content_hash = ? AND provider_id = ?", ("h", "p")))
        assert "LIST SUBQUERY" not in plan and "idx_face_assignments_key" in plan, plan
    finally:
        conn.close()


def test_named_faces_come_from_the_index_without_the_copy_table(tmp_path, monkeypatch):
    """Other folders' named faces, for matching: the folder indexes copy them into `example_cache`,
    the one index is asked directly. Same answer, the copy never filled."""
    from mediamind.core import example_cache
    from mediamind.store import global_people as gp_store
    from mediamind.store import unified_overview

    one, two = tmp_path / "one", tmp_path / "two"
    other = tmp_path / "other"
    _register(one, two, other)
    for root, tag in ((one, "a"), (two, "b"), (other, "c")):
        _seed(root, tag)
    registry = LibraryRegistry()
    ids = {lib.id for lib in registry.list()}
    here = next(lib.id for lib in registry.list() if lib.root == other)

    def ask():
        gp = gp_store.open_global_db()
        try:
            pool, display = example_cache.foreign_examples(gp, P, here, ids)
            return ({k: sorted(v.tobytes() for v in vs) for k, vs in pool.items()}, display,
                    sorted(example_cache.rows(gp)))
        finally:
            gp.close()

    example_cache.refresh(registry)
    copied = ask()
    migrate(registry, apply=True)
    monkeypatch.setenv("MEDIAMIND_INDEX", "unified")
    gp = gp_store.open_global_db()
    gp.execute("DELETE FROM main.example_cache")
    gp.commit()
    gp.close()
    assert ask() == copied
    assert copied[0]  # something to compare

    assert unified_overview.folders_waiting(0) == set()  # open questions, but nothing newly arrived
    conn = open_library_db(other)
    conn.execute("INSERT INTO main.watch_arrivals (path, arrived_at, folder_id) VALUES ('c/four.jpg', 5, ?)", (here,))
    conn.commit()
    conn.close()
    assert unified_overview.folders_waiting(0) == {here}


def test_suggestions_open_only_the_folders_that_took_something_in(tmp_path, monkeypatch):
    """Recent arrivals are looked for in the folders the index says took a file in lately: one that
    took nothing in has nothing to ask about, so it is not opened (it was, once per read, for every
    watched folder)."""
    import time

    from mediamind.api.routes import inbox
    from mediamind.store import global_people as gp_store

    busy, quiet = tmp_path / "busy", tmp_path / "quiet"
    _register(busy, quiet)
    _seed(busy, "b")
    _seed(quiet, "q")
    registry = LibraryRegistry()
    for lib in registry.list():
        registry.set_watched(lib.id, True)
    migrate(registry, apply=True)
    monkeypatch.setenv("MEDIAMIND_INDEX", "unified")
    watched = LibraryRegistry().list()
    here = next(lib.id for lib in watched if lib.root == busy)
    conn = open_library_db(busy)
    conn.execute("INSERT INTO main.watch_arrivals (path, arrived_at, folder_id) VALUES ('b/two.jpg', ?, ?)",
                 (time.time(), here))
    conn.commit()
    conn.close()

    opened = []
    real = inbox.open_library_db
    monkeypatch.setattr(inbox, "open_library_db", lambda root: opened.append(root) or real(root))
    gp = gp_store.open_global_db()
    try:
        inbox._recent_arrivals(gp, watched)
    finally:
        gp.close()
    assert opened == [busy]


def test_a_name_s_pictures_elsewhere_come_from_one_pass(tmp_path, monkeypatch):
    """"What they look like elsewhere" lists the same faces from the one index as from the folder
    indexes, without opening each folder that holds the name."""
    from mediamind.api.routes import teach as teach_routes
    from mediamind.core import example_cache

    comet, nova, orbit = tmp_path / "comet", tmp_path / "nova", tmp_path / "orbit"
    _register(comet, nova, orbit)
    _seed(comet, "c")
    _seed(nova, "n")
    conn = open_library_db(nova)  # the same name in a second folder
    _face(conn, "n/seven.jpg", _person(conn, "Asha c", 0), 0)
    conn.commit()
    conn.close()
    example_cache.refresh(LibraryRegistry())

    def ask(client) -> list:
        here = next(lib["id"] for lib in client.get("/v1/libraries").json() if lib["name"] == "orbit")
        names = {lib["id"]: lib["name"] for lib in client.get("/v1/libraries").json()}
        got = client.get(f"/v1/libraries/{here}/teach/examples-elsewhere", params={"name": "asha C"}).json()
        return sorted((names[g["library_id"]], g["face"]["path"], g["face"]["width"], g["face"]["person_name"])
                      for g in got)

    with TestClient(create_app()) as client:
        before = ask(client)
        migrate(LibraryRegistry(), apply=True)
        monkeypatch.setenv("MEDIAMIND_INDEX", "unified")
        monkeypatch.setattr(teach_routes, "open_library_db", lambda root: pytest.fail(f"opened {root}"))
        after = ask(client)
    assert after == before
    assert [n for n, *_ in before] == ["comet", "comet", "nova"]


def test_the_sidebar_gets_every_folder_s_people_in_one_request(tmp_path, monkeypatch):
    """/people-trees answers what /people-tree answers for each folder, in one request; with the one
    index from one pass over it. A folder with no face scan is left out."""
    one, two, empty = tmp_path / "one", tmp_path / "two", tmp_path / "empty"
    _register(one, two, empty)
    _seed(one, "a")
    _seed(two, "b")

    def ask(client) -> tuple[dict, dict]:
        each = {}
        for library in client.get("/v1/libraries").json():
            reply = client.get(f"/v1/libraries/{library['id']}/people-tree")
            if reply.status_code == 200:
                each[library["id"]] = reply.json()
        batch = client.get("/v1/people-trees").json()
        return each, {t.pop("library_id"): t for t in batch}

    with TestClient(create_app()) as client:
        each, batch = ask(client)
        assert batch == each and len(batch) == 2
        migrate(LibraryRegistry(), apply=True)
        monkeypatch.setenv("MEDIAMIND_INDEX", "unified")
        each_after, batch_after = ask(client)
    assert batch_after == each_after

    def names(trees) -> dict:  # migration numbers people and faces afresh
        def walk(group):
            return sorted([p["name"] or "" for p in group["persons"]] + [n for g in group["subgroups"] for n in walk(g)])
        return {lib: walk(t["root"]) for lib, t in trees.items()}
    assert names(batch_after) == names(batch)
