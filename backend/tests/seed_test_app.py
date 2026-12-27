"""Invented people in two nested groups, with group pictures, for checking "MediaMind (test)" by eye.

Run by name (pytest does not collect it): python -m pytest tests/seed_test_app.py
Then scripts/test-app.ps1. Writes only under %USERPROFILE%/MediaMind-Test, or MediaMind-Test<word> with
MEDIAMIND_TEST_NAME=<word> (test-app.ps1 -Name <word>)."""

from __future__ import annotations

import json
import os
from contextlib import closing
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.core import placement
from mediamind.core.faces import teach
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db

from conftest import insert
from test_arrivals import KESTREL, WILLOW, P, _face, _index, _near, _picture, _pm, _register


def test_seed(tmp_path, monkeypatch):
    base = Path.home() / f"MediaMind-Test{os.environ.get('MEDIAMIND_TEST_NAME', '')}"
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(base / "data"))
    monkeypatch.setenv("MEDIAMIND_INDEX", "unified")
    root = base / "groups" / "scene"
    sorrel = np.roll(WILLOW, len(WILLOW) // 3)
    for empty in ("mixed", "band/all"):
        (root / empty).mkdir(parents=True, exist_ok=True)
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        lib_id = _register(client, root)
        with closing(open_library_db(root)) as conn:
            def named(rel, seed, people):
                file_id = _index(conn, root, _picture(root / rel, seed))
                for i, (vector, name) in enumerate(people):
                    teach.add_examples(conn, [_face(conn, file_id, _near(vector), x=i * 120)], name=name)

            named("band/Nettle/a.png", 11, [(KESTREL, "Nettle")])
            named("band/Jasper/b.png", 12, [(WILLOW, "Jasper")])
            named("Sorrel/c.png", 13, [(sorrel, "Sorrel")])
            named("events/pair.png", 14, [(KESTREL, "Nettle"), (WILLOW, "Jasper")])
            named("events/across.png", 15, [(KESTREL, "Nettle"), (sorrel, "Sorrel")])
            # Enough of one pair to move in rounds, in three folders, one of them Jasper's own.
            for i in range(int(os.environ.get("MEDIAMIND_TEST_PAIRS", 60))):
                folder = "band/Jasper" if i % 4 == 0 else "events/trip" if i % 4 == 1 else "events"
                named(f"{folder}/pair{i:02}.png", 100 + i, [(KESTREL, "Nettle"), (WILLOW, "Jasper")])
            # Only Nettle, in Jasper's own folder.
            for i in range(2):
                named(f"band/Jasper/stray{i}.png", 6000 + i, [(KESTREL, "Nettle")])
            # Nettle with a face nobody named, asked about as Sorrel.
            sorrel_id = conn.execute("SELECT id FROM persons WHERE name = 'Sorrel'").fetchone()[0]
            for i in range(4):
                file_id = _index(conn, root, _picture(root / f"events/ask{i}.png", 5000 + i))
                teach.add_examples(conn, [_face(conn, file_id, _near(KESTREL), x=0)], name="Nettle")
                asked = _face(conn, file_id, _near(sorrel), x=120)
                insert(conn, "INSERT INTO pending_matches (face_id, person_id, confidence) VALUES (?, ?, 0.6)", (asked, sorrel_id))
            insert(conn, "INSERT INTO scans (id, type, state, params, started_at, finished_at) "
                         "VALUES ('seed-groups', 'faces', 'succeeded', ?, 0, 1)", (json.dumps({"provider_id": P}),))
            people = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM persons WHERE name IS NOT NULL")}
            conn.commit()
        with closing(gp_store.open_global_db()) as gp:
            for name, folder in (("Nettle", "band/Nettle"), ("Jasper", "band/Jasper"), ("Sorrel", "Sorrel")):
                placement.set_primary_folder(gp, lib_id, people[name], name, P, str(root / folder))
            gp.commit()
