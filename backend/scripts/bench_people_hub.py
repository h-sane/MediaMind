"""How fast is the People page on a big collection? (docs/PEOPLE_TAB_V3_DESIGN.md, "Measured")

Builds a made-up one index in a throwaway app-data folder (no real files, no real names: people
are "Person 0001", folders "group_001/member_01") and times every answer the People page asks the
engine for, through the real HTTP routes. Run:

    python backend/scripts/bench_people_hub.py                  # 3,000 people, 200,000 files
    python backend/scripts/bench_people_hub.py --people 500 --files 20000

Each answer is timed several times and the median is printed; the first snapshot (made once, and
again only after the index changes) is timed apart.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import statistics
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

import numpy as np

DIM = 512  # the face model's embedding size: the same-person check multiplies these
PROVIDER = "bench"


def _seed(root: Path, people: int, files: int, seed: int) -> dict:
    from mediamind.core.libraries import LibraryRegistry
    from mediamind.store import global_people as gp_store
    from mediamind.store import unified_overview

    rng = random.Random(seed)
    vectors = np.random.default_rng(seed).normal(size=(people, DIM)).astype(np.float32)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    lib = LibraryRegistry().add(root)
    with closing(gp_store.open_global_db()):
        pass  # the shared people tables
    with closing(unified_overview.app_wide()) as conn:
        vol, base = conn.execute("SELECT volume_id, path FROM folders WHERE id = ?", (lib.id,)).fetchone()
        prefix = f"{base}/" if base else ""
        named = int(people * 0.8)
        groups = max(1, people // 12)
        homes = []
        for p in range(people):
            g = p % groups
            homes.append(f"music/group_{g:03d}/member_{p // groups:02d}" if p < named else None)
        conn.executemany("INSERT INTO persons (id, auto_label, name, provider_id, centroid) VALUES (?, ?, ?, ?, ?)",
                         [(p + 1, f"Person {p + 1}", f"Person {p + 1:04d}" if p < named else None, PROVIDER,
                           vectors[p].tobytes()) for p in range(people)])
        conn.executemany("INSERT INTO person_folders (person_id, folder_id, membership, primary_folder_path) "
                         "VALUES (?, ?, 'member', ?)", [(p + 1, lib.id, homes[p]) for p in range(people)])
        now = time.time()
        for p in range(named):
            gid = conn.execute("INSERT INTO global_persons (name, primary_location, created_at) VALUES (?, ?, ?)",
                               (f"Person {p + 1:04d}", str(Path(root, *homes[p].split("/"))), now)).lastrowid
            conn.execute("INSERT INTO global_person_links VALUES (?, ?, ?, ?)", (gid, lib.id, p + 1, PROVIDER))
        # Files: most in someone's own folder, a share in event folders (group pictures), a few loose.
        events = max(1, files // 400)
        file_rows, face_rows, example_rows = [], [], []
        face_id = 0
        for f in range(files):
            r = rng.random()
            if r < 0.7:
                p = rng.randrange(named)
                rel, who = f"{homes[p]}/IMG_{f:06d}.jpg", [p]
            elif r < 0.95:
                rel = f"events/event_{rng.randrange(events):04d}/IMG_{f:06d}.jpg"
                who = rng.sample(range(people), rng.randint(2, 6))
            else:
                rel, who = f"loose/IMG_{f:06d}.jpg", []
            file_rows.append((f + 1, vol, prefix + rel, (prefix + rel).casefold(), "image", 2_000_000, now - f))
            for p in who:
                face_id += 1
                example = p < named and rng.random() < 0.02
                emb = vectors[p].tobytes() if example else b"\0" * 16
                face_rows.append((face_id, f + 1, PROVIDER, 0, 0, 0, 100, 100, emb, p + 1))
                if example:
                    example_rows.append((f"h{f}", PROVIDER, 0, 0, 100, 100, p + 1, "user", now))
        conn.executemany("INSERT INTO files (id, volume_id, path, path_key, kind, size, mtime) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?)", file_rows)
        conn.execute("UPDATE files SET content_hash = 'h' || (id - 1)")
        conn.executemany("INSERT INTO faces (id, file_id, provider_id, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2, "
                         "embedding, person_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", face_rows)
        conn.executemany("INSERT INTO face_assignments (content_hash, provider_id, bbox_x1, bbox_y1, bbox_x2, "
                         "bbox_y2, person_id, source, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", example_rows)
        conn.execute("INSERT INTO scans (id, type, state, params, started_at, finished_at, folder_id) "
                     "VALUES ('s', 'faces', 'succeeded', ?, 0, 1, ?)", (json.dumps({"provider_id": PROVIDER}), lib.id))
        conn.commit()
        return {"people": people, "named": named, "files": files, "faces": face_id, "groups": groups,
                "events": events, "folders": conn.execute("SELECT count(DISTINCT substr(path, 1, "
                                                          "length(path) - 15)) FROM files").fetchone()[0]}


def _time(fn, repeat: int) -> tuple[float, object]:
    times, out = [], None
    for _ in range(repeat):
        t = time.perf_counter()
        out = fn()
        times.append(time.perf_counter() - t)
    return statistics.median(times) * 1000, out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--people", type=int, default=3000)
    ap.add_argument("--files", type=int, default=200_000)
    ap.add_argument("--repeat", type=int, default=7)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    work = Path(tempfile.mkdtemp(prefix="mm-bench-"))
    os.environ["MEDIAMIND_DATA_DIR"] = str(work / "appdata")
    os.environ["MEDIAMIND_INDEX"] = "unified"
    root = work / "collection"
    root.mkdir()

    from fastapi.testclient import TestClient

    from mediamind.api.app import create_app
    from mediamind.core import people_hub

    t = time.perf_counter()
    made = _seed(root, args.people, args.files, args.seed)
    print(f"made {made} in {time.perf_counter() - t:.1f}s")
    print(f"index on disk: {(work / 'appdata' / 'index.sqlite3').stat().st_size / 1e6:.0f} MB")

    results: list[tuple[str, float, str]] = []
    with TestClient(create_app()) as client:
        t = time.perf_counter()
        hub = client.get("/v1/people-view/hub").json()
        cold = (time.perf_counter() - t) * 1000
        snap = people_hub._snapshot
        results.append(("first read after a change (snapshot made)", cold, f"inside: {snap.timings}"))
        people = hub["people"]
        by_files = sorted(people, key=lambda p: -p["files"])
        biggest, middle = by_files[0], by_files[len(by_files) // 2]
        five = [p["id"] for p in by_files[:: max(1, len(by_files) // 5)][:5]]
        with closing(__import__("sqlite3").connect(work / "appdata" / "index.sqlite3")) as conn:
            shared = [r[0] for r in conn.execute(
                "SELECT person_id FROM faces WHERE file_id = (SELECT file_id FROM faces GROUP BY file_id "
                "HAVING count(*) >= 2 AND max(person_id) <= ? LIMIT 1)", (made["named"],))]
        by_pid = {int(p["thumb"].split("/")[1]): p["id"] for p in people}
        pair = [by_pid[pid] for pid in shared[:2]]

        def post(body):
            return lambda: client.post("/v1/people-view/files", json=body).json()

        def get(url, **params):
            return lambda: client.get(url, params=params).json()

        group = str(root / "music" / "group_000")
        checks = [
            ("everyone (the page opens)", get("/v1/people-view/hub"), lambda r: f"{len(r['people'])} people"),
            ("one person, all files (most files)", post({"people": [biggest["id"]]}), None),
            ("one person, all files (middle)", post({"people": [middle["id"]]}), None),
            ("one person, their own folder", post({"people": [biggest["id"]], "part": "home"}), None),
            ("one person, elsewhere", post({"people": [biggest["id"]], "part": "elsewhere"}), None),
            ("5 people, any of them", post({"people": five}), None),
            ("5 people, together", post({"people": five, "together": True}), None),
            ("2 people, together (seen in a picture together)", post({"people": pair, "together": True}), None),
            ("Folders: top", get("/v1/people-view/folders"), lambda r: f"{len(r['folders'])} tiles"),
            ("Folders: all groups", get("/v1/people-view/folders", path=str(root / "music")),
             lambda r: f"{len(r['folders'])} tiles"),
            ("Folders: one group", get("/v1/people-view/folders", path=group), lambda r: f"{len(r['folders'])} tiles"),
            ("Folders: everyone's files in a group", get("/v1/people-view/folder-files", path=group), None),
        ]
        for label, fn, note in checks:
            ms, out = _time(fn, args.repeat)
            results.append((label, ms, note(out) if note else f"{len(out.get('files', []))} files"))

        names = [((p["name"] or p["auto_label"]) + " " + " ".join(p["tags"] + p["folder_tags"])).casefold()
                 for p in people]
        ms, hits = _time(lambda: [i for i, n in enumerate(names) if "group_00" in n], args.repeat)
        results.append(("search typed (on the page, in memory)", ms, f"{len(hits)} people match"))
        ms, _ = _time(people_hub._stamp, args.repeat)
        results.append(("is anything new? (every read)", ms, ""))

        people_hub.REBUILD_AFTER_S = 0.0  # while a scan writes, the app waits a few seconds between rebuilds
        with closing(__import__("sqlite3").connect(work / "appdata" / "index.sqlite3")) as conn:
            conn.execute("UPDATE persons SET auto_label = auto_label || ' ' WHERE id = 1")
            conn.commit()
        t = time.perf_counter()
        client.get("/v1/people-view/hub")
        results.append(("read right after a scan changed the index", (time.perf_counter() - t) * 1000,
                        "answered from the snapshot it has; a new one is made aside"))
        t = time.perf_counter()
        people_hub.settle()
        results.append(("  the new snapshot, made in the background", (time.perf_counter() - t) * 1000,
                        f"inside: {people_hub._snapshot.timings}"))
        ms, _ = _time(lambda: client.get("/v1/people-view/hub").json(), args.repeat)
        results.append(("  the next read", ms, ""))

    print(f"\n{'answer':48} {'ms':>9}  notes")
    for label, ms, note in results:
        print(f"{label:48} {ms:9.1f}  {note}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
