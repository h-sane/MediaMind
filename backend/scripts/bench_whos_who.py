"""How fast is Who's who on a big folder? (docs/WHOS_WHO_SPEED.md)

Builds a made-up one index in a throwaway app-data folder and times every answer Who's who asks
the engine for when it opens, through the real HTTP routes, plus "Sort people now" (the
apply-job route, run to the end). No real files and no real names: people are "Person 0001",
folders "group_001/member_01". Run:

    python backend/scripts/bench_whos_who.py                     # 2,000 files, ~5,800 faces
    python backend/scripts/bench_whos_who.py --files 20000       # a big folder
    python backend/scripts/bench_whos_who.py --profile teach/faces   # cProfile one answer

The folder under test is shaped like a band collection: groups, a folder per member, member
pictures waiting loose in their group's folder, group pictures, guests from another group,
pictures with nobody in them, a few videos, copies. A second registered folder holds some of the
same people (examples named elsewhere). Faces have made-up 512-number embeddings, spread around
each person's centre so that a sort files most of them and asks about some.
"""

from __future__ import annotations

import argparse
import cProfile
import json
import os
import pstats
import random
import statistics
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

import numpy as np

DIM = 512
PROVIDER = "bench:faces"


def _unit(x):
    return x / np.linalg.norm(x, axis=-1, keepdims=True)


def _seed(root: Path, files: int, seed: int) -> dict:
    from mediamind.core.libraries import LibraryRegistry
    from mediamind.store import global_people as gp_store
    from mediamind.store import unified_overview

    rng = random.Random(seed)
    nrng = np.random.default_rng(seed)
    bands = root / "bands"
    phone = root / "phone"
    for p in (bands, phone):
        p.mkdir(parents=True)
    reg = LibraryRegistry()
    lib = reg.add(bands)
    other = reg.add(phone)
    with closing(gp_store.open_global_db()):
        pass

    # People: groups of 4-9 members (each with a folder), plus strangers who are never named.
    groups = max(2, files // 250)
    members: list[list[int]] = []
    pid = 0
    for g in range(groups):
        n = rng.randint(4, 9)
        members.append(list(range(pid, pid + n)))
        pid += n
    named = pid
    strangers = max(20, files // 20)
    people = named + strangers
    centres = _unit(nrng.normal(size=(people, DIM)).astype(np.float32))
    group_of = {p: g for g, ms in enumerate(members) for p in ms}

    def emb(p):
        # cos to the centre ~0.45-0.85: most file themselves, some are asked about.
        s = rng.uniform(0.6, 1.9)
        v = centres[p] + s * _unit(nrng.normal(size=DIM).astype(np.float32)) / np.sqrt(1.0)
        return _unit(v).astype(np.float32)

    with closing(unified_overview.app_wide()) as conn:
        def base(lib_id):
            vol, b = conn.execute("SELECT volume_id, path FROM folders WHERE id = ?", (lib_id,)).fetchone()
            return vol, (f"{b}/" if b else "")
        vol, prefix = base(lib.id)
        _, oprefix = base(other.id)
        now = time.time()
        conn.executemany("INSERT INTO persons (id, auto_label, name, provider_id, centroid) VALUES (?, ?, ?, ?, ?)",
                         [(p + 1, f"Person {p + 1}", f"Person {p + 1:04d}" if p < named else None, PROVIDER, None)
                          for p in range(people)])
        homes = {p: f"group_{group_of[p]:03d}/member_{members[group_of[p]].index(p):02d}" for p in range(named)}
        conn.executemany("INSERT INTO person_folders (person_id, folder_id, membership, primary_folder_path) "
                         "VALUES (?, ?, NULL, ?)", [(p + 1, lib.id, homes.get(p)) for p in range(people)])
        for p in range(named):
            gid = conn.execute("INSERT INTO global_persons (name, primary_location, created_at) VALUES (?, ?, ?)",
                               (f"Person {p + 1:04d}", str(Path(bands, *homes[p].split("/"))), now)).lastrowid
            conn.execute("INSERT INTO global_person_links VALUES (?, ?, ?, ?)", (gid, lib.id, p + 1, PROVIDER))

        file_rows, face_rows, examples = [], [], []
        fid = face_id = 0
        kinds = {"solo_home": 0, "solo_loose": 0, "group": 0, "guest": 0, "nobody": 0, "video": 0, "stranger": 0}

        def add_file(rel, who, kind="image", frames=1, at=prefix, example_rate=0.25):
            nonlocal fid, face_id
            fid += 1
            ext = ".mp4" if kind == "video" else ".jpg"
            path = at + rel + f"/IMG_{fid:06d}{ext}"
            file_rows.append((fid, vol, path, path.casefold(), kind, 2_000_000, now - fid, f"h{fid:07d}"))
            for frame in range(frames):
                frame_no = frame * 30 if kind == "video" else 0
                for i, p in enumerate(who):
                    face_id += 1
                    w = rng.uniform(180, 420) if i == 0 else rng.uniform(60, 320)
                    x = 50 + i * 450
                    e = emb(p)
                    # An example: a face the user named (a Yes, a name typed).
                    is_ex = p < named and rng.random() < example_rate
                    face_rows.append((face_id, fid, PROVIDER, frame_no, x, 100, x + w, 100 + w * 1.2,
                                      e.tobytes(), p + 1 if is_ex else None))
                    if is_ex:
                        examples.append((f"h{fid:07d}", PROVIDER, x, 100, x + w, 100 + w * 1.2, frame_no, p + 1,
                                         "user", now))
                # A small face in the back of some pictures.
                for _ in range(1 if who and rng.random() < 0.55 else 0):
                    face_id += 1
                    s = named + rng.randrange(strangers)
                    face_rows.append((face_id, fid, PROVIDER, frame_no, 1500, 50, 1530, 86,
                                      emb(s).tobytes(), None))

        for _ in range(files):
            g = rng.randrange(groups)
            ms = members[g]
            r = rng.random()
            if r < 0.30:
                p = rng.choice(ms)
                add_file(homes[p], [p]); kinds["solo_home"] += 1
            elif r < 0.50:
                p = rng.choice(ms)
                add_file(f"group_{g:03d}", [p]); kinds["solo_loose"] += 1
            elif r < 0.80:
                add_file(f"group_{g:03d}", rng.sample(ms, min(len(ms), rng.randint(2, 9)))); kinds["group"] += 1
            elif r < 0.87:
                og = rng.randrange(groups)
                add_file(f"group_{g:03d}", [rng.choice(ms), rng.choice(members[og])]); kinds["guest"] += 1
            elif r < 0.92:
                add_file(f"group_{g:03d}", []); kinds["nobody"] += 1
            elif r < 0.95:
                add_file(f"group_{g:03d}", [rng.choice(ms)], kind="video", frames=rng.randint(3, 8)); kinds["video"] += 1
            else:
                add_file(f"group_{g:03d}/fans", [named + rng.randrange(strangers)]); kinds["stranger"] += 1
        # The other folder: some of the same people, named there too.
        for _ in range(max(50, files // 10)):
            p = rng.randrange(named)
            add_file("camera", [p], at=oprefix, example_rate=0.5)

        # Copies: 3% of the folder's pictures have a byte-identical twin.
        twins = rng.sample(range(len(file_rows)), max(2, len(file_rows) * 3 // 100))
        dup_rows = []
        for i in twins:
            f = file_rows[i]
            if not f[2].startswith(prefix):
                continue
            fid += 1
            path = f[2].rsplit("/", 1)[0] + f"/copy_{fid:06d}.jpg"
            file_rows.append((fid, vol, path, path.casefold(), f[4], f[5], f[6], f[7]))
            dup_rows.append((f[2][len(prefix):], path[len(prefix):], f[7]))

        # Real (empty) files: "forget missing" looks at the disk.
        vol_root = Path(conn.execute("SELECT root FROM volumes WHERE id = ?", (vol,)).fetchone()[0])
        for f in file_rows:
            p = vol_root / f[2]
            p.parent.mkdir(parents=True, exist_ok=True)
            p.touch()
        conn.executemany("INSERT INTO files (id, volume_id, path, path_key, kind, size, mtime, content_hash) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", file_rows)
        conn.executemany("INSERT INTO faces (id, file_id, provider_id, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2, "
                         "embedding, person_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", face_rows)
        conn.executemany("INSERT INTO face_assignments (content_hash, provider_id, bbox_x1, bbox_y1, bbox_x2, "
                         "bbox_y2, frame_no, person_id, source, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         examples)
        for l in (lib, other):
            conn.execute("INSERT INTO scans (id, type, state, params, started_at, finished_at, folder_id) "
                         "VALUES (?, 'faces', 'succeeded', ?, 0, 1, ?)",
                         (f"faces-{l.id}", json.dumps({"provider_id": PROVIDER}), l.id))
        conn.execute("INSERT INTO scans (id, type, state, params, started_at, finished_at, folder_id, summary) "
                     "VALUES ('dupes', 'dedupe', 'succeeded', '{}', 0, 2, ?, '{}')", (lib.id,))
        for a, b, h in dup_rows:
            gid = conn.execute("INSERT INTO duplicate_groups (scan_id, match, folder_id) VALUES ('dupes', 'exact', ?)",
                               (lib.id,)).lastrowid
            for i, pth in enumerate((a, b)):
                conn.execute("INSERT INTO duplicate_members (group_id, path, size, mtime, kind, suggested_keep, "
                             "content_hash, folder_id) VALUES (?, ?, 2000000, 0, 'image', ?, ?, ?)",
                             (gid, pth, int(i == 0), h, lib.id))
        conn.commit()
        n_files = conn.execute("SELECT count(*) FROM files WHERE path LIKE ?", (prefix + "%",)).fetchone()[0]
        n_faces = conn.execute("SELECT count(*) FROM faces f JOIN files fi ON fi.id = f.file_id WHERE fi.path LIKE ?",
                               (prefix + "%",)).fetchone()[0]
    return {"library": lib.id, "root": str(bands), "files": n_files, "faces": n_faces, "people": people,
            "named": named, "groups": groups, "examples": len(examples), "copies": len(dup_rows), "shapes": kinds}


def _time(fn, repeat: int):
    times, out = [], None
    for _ in range(repeat):
        t = time.perf_counter()
        out = fn()
        times.append(time.perf_counter() - t)
    return statistics.median(times) * 1000, min(times) * 1000, out


def _sort(client, lib_id):
    """Sort people now: start the job and wait for it to finish, as the app does."""
    job = client.post(f"/v1/libraries/{lib_id}/teach/apply-job").json()
    while True:
        j = client.get(f"/v1/jobs/{job['id']}").json()
        if j["state"] not in ("queued", "running"):
            if j["state"] != "succeeded":
                raise RuntimeError(j)
            return j
        time.sleep(0.005)


def page_calls(lib_id: str) -> list[tuple[str, str, str, dict]]:
    """What Who's who asks for when it opens (TeachPageViewModel.LoadAsync), in its own words."""
    L = f"/v1/libraries/{lib_id}"
    return [
        ("folders list", "GET", "/v1/libraries", {}),
        ("faces (loader: faces)", "GET", f"{L}/teach/faces",
         {"limit": 20000, "unnamed": "false", "include_background": "true"}),
        ("people (loader: people)", "GET", f"{L}/teach/people", {}),
        ("review (loader: review)", "GET", f"{L}/pending", {}),
        ("copies (loader: copies)", "GET", f"{L}/duplicates", {}),
        ("names (It's someone else)", "GET", f"{L}/teach/names", {}),
        ("no faces (loader: no faces)", "GET", f"{L}/teach/no-faces", {}),
        ("no-face folders", "GET", f"{L}/teach/no-faces/folders", {}),
        ("group pictures (loader: groups)", "GET", f"{L}/teach/groups", {}),
        ("folder role", "GET", f"{L}/role", {}),
        ("ready to move", "GET", f"{L}/inbox/ready", {}),
        ("move by itself", "GET", f"{L}/auto-file", {}),
        ("counts line", "GET", f"{L}/teach/stats", {}),
        ("forget missing (after open)", "POST", f"{L}/files/forget-missing", {}),
    ]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--files", type=int, default=2000)
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--profile", default=None, help="a part of a route to cProfile (e.g. teach/faces, sort)")
    ap.add_argument("--json", default=None, help="write the numbers here")
    ap.add_argument("--keep", default=None, help="build the index here (or reuse it if it is there)")
    ap.add_argument("--only", default="calls,open,sort",
                    help="which timings to run, comma separated: calls, open, sort")
    args = ap.parse_args()

    work = Path(args.keep) if args.keep else Path(tempfile.mkdtemp(prefix="mm-whoswho-"))
    reuse = args.keep and (work / "made.json").exists()
    os.environ["MEDIAMIND_DATA_DIR"] = str(work / "appdata")
    os.environ["MEDIAMIND_INDEX"] = "unified"
    root = work / "collection"

    from fastapi.testclient import TestClient

    from mediamind.api.app import create_app

    if reuse:
        made = json.loads((work / "made.json").read_text())
    else:
        root.mkdir(parents=True)
        t = time.perf_counter()
        made = _seed(root, args.files, args.seed)
        print(f"made in {time.perf_counter() - t:.1f}s")
    print(json.dumps(made))
    lib_id = made["library"]

    results = []
    with TestClient(create_app()) as client:
        if not reuse:
            # First sort: what a folder looks like after a scan and some naming.
            t = time.perf_counter()
            _sort(client, lib_id)
            print(f"first sort (sets the folder up): {time.perf_counter() - t:.1f}s")
            if args.keep:
                (work / "made.json").write_text(json.dumps(made))
        calls = page_calls(lib_id)

        def call(method, url, params):
            r = client.request(method, url, params=params)
            if r.status_code >= 400:
                raise RuntimeError(f"{url}: {r.status_code} {r.text[:300]}")
            return r

        if args.profile:
            target = [c for c in calls if args.profile in c[2]]
            prof = cProfile.Profile()
            if args.profile == "sort":
                prof.enable(); _sort(client, lib_id); prof.disable()
            else:
                _, m, u, p = target[0]
                prof.enable(); call(m, u, p); prof.disable()
            pstats.Stats(prof).sort_stats("tottime").print_stats(25)
            return 0

        only = set(args.only.split(","))
        total_serial = 0.0
        for label, method, url, params in calls if "calls" in only else []:
            med, best, r = _time(lambda: call(method, url, params), args.repeat)
            total_serial += med
            results.append((label, med, best, len(r.content)))
        # The page asks for them all at once; the slowest decides when it opens (the engine
        # answers them on a thread pool, so they also slow each other down).
        import concurrent.futures as cf

        def opened():
            with cf.ThreadPoolExecutor(16) as ex:
                list(ex.map(lambda c: call(c[1], c[2], c[3]), calls[1:-1]))
        if "open" in only:
            med, best, _ = _time(opened, args.repeat)
            results.append(("PAGE OPENS (all at once)", med, best, 0))
        if "sort" in only:
            med, best, _ = _time(lambda: _sort(client, lib_id), args.repeat)
            results.append(("SORT PEOPLE NOW (whole job)", med, best, 0))

    print(f"\n{'answer':40} {'median ms':>10} {'best ms':>9} {'bytes':>10}")
    for label, med, best, size in results:
        print(f"{label:40} {med:10.1f} {best:9.1f} {size:10,d}")
    print(f"{'(one after another)':40} {total_serial:10.1f}")
    if args.json:
        Path(args.json).write_text(json.dumps({"made": made, "results": results}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
