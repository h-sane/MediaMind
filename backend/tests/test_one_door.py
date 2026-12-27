"""One door to the indexes (ADR-0013, docs/ONE_INDEX_BLUEPRINT.md).

Every connection to a folder's index or the shared people store comes from `store/db.py` and
`store/global_people.py`, and every write to those tables lives in `store/`. `NOT_YET_CONVERTED`
lists the files that still write from outside `store/`; it only ever gets shorter, and the test
fails when an entry no longer has anything to convert, so the list is the progress meter.
"""
from __future__ import annotations

import ast
import re
import sqlite3
from pathlib import Path

import pytest

from mediamind.store import db as store_db
from mediamind.store import global_people

ROOT = Path(__file__).resolve().parents[1] / "src" / "mediamind"
WRITE = re.compile(r"\s*(INSERT|UPDATE|DELETE|REPLACE)\b", re.I)
# Outside store/ not even schema changes or pragmas may be issued.
SCHEMA = re.compile(r"\s*(CREATE|DROP|ALTER|PRAGMA|VACUUM|REINDEX|ATTACH|DETACH)\b", re.I)

# Own their connection by design: the door itself, the one-time migrations, and the three
# separate databases the one-index work leaves alone.
MAY_CONNECT = {
    "store/db.py", "store/unified_views.py", "store/global_people.py", "store/legacy_scrub.py", "store/migrate_index.py",
    "core/discovery.py", "core/folder_stats.py", "core/media_index.py", "store/switch.py", "store/parked_files.py",
    "store/new_database.py",  # makes the files the doors open
}
SEPARATE_DATABASES = {"core/discovery.py", "core/folder_stats.py", "core/media_index.py"}
# Store files whose every write statement already names `main.<table>`.
CONVERTED_STORE = {"store/face_writes.py", "store/inbox_writes.py", "store/pool_writes.py", "store/fingerprints.py",
                   "store/global_people.py", "store/route_writes.py", "store/audit.py", "store/bindings.py",
                   "store/duplicate_flags.py", "store/duplicates.py", "store/embeddings.py",
                   "store/face_assignments.py", "store/materialize.py", "store/missing_files.py", "store/persons.py",
                   "store/rejected_faces.py", "store/rejected_matches.py", "store/rejected_persons.py",
                   "store/unprocessed.py", "store/scoped.py"}

NOT_YET_CONVERTED: set[str] = set()
# Builds a SELECT in a local variable the test cannot follow (read by hand: chunks `IN (...)` lists).
DYNAMIC_READS = {"core/placement.py"}


def _sql(node: ast.expr) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values)
    return None


def _calls(path: Path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call):
            yield node


def _files():
    for f in sorted(ROOT.rglob("*.py")):
        yield f.relative_to(ROOT).as_posix(), f


def _writes(path: Path) -> list[tuple[int, str]]:
    out = []
    for c in _calls(path):
        if isinstance(c.func, ast.Attribute) and c.func.attr in ("execute", "executemany") and c.args:
            s = _sql(c.args[0])
            if s and WRITE.match(s):
                out.append((c.lineno, s))
    return out


def test_connections_come_from_the_doors():
    bad = []
    for rel, f in _files():
        if rel in MAY_CONNECT:
            continue
        for c in _calls(f):
            name = ast.unparse(c.func)
            if name in ("sqlite3.connect", "open_db", "db.open_db", "store_db.open_db"):
                bad.append(f"{rel}:{c.lineno} {name}")
    assert not bad, "open indexes through open_library_db / open_global_db:\n" + "\n".join(bad)


def test_no_schema_statements_or_dynamic_writes_outside_store():
    """SQL built from variables is only allowed when it reads: a non-constant first argument
    must be a SELECT in some constant piece, never start with a write or schema keyword."""
    bad = []
    for rel, f in _files():
        if rel.startswith("store/") or rel in SEPARATE_DATABASES or rel in DYNAMIC_READS:
            continue
        consts = {t.id: n.value.value for n in ast.parse(f.read_text(encoding="utf-8")).body
                  if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)
                  for t in n.targets if isinstance(t, ast.Name)}
        for c in _calls(f):
            if not (isinstance(c.func, ast.Attribute) and c.func.attr in ("execute", "executemany", "executescript") and c.args):
                continue
            s = _sql(c.args[0])
            pieces = [consts.get(n.id, "") if isinstance(n, ast.Name) else n.value for n in ast.walk(c.args[0])
                      if isinstance(n, ast.Name) or (isinstance(n, ast.Constant) and isinstance(n.value, str))]
            if c.func.attr == "executescript" or (s and SCHEMA.match(s)):
                bad.append(f"{rel}:{c.lineno}")
            elif s is None and not any(re.match(r"\s*(SELECT|WITH)\b", p, re.I) for p in pieces):
                bad.append(f"{rel}:{c.lineno} unreadable SQL")
    assert not bad, f"schema or unclear dynamic SQL outside store/: {bad}"


def test_index_writes_live_in_store():
    outside = {rel for rel, f in _files()
               if not rel.startswith("store/") and rel not in SEPARATE_DATABASES and _writes(f)}
    unlisted = outside - NOT_YET_CONVERTED
    assert not unlisted, f"write SQL outside store/ (move it into a store function): {sorted(unlisted)}"
    stale = NOT_YET_CONVERTED - outside
    assert not stale, f"converted already, remove from NOT_YET_CONVERTED: {sorted(stale)}"


@pytest.mark.parametrize("rel", sorted(CONVERTED_STORE))
def test_converted_store_writes_name_their_database(rel):
    unqualified = [f"{rel}:{n}" for n, s in _writes(ROOT / rel) if not re.search(r"\b(main|temp)\.[\w{]", s)]
    assert not unqualified, f"name main.<table> in: {unqualified}"


def test_moved_marker_makes_both_doors_refuse(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMIND_INDEX", "folders")  # a version that only knows the folder files
    marker = store_db.moved_marker()
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("moved")
    root = tmp_path / "lib"
    root.mkdir()
    with pytest.raises(store_db.IndexMoved, match="older"):
        store_db.open_library_db(root)
    with pytest.raises(store_db.IndexMoved):
        global_people.open_global_db()
    marker.unlink()
    conn = store_db.open_library_db(root)
    try:
        assert isinstance(conn, store_db.IndexConn) and conn.root == root
    finally:
        conn.close()
    gp = global_people.open_global_db()
    try:
        assert isinstance(gp, store_db.IndexConn) and gp.root is None
    finally:
        gp.close()


def test_library_index_exists_does_not_create(tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    assert not store_db.library_index_exists(root)
    assert not store_db.library_index_exists(root)  # asking twice still creates nothing
    store_db.open_library_db(root).close()
    assert store_db.library_index_exists(root)


def test_the_index_switch_is_read_in_one_place():
    named = [rel for rel, f in _files() if "MEDIAMIND_INDEX" in f.read_text(encoding="utf-8")]
    assert named == ["store/db.py"]
