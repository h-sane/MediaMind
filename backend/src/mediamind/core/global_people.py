"""Cross-library People aggregation.

`store/global_people.py` is pure DB access for the small app-data-level
identity store; this module is the business logic that combines it with
each registered library's own per-library index (`store/persons.py`) to
answer "what does this global person's media look like, across every
library it's linked in."
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

from mediamind.config import global_moves_dir
from mediamind.core import own_moves
from mediamind.core.libraries import Library, LibraryRegistry
from mediamind.core.reachability import same_drive_name
from mediamind.core.safety import FileOp
from mediamind.core.safety import execute as safety_execute
from mediamind.store import face_writes, fingerprints
from mediamind.store import global_people as gp_store
from mediamind.store import persons as persons_store
from mediamind.store import unified_overview
from mediamind.store.db import LibraryOffline, reads_unified
from mediamind.store.db import open_library_db as _open_index_db


def open_library_db(library: Library) -> sqlite3.Connection:
    return _open_index_db(Path(library.path))


@dataclass
class _LibFaceData:
    """One registered library's face data, read once: its provider, its named
    local persons, and every local person's summary (for member counts)."""

    provider_id: str
    named: list[tuple[int, str]]  # (local_person_id, name)
    summaries: dict[int, persons_store.PersonSummary]


def _load_lib_face_data(lib: Library) -> _LibFaceData | None:
    """Open one library's DB once and read everything both the sync and the
    aggregation need. Returns None if the library has no face scan yet or its
    DB can't be opened (removed drive, corrupt file) â€” same skip behavior the
    old sequential code had, just isolated so it can run off-thread."""
    try:
        conn = open_library_db(lib)
    except (LibraryOffline, OSError, sqlite3.Error):
        return None
    try:
        scan = persons_store.latest_faces_scan(conn)
        if scan is None:
            return None
        provider_id = json.loads(scan["params"] or "{}").get("provider_id", "")
        named = [
            (r["id"], r["name"])
            for r in conn.execute(
                "SELECT id, name FROM persons WHERE provider_id = ? AND name IS NOT NULL",
                (provider_id,),
            ).fetchall()
        ]
        summaries = {s.id: s for s in persons_store.list_person_summaries(conn, provider_id)}
        return _LibFaceData(provider_id=provider_id, named=named, summaries=summaries)
    finally:
        conn.close()


def _one_index_face_data(libraries: list[Library]) -> dict[str, _LibFaceData]:
    out = {}
    for lib_id, (provider_id, people) in unified_overview.folder_people(libraries).items():
        summaries = {
            p["id"]: persons_store.PersonSummary(
                id=p["id"], auto_label=p["auto_label"], name=p["name"], face_count=p["faces"],
                media_count=p["media"], sample_face_ids=p["samples"],
                primary_folder_path=p["primary_folder_path"],
            )
            for p in people
        }
        out[lib_id] = _LibFaceData(
            provider_id=provider_id, named=[(p["id"], p["name"]) for p in people if p["name"] is not None],
            summaries=summaries)
    return out


def _load_all_lib_face_data(registry: LibraryRegistry) -> dict[str, _LibFaceData]:
    """Every registered library's face data, read concurrently â€” each library
    is an independent DB open+query (sqlite connections aren't shared across
    threads, but here every thread opens its own), so this is the NÃ—-slower
    sequential loop's parallel replacement. Cold "People (All Libraries)" load
    was opening every library's DB one at a time (see the route's TTL cache,
    which only helped repeat calls)."""
    libs = registry.list()
    if not libs:
        return {}
    if reads_unified():
        return _one_index_face_data(libs)
    with ThreadPoolExecutor(max_workers=min(8, len(libs))) as pool:
        results = list(pool.map(_load_lib_face_data, libs))
    return {lib.id: data for lib, data in zip(libs, results) if data is not None}


def sync_named_persons(
    gp_conn: sqlite3.Connection,
    registry: LibraryRegistry,
    *,
    lib_data: dict[str, _LibFaceData] | None = None,
) -> None:
    """Ensure every NAMED local person, in every registered library, has a
    global identity â€” auto-creating a same-name global person the first time
    it's seen unlinked. This is triggered lazily by reading the Global People
    view (see `list_aggregated`), not by a write-hook on the naming/ingest
    path, so `store/persons.py`'s `rename_person` and `core/ingest.py` stay
    untouched. A person already linked (by this sync or by an explicit
    cross-library link, Phase 4) is left alone.

    `lib_data` lets a caller that already loaded every library's face data
    (`list_aggregated`) share it instead of re-opening every DB; the gp_conn
    writes stay on the calling thread (a sqlite connection can't cross
    threads)."""
    if lib_data is None:
        lib_data = _load_all_lib_face_data(registry)
    links = {(link.library_id, link.local_person_id): gid for gid, link in gp_store.all_links(gp_conn)}
    # In the one index the same number in another folder is the same person: it joins their identity.
    of_person = {pid: gid for (_, pid), gid in links.items()} if reads_unified() else {}
    for lib_id, data in lib_data.items():
        for pid, name in data.named:
            if (lib_id, pid) in links:
                continue
            gid = of_person.get(pid) or gp_store.create_global_person(gp_conn, name)
            if reads_unified():
                of_person[pid] = gid
            gp_store.link(gp_conn, gid, lib_id, pid, data.provider_id)


def list_aggregated(gp_conn: sqlite3.Connection, registry: LibraryRegistry) -> list[dict]:
    """One entry per global person, with per-library member summaries and a
    total media count. Opens every registered library's DB once, concurrently
    (`_load_all_lib_face_data`); the route layer caches the result with a short
    TTL on top of that."""
    lib_data = _load_all_lib_face_data(registry)
    sync_named_persons(gp_conn, registry, lib_data=lib_data)

    library_by_id = {lib.id: lib for lib in registry.list()}

    links = gp_store.links_by_global(gp_conn)
    out: list[dict] = []
    for gperson in gp_store.list_global_persons(gp_conn):
        members: list[dict] = []
        total_media = 0
        for plink in links.get(gperson.id, ()):
            lib = library_by_id.get(plink.library_id)
            data = lib_data.get(plink.library_id)
            summary = data.summaries.get(plink.local_person_id) if data else None
            if lib is None or summary is None:
                continue  # library removed or person deleted since linking
            total_media += summary.media_count
            members.append(
                {
                    "library_id": plink.library_id,
                    "library_name": lib.name,
                    "library_path": lib.path,
                    "local_person_id": plink.local_person_id,
                    "provider_id": plink.provider_id,
                    "name": summary.name,
                    "face_count": summary.face_count,
                    "media_count": summary.media_count,
                    "sample_face_ids": summary.sample_face_ids,
                }
            )
        out.append(
            {
                "id": gperson.id,
                "name": gperson.name,
                "primary_location": gperson.primary_location,
                "media_count": total_media,
                "members": members,
            }
        )
    return out


# ---------------------------------------------------------------------------
# Cross-library link suggestions â€” always a suggestion, never auto-linked
# (the maintainer: "even above 90-95% [...] always require my permission" for
# cross-library identity, unlike the confidence-gated auto-classification
# within one library, Phase 5).
# ---------------------------------------------------------------------------

def _folder_entries(registry: LibraryRegistry) -> list[dict]:
    """The named people of every folder index, each with its average face."""
    entries: list[dict] = []
    for lib in registry.list():
        try:
            conn = open_library_db(lib)
        except (LibraryOffline, OSError, sqlite3.Error):
            continue
        try:
            scan = persons_store.latest_faces_scan(conn)
            if scan is None:
                continue
            provider_id = json.loads(scan["params"] or "{}").get("provider_id", "")
            centroids = persons_store.load_person_centroids(conn, provider_id)
            named_rows = conn.execute(
                "SELECT id FROM persons WHERE provider_id = ? AND name IS NOT NULL", (provider_id,)
            ).fetchall()
            named_ids = {r["id"] for r in named_rows}
            for pid, centroid in centroids.items():
                if pid in named_ids:
                    entries.append(
                        {"library_id": lib.id, "local_person_id": pid, "provider_id": provider_id,
                         "centroid": centroid, "folders": [lib.id]}
                    )
        finally:
            conn.close()
    return entries


def _one_index_entries(registry: LibraryRegistry, lib_data: dict[str, _LibFaceData] | None) -> list[dict]:
    """The same for the one index, where a person has one number everywhere: one entry a person,
    with the folders it is in, so meeting it again is not a second person to link it to."""
    entries: dict[int, dict] = {}
    centroids = unified_overview.centroids()
    for lib_id, data in (lib_data or _load_all_lib_face_data(registry)).items():
        for pid, _name in data.named:
            if pid not in centroids:
                continue
            entry = entries.setdefault(pid, {"library_id": lib_id, "local_person_id": pid, "folders": [],
                                             "provider_id": data.provider_id, "centroid": centroids[pid]})
            entry["folders"].append(lib_id)
    return list(entries.values())


def named_centroids(registry: LibraryRegistry, lib_data: dict) -> dict:
    """(library_id, person id) -> (face provider, centre of their faces), for every named person."""
    entries = _one_index_entries(registry, lib_data) if reads_unified() else _folder_entries(registry)
    return {(lib, e["local_person_id"]): (e["provider_id"], e["centroid"]) for e in entries for lib in e["folders"]}


def list_link_suggestions(
    gp_conn: sqlite3.Connection, registry: LibraryRegistry, *, lib_data: dict[str, _LibFaceData] | None = None
) -> list[dict]:
    """Pairs of NAMED local persons, in different libraries, whose centroids
    are close enough to plausibly be the same person â€” most-similar first.
    Restricted to named persons (like the global identities themselves,
    Phase 2) so a suggestion always has two real names to compare, and to
    pairs sharing `provider_id` â€” embeddings from different face-recognition
    models/providers are not comparable, so cross-provider pairs are silently
    skipped rather than compared."""
    sync_named_persons(gp_conn, registry, lib_data=lib_data)
    dismissed = gp_store.dismissed_link_pairs(gp_conn)

    entries = _one_index_entries(registry, lib_data) if reads_unified() else _folder_entries(registry)

    by_provider: dict[str, list[dict]] = {}
    for entry in entries:
        by_provider.setdefault(entry["provider_id"], []).append(entry)
    # Read once: asked pair by pair, this was close to a million queries on a real library.
    global_of = {(link.library_id, link.local_person_id): gid for gid, link in gp_store.all_links(gp_conn)}

    out: list[dict] = []
    for same in by_provider.values():
        vectors = np.stack([e["centroid"] for e in same])
        alike = np.triu(vectors @ vectors.T >= persons_store.MERGE_SUGGESTION_MIN_SIM, k=1)
        for i, j in np.argwhere(alike):
            a, b = same[i], same[j]
            # Linking is across folders; two people of one folder are that folder's merge question.
            other = next((f for f in b["folders"] if f != a["folders"][0]), None)
            if other is None:
                continue
            a = a | {"library_id": a["folders"][0]}
            b = b | {"library_id": other}
            gid_a = global_of.get((a["library_id"], a["local_person_id"]))
            gid_b = global_of.get((b["library_id"], b["local_person_id"]))
            if gid_a is not None and gid_a == gid_b:
                continue  # already the same global identity
            key_a = (a["library_id"], a["local_person_id"])
            key_b = (b["library_id"], b["local_person_id"])
            lo, hi = (key_a, key_b) if key_b >= key_a else (key_b, key_a)
            if (lo[0], lo[1], hi[0], hi[1]) in dismissed:
                continue
            out.append(
                {
                    "library_id_a": a["library_id"],
                    "local_person_id_a": a["local_person_id"],
                    "library_id_b": b["library_id"],
                    "local_person_id_b": b["local_person_id"],
                    "similarity": float(np.dot(a["centroid"], b["centroid"])),
                }
            )
    out.sort(key=lambda s: s["similarity"], reverse=True)
    return out[: persons_store.MAX_MERGE_SUGGESTIONS]


def list_move_suggestions(gp_conn: sqlite3.Connection, registry: LibraryRegistry) -> list[dict]:
    """Files virtually tagged to a global person with a `primary_location`
    set, whose absolute path isn't already under that location â€” grouped by
    global person. A live read, not a stored/triggered write: a file
    "becoming tagged" needs no event, the next read just reflects it, and
    the filesystem stays the source of truth. Setting `primary_location`
    (Phase 2/3) never moves anything by itself â€” this is the read that turns
    it into concrete suggestions for the Suggestions tab (Phase 7) to
    execute, only on explicit confirmation."""
    library_by_id = {lib.id: lib for lib in registry.list()}
    links = gp_store.links_by_global(gp_conn)
    # Each folder is opened once, not once per person in it.
    folders: dict[str, tuple[sqlite3.Connection, Path] | None] = {}
    out: list[dict] = []
    try:
        for gperson in gp_store.list_global_persons(gp_conn):
            if not gperson.primary_location:
                continue
            primary = same_drive_name(Path(gperson.primary_location))
            dismissed = gp_store.dismissed_move_hashes(gp_conn, gperson.id)

            items: list[dict] = []
            for plink in links.get(gperson.id, ()):
                if plink.library_id not in folders:
                    folders[plink.library_id] = _open_folder(library_by_id.get(plink.library_id))
                if folders[plink.library_id] is None:
                    continue
                conn, root = folders[plink.library_id]
                for pf in persons_store.files_for_person(conn, plink.local_person_id):
                    if pf.content_hash and pf.content_hash in dismissed:
                        continue
                    abs_path = root / pf.path
                    try:
                        already_there = abs_path.is_relative_to(primary)
                    except ValueError:
                        already_there = False
                    if already_there:
                        continue
                    items.append(
                        {
                            "library_id": plink.library_id,
                            "file_id": pf.file_id,
                            "abs_path": str(abs_path),
                            "content_hash": pf.content_hash,
                        }
                    )

            if items:
                out.append(
                    {
                        "global_person_id": gperson.id,
                        "global_person_name": gperson.name,
                        "primary_location": gperson.primary_location,
                        "items": items,
                    }
                )
    finally:
        for opened in folders.values():
            if opened is not None:
                opened[0].close()
    return out


def _open_folder(lib) -> tuple[sqlite3.Connection, Path] | None:
    """A registered folder's index and root, or None when it is gone or cannot be opened. The root
    is resolved once per folder, not per file: each resolve is a round-trip on a NAS."""
    if lib is None:
        return None
    try:
        return open_library_db(lib), same_drive_name(Path(lib.path))
    except (LibraryOffline, OSError, sqlite3.Error):
        return None


def resolve_link_suggestion(
    gp_conn: sqlite3.Connection,
    library_id_a: str,
    local_person_id_a: int,
    library_id_b: str,
    local_person_id_b: int,
    provider_id: str,
) -> None:
    """Accept a suggestion â€” always an explicit user action, never automatic.
    Both sides are expected to already have a global identity (every named
    local person gets one lazily via `sync_named_persons`); B's link is
    repointed onto A's global person, and B's now-empty global person (if it
    had no other members) is pruned so accepting a suggestion doesn't leave a
    duplicate single-member identity behind."""
    gid_a = gp_store.global_for_local(gp_conn, library_id_a, local_person_id_a)
    gid_b = gp_store.global_for_local(gp_conn, library_id_b, local_person_id_b)
    if gid_a is None and gid_b is None:
        raise ValueError("Neither local person has a global identity yet")
    if gid_a is None:
        gid_a = gid_b
    if gid_a == gid_b:
        return
    gp_store.link(gp_conn, gid_a, library_id_b, local_person_id_b, provider_id)
    if gid_b is not None and not gp_store.links_for_global(gp_conn, gid_b):
        gp_store.delete_global_person(gp_conn, gid_b)


# ---------------------------------------------------------------------------
# Bulk cross-drive move execution â€” the only place files under a "primary
# location" story actually move. Reuses core/safety.py's execute()
# unchanged: copy-then-delete, fsync, collision-safe naming, per-file error
# isolation, dry-run, manifest, count check â€” every CLAUDE.md safety
# invariant, no new safety code here.
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class MoveRequestItem:
    global_person_id: int
    library_id: str
    file_id: int


@dataclass(frozen=True)
class ResolvedMoveItem:
    global_person_id: int
    library_id: str
    file_id: int
    source_abs: Path
    dest_folder: Path


def move_plan_hash(items: list[ResolvedMoveItem]) -> str:
    """Content hash of a move batch's (library, file, destination) triples,
    order-independent â€” mirrors `organize_plan.plan_hash`'s reasoning: a
    same-count-but-different-contents drift between preview and execute
    (e.g. a suggestion was dismissed and a different one took its slot)
    should still be caught, not just a count check."""
    triples = sorted((r.library_id, r.file_id, str(r.dest_folder)) for r in items)
    h = hashlib.sha256()
    for library_id, file_id, dest in triples:
        h.update(library_id.encode("utf-8"))
        h.update(b"\0")
        h.update(str(file_id).encode("utf-8"))
        h.update(b"\0")
        h.update(dest.encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()


def resolve_move_items(
    gp_conn: sqlite3.Connection, registry: LibraryRegistry, items: list[MoveRequestItem]
) -> list[ResolvedMoveItem]:
    """Resolve each requested (global_person_id, library_id, file_id) into a
    concrete source path + destination folder. The destination is always
    read server-side from the person's own `primary_location` â€” never taken
    from client input directly, so a client can't smuggle in an arbitrary
    destination. A file that's vanished since the suggestion was generated
    (already moved/deleted) is skipped, not a hard error â€” the rest of the
    batch still proceeds."""
    library_by_id = {lib.id: lib for lib in registry.list()}
    person_cache: dict[int, gp_store.GlobalPerson] = {}
    conns: dict[str, sqlite3.Connection] = {}
    resolved: list[ResolvedMoveItem] = []
    try:
        for item in items:
            person = person_cache.get(item.global_person_id)
            if person is None:
                person = gp_store.get_global_person(gp_conn, item.global_person_id)
                if person is None:
                    raise ValueError(f"Unknown global person {item.global_person_id}")
                person_cache[item.global_person_id] = person
            if not person.primary_location:
                raise ValueError(f'"{person.name}" has no primary location set')

            lib = library_by_id.get(item.library_id)
            if lib is None:
                raise ValueError(f"Unknown library {item.library_id}")
            conn = conns.get(item.library_id)
            if conn is None:
                conn = open_library_db(lib)
                conns[item.library_id] = conn

            row = conn.execute("SELECT path FROM files WHERE id = ?", (item.file_id,)).fetchone()
            if row is None:
                continue
            resolved.append(
                ResolvedMoveItem(
                    global_person_id=item.global_person_id,
                    library_id=item.library_id,
                    file_id=item.file_id,
                    source_abs=Path(lib.path) / row["path"],
                    dest_folder=Path(person.primary_location),
                )
            )
    finally:
        for conn in conns.values():
            conn.close()
    return resolved


def execute_move_plan(
    gp_conn: sqlite3.Connection,
    registry: LibraryRegistry,
    items: list[MoveRequestItem],
    *,
    dry_run: bool,
    expected_count: int | None,
    expected_plan_hash: str | None,
    on_progress: Callable[[int, int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> dict:
    resolved = resolve_move_items(gp_conn, registry, items)
    if not resolved:
        raise ValueError("Nothing to move â€” every requested file was already gone")

    if expected_count is not None and len(resolved) != expected_count:
        raise ValueError(
            f"Plan changed: expected {expected_count} moves but server computed "
            f"{len(resolved)}. Refresh and re-confirm."
        )
    if expected_plan_hash is not None and move_plan_hash(resolved) != expected_plan_hash:
        raise ValueError(
            "Plan contents changed since you confirmed (a suggestion was dismissed or "
            "added) even though the count may match. Refresh and re-confirm."
        )

    ops = [FileOp(source=r.source_abs, dest_folder=r.dest_folder, mode="move") for r in resolved]
    manifest_path = global_moves_dir() / "manifests" / f"{time.strftime('%Y%m%d-%H%M%S')}_global-move.csv"

    report = safety_execute(
        ops, manifest_path=manifest_path, dry_run=dry_run,
        on_progress=on_progress, should_cancel=should_cancel,
    )

    by_person: dict[int, int] = {}
    for r in resolved:
        by_person[r.global_person_id] = by_person.get(r.global_person_id, 0) + 1
    for gid, count in by_person.items():
        person = gp_store.get_global_person(gp_conn, gid)
        gp_store.record_move_action(
            gp_conn, gid,
            dest_folder=str(person.primary_location) if person and person.primary_location else "",
            file_count=count, dry_run=dry_run, manifest_path=str(manifest_path),
            ok_count=report.handled, error_count=len(report.errors),
        )

    if not dry_run:
        # Filesystem is source of truth: the moved file is gone from its
        # source library, so drop its stale `files` row there. If the
        # destination is itself a registered library, its own watcher/ingest
        # picks the arrived file up independently â€” appearing as an
        # unlinked local cluster there, not auto-relinked to this global
        # identity (a deliberate, safe ceiling: no silent wrong auto-tag).
        moved_sources = {e.source for e in report.entries if e.action == "moved"}
        by_library: dict[str, list[int]] = {}
        for r in resolved:
            if str(r.source_abs) in moved_sources:
                by_library.setdefault(r.library_id, []).append(r.file_id)
        library_by_id = {lib.id: lib for lib in registry.list()}
        for library_id, file_ids in by_library.items():
            lib = library_by_id.get(library_id)
            if lib is None:
                continue
            conn = open_library_db(lib)
            try:
                face_writes.delete_files(conn, file_ids)
                conn.commit()
            finally:
                conn.close()

    return {
        "planned": report.planned,
        "handled": report.handled,
        "ok": report.ok,
        "dry_run": dry_run,
        "manifest_path": str(report.manifest_path) if report.manifest_path else None,
        "entries": [
            {"source": e.source, "action": e.action, "destination": e.destination, "error": e.error}
            for e in report.entries
        ],
        "plan_hash": move_plan_hash(resolved),
    }


# ---------------------------------------------------------------------------
# Undo â€” reverse the most recent cross-library move batch. The forward move's
# manifest (written by core/safety.py) records every source -> destination, so
# undo just replays those in reverse through the same copy-then-delete
# `execute()`. Deliberately no `files`-row bookkeeping: the forward move
# already dropped the source rows, and the filesystem is the source of truth
# (safety rule #4) â€” the returned-to-source files are re-picked-up by that
# library's own watcher/rescan, exactly as the arriving files were at the
# destination. No auto-relink either: a safe ceiling, not a silent wrong tag.
# ---------------------------------------------------------------------------

def libraries_for_paths(registry: LibraryRegistry, paths: list[str]) -> set[str]:
    """The ids of every registered library that physically contains one of
    `paths`. Used to lock the right libraries around a move/undo so a
    concurrent scan or organize on any of them can't race the file operations
    (mirrors organize.py's single-library guard, generalised to the several
    libraries a cross-drive batch spans)."""
    libs = registry.list()
    ids: set[str] = set()
    for raw in paths:
        p = Path(raw)
        for lib in libs:
            try:
                if p.is_relative_to(Path(lib.path)):
                    ids.add(lib.id)
                    break
            except ValueError:
                continue
    return ids


def _read_manifest_moves(manifest_path: Path) -> list[tuple[str, str]]:
    """(source, destination) for every successfully-moved row in a move
    manifest. Rows that errored or were dry-run are ignored â€” only real
    moves can be reversed."""
    pairs: list[tuple[str, str]] = []
    with open(manifest_path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if row.get("action") == "moved" and row.get("source") and row.get("destination"):
                pairs.append((row["source"], row["destination"]))
    return pairs


@dataclass(frozen=True)
class UndoPlan:
    undoable: gp_store.UndoableMove
    ops: list[FileOp]           # reverse moves: destination -> original source folder
    involved_libraries: set[str]


def plan_undo(gp_conn: sqlite3.Connection, registry: LibraryRegistry,
              manifest_path: str | None = None) -> UndoPlan | None:
    """Compute (but don't run) the reversal of the most recent move batch (or
    of the batch with `manifest_path`), so the route can lock the involved
    libraries before executing. Returns None if there's nothing to undo, or
    the manifest is gone/empty (a manifest the user deleted can't be replayed)."""
    undoable = gp_store.latest_undoable_move(gp_conn, manifest_path)
    if undoable is None:
        return None
    manifest = Path(undoable.manifest_path)
    if not manifest.is_file():
        return None
    # A file no longer where the move put it was already put back by an earlier, partly failed
    # undo (or the user moved it on): replaying it again would only fail, forever.
    pairs = [(src, dest) for src, dest in _read_manifest_moves(manifest) if Path(dest).is_file()]
    if not pairs:
        return None
    ops = [FileOp(source=Path(dest), dest_folder=Path(src).parent, mode="move") for src, dest in pairs]
    involved = libraries_for_paths(registry, [p for pair in pairs for p in pair])
    return UndoPlan(undoable=undoable, ops=ops, involved_libraries=involved)


def execute_undo(
    gp_conn: sqlite3.Connection,
    plan: UndoPlan,
    *,
    on_progress: Callable[[int, int], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    registry: LibraryRegistry | None = None,
    mark_undone: bool = True,
) -> dict:
    """Replay a move batch in reverse (or the part of it in `plan.ops`, with `mark_undone`
    False). Marks the original manifest undone
    only on a fully-clean run (report.ok) â€” a partial failure leaves it
    undoable so the user can retry, matching organize.py's undo. With the
    `registry`, the index follows the files back (core/reindex.py)."""
    manifest_path = global_moves_dir() / "manifests" / f"{time.strftime('%Y%m%d-%H%M%S')}_global-move-undo.csv"
    places: list[Path] = []

    def expect(path: Path) -> None:
        places.append(path)
        own_moves.expect(path)

    report = safety_execute(
        plan.ops, manifest_path=manifest_path, dry_run=False,
        on_progress=on_progress, should_cancel=should_cancel,
        on_place=expect if registry is not None else None,
    )
    if report.ok and mark_undone:
        gp_store.mark_manifest_undone(gp_conn, plan.undoable.manifest_path)
    back = [(e.source, e.destination) for e in report.entries if e.action == "moved"]
    arrived = {os.path.normcase(d) for _, d in back}
    own_moves.forget(p for p in places if os.path.normcase(str(p)) not in arrived)
    fingerprints.move_paths(gp_conn, back)
    if registry is not None:
        from mediamind.core.reindex import reindex_moved

        reindex_moved(registry, back)
    return {
        "planned": report.planned,
        "handled": report.handled,
        "ok": report.ok,
        "dry_run": False,
        "manifest_path": str(report.manifest_path) if report.manifest_path else None,
        "entries": [
            {"source": e.source, "action": e.action, "destination": e.destination, "error": e.error}
            for e in report.entries
        ],
    }
