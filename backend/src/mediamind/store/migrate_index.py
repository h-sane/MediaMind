"""Build the one app-wide index from the folder indexes (docs/ONE_INDEX_BLUEPRINT.md, stage 1).

The old databases are only read: each is snapshotted with SQLite's backup API and the copy is
brought up to the current schema. Nothing reads the result yet.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path

import numpy as np

from mediamind.config import app_data_dir, library_index_db_path
from mediamind.core.libraries import Library, LibraryRegistry
from mediamind.core.volumes import locate
from mediamind.store import migrate_people, migrate_shared
from mediamind.store.db import open_db
from mediamind.store.face_assignments import ASSIGNMENT_IOU_THRESHOLD, same_frame
from mediamind.store.global_people import global_people_db_path, open_global_db
from mediamind.store.global_people import prepare as prepare_shared
from mediamind.store.persons import _normalized_mean
from mediamind.store.rejected_faces import _iou
from mediamind.store.unified_schema import SCHEMA
from mediamind.store.unified_views import OF_A_FOLDER

logger = logging.getLogger("mediamind.migrate")

INDEX_NAME = "index.sqlite3"
_BOX = ("bbox_x1", "bbox_y1", "bbox_x2", "bbox_y2")
# New person ids start far above any folder index's, so an old id kept somewhere (a restored tab)
# finds nobody and never a different person.
PERSON_ID_BASE = 1_000_000
_ANSWER_TABLES = ("face_assignments", "rejected_matches", "rejected_face_regions")


class MigrationError(RuntimeError):
    pass


def migrate(registry: LibraryRegistry, apply: bool = False) -> dict:
    """Returns counts only, never names. `apply=False` builds in a temporary folder."""
    final = app_data_dir() / INDEX_NAME
    if apply and final.exists():
        raise MigrationError(f"{final} already exists; move it away to build it again")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        building = (app_data_dir() if apply else Path(tmp)) / "index.building.sqlite3"
        building.unlink(missing_ok=True)
        with closing(sqlite3.connect(building)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.executescript(SCHEMA)
            prepare_shared(conn)
            report = _Build(conn, Path(tmp)).run(registry)
            conn.commit()
        if apply:
            building.replace(final)
            report["written_to"] = str(final)
    return report


def _snapshot(source: Path, dest: Path) -> None:
    with closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)) as old, \
            closing(sqlite3.connect(dest)) as copy:
        old.backup(copy)


def _face_of(content_hash: str, row) -> dict:
    return {"content_hash": content_hash, "provider_id": row["provider_id"], "frame_no": row["frame_no"],
            **{c: row[c] for c in _BOX}}


def _same_face(a, b) -> bool:
    return (same_frame(a["frame_no"], b["frame_no"])
            and _iou(tuple(a[c] for c in _BOX), tuple(b[c] for c in _BOX)) >= ASSIGNMENT_IOU_THRESHOLD)


class _Build:
    def __init__(self, conn: sqlite3.Connection, tmp: Path):
        self.db = conn
        self.tmp = tmp
        self.conflicts: list[tuple[str, str, dict]] = []
        self.source: Counter = Counter()   # rows read, per kind
        self.carried: Counter = Counter()  # rows written
        self.folded: Counter = Counter()   # rows already said by another folder
        self.listed: Counter = Counter()   # rows left for the user to settle
        self.dropped: Counter = Counter()  # rows about something no longer there
        self.person_ids: dict[tuple[str, int], int] = {}
        self.contested: list[sqlite3.Row] = []

    # ------------------------------------------------------------------ run

    def run(self, registry: LibraryRegistry) -> dict:
        # Deepest first: the closest folder's faces describe a file two folders hold.
        libraries = sorted(registry.list(), key=lambda lib: (-len(lib.root.parts), lib.id))
        sources = []
        for lib in libraries:
            path = library_index_db_path(lib.root)
            volume_id, prefix = self._folder(lib)
            if not path.exists():
                if (lib.root / ".mediamind" / "index.db").exists():
                    raise MigrationError(f"{lib.name}: its index is still inside the folder; open it in the app first")
                continue
            copy = self.tmp / f"{lib.id}.db"
            try:
                _snapshot(path, copy)
                old = open_db(copy)
            except sqlite3.Error as exc:
                raise MigrationError(f"{lib.name}: its index cannot be read ({exc})") from exc
            sources.append((lib, old, volume_id, prefix))
        try:
            self._people(sources, self._shared())
            for number, (lib, old, volume_id, prefix) in enumerate(sources, 1):
                logger.info("migrate: reading folder %d of %d", number, len(sources))
                self._files_and_faces(lib, old, volume_id, prefix)
                self._answers(lib, old)
                self._by_path(lib, old, volume_id, prefix)
                self._folder_records(lib, old)
        finally:
            for _, old, _, _ in sources:
                old.close()
        # Without these figures SQLite walks every face of a provider where one file would do.
        self.db.execute("ANALYZE")
        self._apply_answers()
        self._centroids()
        self._shared_records()
        self._write_conflicts()
        from mediamind.store.settle import fold_empty_namesakes  # settle imports this module

        fold_empty_namesakes(self.db)
        self._orphans(libraries)
        self.db.execute("ANALYZE")
        return self._check(len(libraries), len(sources))

    def _folder(self, lib: Library) -> tuple[int, str]:
        key, root, inside = locate(lib.root)
        self.db.execute("INSERT OR IGNORE INTO volumes (key, root) VALUES (?, ?)", (key, root))
        volume_id = self.db.execute("SELECT id FROM volumes WHERE key = ?", (key,)).fetchone()["id"]
        self.db.execute("INSERT INTO folders VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (lib.id, volume_id, inside, lib.name, lib.watched, lib.watch_faces, lib.role))
        return volume_id, inside

    def _shared(self) -> tuple[list[list[tuple[str, int]]], set[frozenset]]:
        """The user's cross-folder links and "not the same" answers."""
        path = global_people_db_path()
        if not path.exists():
            return [], set()
        copy = self.tmp / "shared.db"
        _snapshot(path, copy)
        with closing(open_global_db(copy)) as old:
            links: dict[int, list[tuple[str, int]]] = {}
            for r in old.execute("SELECT global_person_id, library_id, local_person_id FROM global_person_links "
                                 "ORDER BY global_person_id, library_id, local_person_id"):
                links.setdefault(r["global_person_id"], []).append((r["library_id"], r["local_person_id"]))
            apart = {frozenset(((r[0], r[1]), (r[2], r[3]))) for r in old.execute(
                "SELECT library_id_a, local_person_id_a, library_id_b, local_person_id_b FROM dismissed_global_links")}
        return list(links.values()), apart

    def _shared_records(self) -> None:
        """Group rules, undo history and the rest of the shared people store."""
        copy = self.tmp / "shared.db"  # taken by _shared
        if not copy.exists():
            return
        with closing(open_global_db(copy)) as old:
            try:
                migrate_shared.copy_shared(old, self.db, self.source, self.carried, self.folded, self.dropped)
            except ValueError as exc:
                raise MigrationError(str(exc)) from exc

    # ------------------------------------------------------------------ people

    def _people(self, sources, shared) -> None:
        links, apart = shared
        people = []
        for lib, old, _, _ in sources:
            for r in old.execute("SELECT * FROM persons ORDER BY id"):
                centroid = np.frombuffer(r["centroid"], dtype=np.float32) if r["centroid"] else None
                people.append(migrate_people.Person(
                    (lib.id, r["id"]), (r["name"] or "").strip() or None, r["provider_id"], centroid,
                    r["primary_folder_path"], r["membership"],
                    str(lib.root / r["primary_folder_path"]) if r["primary_folder_path"] else None))
            for r in old.execute("SELECT person_a_id, person_b_id FROM dismissed_merge_suggestions"):
                apart.add(frozenset(((lib.id, r[0]), (lib.id, r[1]))))
        self.source["persons"] = len(people)
        groups = migrate_people.merge(people, links, apart, self.conflicts, self._shared_faces(sources))
        for number, group in enumerate(groups, 1):
            first = next((p for p in group if p.name), group[0])
            new_id = self.db.execute(
                "INSERT INTO persons (id, auto_label, name, provider_id, centroid) VALUES (?, ?, ?, ?, ?)",
                (PERSON_ID_BASE + number, f"Person_{number:03d}", first.name, first.provider_id,
                 None if first.centroid is None else first.centroid.tobytes())).lastrowid
            for p in group:
                self.person_ids[p.key] = new_id
                self._map(p.key[0], "person", p.key[1], new_id)
                self.db.execute(
                    "INSERT INTO person_folders VALUES (?, ?, ?, ?) ON CONFLICT (person_id, folder_id) "
                    "DO UPDATE SET membership = COALESCE(membership, excluded.membership), "
                    "primary_folder_path = COALESCE(primary_folder_path, excluded.primary_folder_path)",
                    (new_id, p.key[0], p.membership, p.primary_folder))

    @staticmethod
    def _shared_faces(sources) -> list[tuple]:
        """Pairs of people that different folders put on the same face of the same content."""
        seen: dict[tuple[str, str], list] = {}
        pairs: dict[tuple, None] = {}
        for lib, old, _, _ in sources:
            mine = old.execute("SELECT f.*, files.content_hash FROM faces f JOIN files ON files.id = f.file_id "
                               "WHERE f.person_id IS NOT NULL AND files.content_hash IS NOT NULL").fetchall()
            for r in mine:
                for other, key in seen.get((r["content_hash"], r["provider_id"]), []):
                    if key[0] != lib.id and _same_face(other, r):
                        pairs.setdefault((key, (lib.id, r["person_id"])), _face_of(r["content_hash"], r))
            for r in mine:
                seen.setdefault((r["content_hash"], r["provider_id"]), []).append((r, (lib.id, r["person_id"])))
        return [(a, b, face) for (a, b), face in pairs.items()]

    def _map(self, library_id: str, kind: str, old_id: int, new_id: int) -> None:
        self.db.execute("INSERT INTO id_map VALUES (?, ?, ?, ?)", (library_id, kind, old_id, new_id))

    # ------------------------------------------------------------------ files and faces

    def _files_and_faces(self, lib: Library, old, volume_id: int, prefix: str) -> None:
        file_ids = {}
        for r in old.execute("SELECT * FROM files"):
            self.source["files"] += 1
            path = f"{prefix}/{r['path']}" if prefix else r["path"]
            values = (r["kind"], r["size"], r["mtime"], r["content_hash"], r["decoded_ok"], r["phash"])
            have = self.db.execute("SELECT * FROM files WHERE volume_id = ? AND path_key = ?",
                                   (volume_id, path.casefold())).fetchone()
            if have is None:
                new_id = self.db.execute(
                    "INSERT INTO files (volume_id, path, path_key, kind, size, mtime, content_hash, decoded_ok, phash) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (volume_id, path, path.casefold(), *values)).lastrowid
            else:
                new_id = have["id"]
                if r["content_hash"] and have["content_hash"] != r["content_hash"] and r["mtime"] > have["mtime"]:
                    # One index is out of date about this file: the newer one is right.
                    self.db.execute("UPDATE files SET kind=?, size=?, mtime=?, content_hash=?, decoded_ok=?, phash=? "
                                    "WHERE id=?", (*values, new_id))
                    # Faces of the old content go; their id_map rows say so with 0.
                    self.db.execute("UPDATE id_map SET new_id = 0 WHERE kind = 'face' AND new_id IN "
                                    "(SELECT id FROM faces WHERE file_id = ?)", (new_id,))
                    self.db.execute("DELETE FROM faces WHERE file_id = ?", (new_id,))
                else:
                    self.db.execute("UPDATE files SET content_hash = COALESCE(content_hash, ?), "
                                    "phash = COALESCE(phash, ?) WHERE id = ?", (r["content_hash"], r["phash"], new_id))
            extra = dict(r)  # a folder index not opened since schema v20 has none of these
            self.db.execute("UPDATE files SET full_hash = COALESCE(full_hash, ?), width = COALESCE(width, ?), "
                            "height = COALESCE(height, ?) WHERE id = ? AND content_hash IS ?",
                            (extra.get("full_hash"), extra.get("width"), extra.get("height"), new_id,
                             r["content_hash"]))
            file_ids[r["id"]] = new_id
            self._map(lib.id, "file", r["id"], new_id)

        added: set[int] = set()  # this folder's own faces are never folded into each other
        for r in old.execute("SELECT * FROM faces ORDER BY id"):
            if r["file_id"] not in file_ids:
                continue
            self.source["faces"] += 1
            file_id = file_ids[r["file_id"]]
            person = self.person_ids.get((lib.id, r["person_id"]))
            twin = next((f for f in self.db.execute("SELECT * FROM faces WHERE file_id = ? AND provider_id = ?",
                                                    (file_id, r["provider_id"]))
                         if f["id"] not in added and _same_face(f, r)), None)
            if twin is None:
                new_id = self.db.execute(
                    "INSERT INTO faces (file_id, provider_id, frame_no, bbox_x1, bbox_y1, bbox_x2, bbox_y2, "
                    "embedding, person_id, confidence) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (file_id, r["provider_id"], r["frame_no"], *(r[c] for c in _BOX), r["embedding"], person,
                     r["confidence"])).lastrowid
                added.add(new_id)
            else:
                new_id = twin["id"]
                # A named person wins over an unnamed one.
                self.db.execute(
                    "UPDATE faces SET person_id = ?1 WHERE id = ?2 AND ?1 IS NOT NULL AND (person_id IS NULL OR "
                    "(SELECT name FROM persons WHERE id = person_id) IS NULL)", (person, new_id))
            self._map(lib.id, "face", r["id"], new_id)

    # ------------------------------------------------------------------ the user's answers

    def _matching(self, table: str, row) -> list[sqlite3.Row]:
        return [r for r in self.db.execute(f"SELECT * FROM {table} WHERE content_hash = ? AND provider_id = ?",
                                           (row["content_hash"], row["provider_id"])) if _same_face(r, row)]

    def _insert(self, table: str, row, **extra) -> None:
        values = {c: row[c] for c in ("content_hash", "provider_id", *_BOX, "frame_no", "created_at")} | extra
        self.db.execute(f"INSERT INTO {table} ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                        tuple(values.values()))

    def _answers(self, lib: Library, old) -> None:
        for r in old.execute("SELECT * FROM face_assignments ORDER BY id"):
            self.source["names"] += 1
            self._name(r, self.person_ids.get((lib.id, r["person_id"])))
        for r in old.execute("SELECT * FROM rejected_matches ORDER BY id"):
            self.source["nos"] += 1
            person = self.person_ids.get((lib.id, r["person_id"]))
            if person is None:
                self._list("nos", "orphan_answer", "a No about a person that no longer exists")
            elif any(m["person_id"] == person for m in self._matching("rejected_matches", r)):
                self.folded["nos"] += 1
            else:
                self._insert("rejected_matches", r, person_id=person)
                self.carried["nos"] += 1
        for r in old.execute("SELECT * FROM rejected_face_regions ORDER BY id"):
            self.source["not_faces"] += 1
            if self._matching("rejected_face_regions", r):
                self.folded["not_faces"] += 1
            else:
                self._insert("rejected_face_regions", r)
                self.carried["not_faces"] += 1
        for r in old.execute("SELECT * FROM rejected_person_files"):
            self.source["not_in_file"] += 1
            person = self.person_ids.get((lib.id, r["person_id"]))
            if person is None:
                self._list("not_in_file", "orphan_answer", "a file answer about a person that no longer exists")
                continue
            added = self.db.execute("INSERT OR IGNORE INTO rejected_person_files VALUES (?, ?, ?, ?)",
                                    (r["content_hash"], r["provider_id"], person, r["created_at"])).rowcount
            (self.carried if added else self.folded)["not_in_file"] += 1
        for r in old.execute("SELECT * FROM dismissed_merge_suggestions"):
            a, b = (self.person_ids.get((lib.id, r[c])) for c in ("person_a_id", "person_b_id"))
            if a and b and a != b:
                self.db.execute("INSERT OR IGNORE INTO dismissed_merge_suggestions VALUES (?, ?, ?)",
                                (*sorted((a, b)), r["created_at"]))

    def _list(self, kind: str, conflict: str, detail: str, data: dict | None = None) -> None:
        self.listed[kind] += 1
        self.conflicts.append((conflict, detail, data or {}))

    def _name(self, r, person: int | None) -> None:
        if person is None:
            self._list("names", "orphan_answer", "a name for a person that no longer exists")
            return
        user = r["source"] == "user"
        detail = f"file {r['content_hash']}, frame {r['frame_no']}"

        def about(who: int) -> dict:
            return {"persons": [who], "face": _face_of(r["content_hash"], r)}
        if user and any(_same_face(c, r) and c["content_hash"] == r["content_hash"]
                        and c["provider_id"] == r["provider_id"] for c in self.contested):
            self._list("names", "two_names", detail, about(person))
            return
        for have in self._matching("face_assignments", r):
            if have["person_id"] == person:
                if user:
                    self.db.execute("UPDATE face_assignments SET source = 'user' WHERE id = ?", (have["id"],))
                self.folded["names"] += 1
                return
            if user and have["source"] == "user":
                # Never settled silently: neither name is applied.
                self.db.execute("DELETE FROM face_assignments WHERE id = ?", (have["id"],))
                self.carried["names"] -= 1
                self.contested.append(r)
                self._list("names", "two_names", detail, about(have["person_id"]))
                self._list("names", "two_names", detail, about(person))
                return
            if user:
                self.db.execute("DELETE FROM face_assignments WHERE id = ?", (have["id"],))
                self.carried["names"] -= 1
                self.folded["names"] += 1
            else:
                self.folded["names"] += 1  # a cluster's guess never replaces what is there
                return
        learn = r["learn"] if "learn" in r.keys() else 1  # a folder index from before that column
        self._insert("face_assignments", r, person_id=person, source=r["source"], learn=learn)
        self.carried["names"] += 1

    def _apply_answers(self) -> None:
        """A name against a No for the same person is listed; then faces follow the answers."""
        for name in self.db.execute("SELECT * FROM face_assignments WHERE source = 'user'").fetchall():
            for no in self._matching("rejected_matches", name):
                if no["person_id"] != name["person_id"]:
                    continue
                self.db.execute("DELETE FROM face_assignments WHERE id = ?", (name["id"],))
                self.db.execute("DELETE FROM rejected_matches WHERE id = ?", (no["id"],))
                for kind in ("names", "nos"):
                    self.carried[kind] -= 1
                    self._list(kind, "name_against_no", f"file {name['content_hash']}, frame {name['frame_no']}",
                               {"persons": [name["person_id"]], "face": _face_of(name["content_hash"], name)})
                self.contested.append(name)
                break
        faces = "SELECT faces.* FROM faces JOIN files ON files.id = faces.file_id WHERE content_hash = ? AND provider_id = ?"

        def set_person(answer, person, only: int | None = None) -> None:
            for f in self.db.execute(faces, (answer["content_hash"], answer["provider_id"])).fetchall():
                if _same_face(f, answer) and (only is None or f["person_id"] == only):
                    self.db.execute("UPDATE faces SET person_id = ? WHERE id = ?", (person, f["id"]))

        for answer in self.contested:
            set_person(answer, None)
        for no in self.db.execute("SELECT * FROM rejected_matches").fetchall():
            set_person(no, None, only=no["person_id"])
        for name in self.db.execute("SELECT * FROM face_assignments WHERE source = 'user'").fetchall():
            set_person(name, name["person_id"])

    def _by_path(self, lib: Library, old, volume_id: int, prefix: str) -> None:
        def place(rel: str) -> tuple[str, str]:
            path = f"{prefix}/{rel}" if prefix else rel
            return path, path.casefold()

        for r in old.execute("SELECT * FROM manual_tags"):
            self.source["tags"] += 1
            person = self.person_ids.get((lib.id, r["person_id"]))
            if person is None:
                self._list("tags", "orphan_answer", "a tag for a person that no longer exists")
                continue
            added = self.db.execute("INSERT OR IGNORE INTO manual_tags VALUES (?, ?, ?, ?, ?)",
                                    (volume_id, *place(r["path"]), person, r["tagged_at"])).rowcount
            (self.carried if added else self.folded)["tags"] += 1
        for r in old.execute("SELECT * FROM no_face_kept"):
            self.source["kept_without_face"] += 1
            added = self.db.execute("INSERT OR IGNORE INTO no_face_kept VALUES (?, ?, ?, ?)",
                                    (volume_id, *place(r["path"]), r["kept_at"])).rowcount
            (self.carried if added else self.folded)["kept_without_face"] += 1
        # Ignored files are keyed by content, so one list serves every folder as it is.
        for r in old.execute("SELECT * FROM ignored_files"):
            self.db.execute("INSERT OR IGNORE INTO ignored_files VALUES (?, ?)", (r["content_hash"], r["ignored_at"]))

    # ------------------------------------------------------------------ a folder's own records

    def _folder_records(self, lib: Library, old) -> None:
        """Everything that stays per folder, with its ids translated. A row about a face, file or
        person that is no longer there is left behind, and counted."""
        ids = {kind: dict(self.db.execute(
            "SELECT old_id, new_id FROM id_map WHERE library_id = ? AND kind = ? AND new_id <> 0", (lib.id, kind)))
            for kind in ("file", "face", "person")}

        def ids_in(kind: str, text: str) -> str:
            return json.dumps([ids[kind][i] for i in json.loads(text) if i in ids[kind]])

        def copy(table: str, **translate) -> None:
            made = ids.setdefault(table, {})
            for r in old.execute(f"SELECT * FROM {table} ORDER BY rowid"):
                self.source[table] += 1
                row = dict(r) | {"folder_id": lib.id}
                old_id = row.pop("id") if isinstance(row.get("id"), int) else None
                for column, how in translate.items():
                    row[column] = how(row[column])
                if any(row[c] is None for c in translate):
                    self.dropped[table] += 1
                    continue
                cur = self.db.execute(
                    f"INSERT OR IGNORE INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                    tuple(row.values()))
                if not cur.rowcount:
                    self.folded[table] += 1
                    continue
                self.carried[table] += 1
                if old_id is not None:
                    made[old_id] = cur.lastrowid

        face, file, person = (ids[k].get for k in ("face", "file", "person"))
        copy("embeddings")
        copy("scans")
        copy("duplicate_groups")
        copy("duplicate_members", group_id=ids["duplicate_groups"].get)
        copy("dedupe_dismissals")
        copy("duplicate_flags")
        copy("organize_actions")
        copy("manifest_entries", action_id=ids["organize_actions"].get)
        copy("unprocessed_files")
        copy("watch_arrivals")
        copy("video_signatures")
        copy("pending_matches", face_id=face, person_id=person)
        copy("route_choices", file_id=file, person_id=person)
        copy("folder_bindings", accepted_outlier_file_ids=lambda v: ids_in("file", v))
        copy("folder_binding_members", binding_id=ids["folder_bindings"].get, person_id=person)
        copy("binding_suggestions", person_ids=lambda v: ids_in("person", v),
             outlier_file_ids=lambda v: ids_in("file", v))

    def _centroids(self) -> None:
        for person in self.db.execute("SELECT id FROM persons").fetchall():
            vectors = [np.frombuffer(r["embedding"], dtype=np.float32) for r in self.db.execute(
                "SELECT embedding FROM faces WHERE person_id = ?", (person["id"],))]
            if vectors:
                self.db.execute("UPDATE persons SET centroid = ? WHERE id = ?",
                                (_normalized_mean(vectors).tobytes(), person["id"]))

    def _write_conflicts(self) -> None:
        """One line per thing to settle: the same face or the same people met twice is one."""
        items: dict[tuple, list] = {}
        for kind, detail, data in self.conflicts:
            people = [self.person_ids[tuple(p)] if isinstance(p, (list, tuple)) else p
                      for p in data.get("persons", [])]
            face = data.get("face")
            key = (kind, json.dumps(face, sort_keys=True)) if face else (kind, detail, *sorted(people))
            have = items.setdefault(key, [kind, detail, {"persons": []} | ({"face": face} if face else {})])
            have[2]["persons"] = list(dict.fromkeys(have[2]["persons"] + people))
        self.conflicts = [(kind, detail, data) for kind, detail, data in items.values()]
        asked = [data["face"] for kind, _, data in self.conflicts if kind in ("two_names", "name_against_no")]
        self.conflicts = [c for c in self.conflicts if c[0] != "face_named_two_ways" or not any(
            f["content_hash"] == c[2]["face"]["content_hash"] and _same_face(f, c[2]["face"]) for f in asked)]
        self.db.executemany("INSERT INTO migration_conflicts (kind, detail, data) VALUES (?, ?, ?)",
                            [(kind, detail, json.dumps(data)) for kind, detail, data in self.conflicts])

    def _orphans(self, libraries: list[Library]) -> None:
        """Index files no registered folder owns are left where they are and not imported. Counted,
        with the answers in them that no registered folder also holds."""
        paths = [library_index_db_path(lib.root) for lib in libraries]
        owned, folder = {p.parent.name for p in paths}, app_data_dir() / "library_index"
        self.orphans = self.orphans_with_answers = self.orphan_only_answers = 0
        for path in sorted(folder.glob(f"*/{library_index_db_path(Path('.')).name}")):
            if path.parent.name in owned:
                continue
            self.orphans += 1
            lonely = 0
            try:
                with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as old:
                    old.row_factory = sqlite3.Row
                    have = {r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
                    for table in _ANSWER_TABLES:
                        if table not in have:
                            continue
                        where = " WHERE source = 'user'" if table == "face_assignments" else ""
                        for r in old.execute(f"SELECT * FROM {table}{where}"):
                            lonely += not self.db.execute(
                                f"SELECT 1 FROM {table} WHERE content_hash = ? AND provider_id = ?",
                                (r["content_hash"], r["provider_id"])).fetchone()
            except sqlite3.Error:
                logger.exception("migrate: an index with no folder cannot be read")
                continue
            self.orphans_with_answers += bool(lonely)
            self.orphan_only_answers += lonely

    # ------------------------------------------------------------------ checks

    def _check(self, folders: int, indexed: int) -> dict:
        for kind, mapped in (("files", "file"), ("faces", "face"), ("persons", "person")):
            got = self.db.execute("SELECT count(*) FROM id_map WHERE kind = ?", (mapped,)).fetchone()[0]
            if got != self.source[kind]:
                raise MigrationError(f"{kind}: read {self.source[kind]} but placed {got}")
        answers = ("names", "nos", "not_faces", "not_in_file", "tags", "kept_without_face")
        for kind in answers:
            total = self.carried[kind] + self.folded[kind] + self.listed[kind]
            if total != self.source[kind]:
                raise MigrationError(f"{kind}: read {self.source[kind]} but accounted for {total}")
        count = lambda sql: self.db.execute(sql).fetchone()[0]
        for table in OF_A_FOLDER:
            got = count(f"SELECT count(*) FROM {table}")
            if got != self.carried[table] or self.source[table] != got + self.folded[table] + self.dropped[table]:
                raise MigrationError(f"{table}: read {self.source[table]} but carried {got}")
        report = {
            "folders": folders, "folders_with_an_index": indexed,
            "volumes": count("SELECT count(*) FROM volumes"),
            "volumes_away": count("SELECT count(*) FROM volumes WHERE key LIKE 'unmounted:%'"),
            "files": f"{self.source['files']} rows -> {count('SELECT count(*) FROM files')} files",
            "faces": f"{self.source['faces']} rows -> {count('SELECT count(*) FROM faces')} faces",
            "people": f"{self.source['persons']} rows -> {count('SELECT count(*) FROM persons')} people",
        }
        for kind in answers:
            report[kind] = (f"{self.source[kind]} read: {self.carried[kind]} kept, {self.folded[kind]} said twice, "
                            f"{self.listed[kind]} to settle")
        left = sum(self.dropped.values())  # folder records and shared-store rows alike
        if left:
            report["records about something gone"] = left
        if self.orphans:
            report["indexes with no folder (left on disk, not imported)"] = (
                f"{self.orphans}; {self.orphans_with_answers} hold {self.orphan_only_answers} "
                "answers found nowhere else")
        for kind, n in sorted(Counter(c[0] for c in self.conflicts).items()):
            report[f"to settle: {kind}"] = n
        return report
