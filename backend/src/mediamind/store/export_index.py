"""A readable copy of what the user told MediaMind, from the one index. People are given by name
and number, files by path where the index knows one."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path


def export(conn: sqlite3.Connection) -> dict:
    def rows(sql: str) -> list[dict]:
        return [dict(r) for r in conn.execute(sql)]

    paths: dict[str, list[str]] = {}
    for r in conn.execute("SELECT content_hash, path FROM files WHERE content_hash IS NOT NULL ORDER BY path"):
        paths.setdefault(r["content_hash"], []).append(r["path"])

    def answers(table: str) -> list[dict]:
        out = rows(f"SELECT * FROM {table} ORDER BY content_hash, frame_no, bbox_x1, bbox_y1" if table != "rejected_person_files"
                   else f"SELECT * FROM {table} ORDER BY content_hash")
        for row in out:
            row.pop("id", None)
            row["files"] = paths.get(row["content_hash"], [])
            if "person_id" in row:
                row["person"] = names.get(row["person_id"])
        return out

    people = rows("SELECT id, COALESCE(name, auto_label) AS name, name IS NOT NULL AS named FROM persons ORDER BY id")
    names = {p["id"]: p["name"] for p in people}
    tags = rows("SELECT path, person_id, tagged_at FROM manual_tags ORDER BY path, person_id")
    for tag in tags:
        tag["person"] = names.get(tag["person_id"])
    return {"people": people, "names": answers("face_assignments"), "not_this_person": answers("rejected_matches"),
            "not_a_face": answers("rejected_face_regions"), "not_in_this_file": answers("rejected_person_files"),
            "tags": tags, "kept_without_a_face": rows("SELECT path, kept_at FROM no_face_kept ORDER BY path")}


def write(conn: sqlite3.Connection, destination: Path) -> dict:
    """Never overwrites. Returns how many of each were written."""
    data = export(conn)
    with destination.open("x", encoding="utf-8") as out:
        json.dump(data, out, ensure_ascii=False, indent=2)
    return {key: len(value) for key, value in data.items()}
