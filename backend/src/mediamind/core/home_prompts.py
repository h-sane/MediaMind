"""Named people who arrive in a watched folder but have no home folder yet: Suggestions asks
the user to choose one, so their next pictures can be filed there. Keyed by name, because a
person is one set across every folder."""

from __future__ import annotations

import sqlite3
import time

from mediamind.core.faces.teach import name_key
from mediamind.core.placement import NamedFile


def dismissed(gp: sqlite3.Connection) -> set[str]:
    return {r["name_key"] for r in gp.execute("SELECT name_key FROM home_prompt_dismissed")}


def dismiss(gp: sqlite3.Connection, name: str) -> None:
    gp.execute("INSERT OR IGNORE INTO home_prompt_dismissed (name_key, created_at) VALUES (?, ?)",
               (name_key(name), time.time()))
    gp.commit()


def without_home(files: list[NamedFile], primaries: dict[str, str], skip: set[str]) -> dict[str, tuple[str, int]]:
    """name key -> (display name, pictures) for every named person in `files` who has no home
    folder and whose prompt the user has not turned down."""
    out: dict[str, tuple[str, int]] = {}
    for f in files:
        for key, name in f.names.items():
            if key in primaries or key in skip:
                continue
            out[key] = (name, out.get(key, (name, 0))[1] + 1)
    return out


if __name__ == "__main__":
    from pathlib import Path

    nf = lambda i, *names: NamedFile("L", Path("."), i, f"{i}.jpg", {name_key(n): n for n in names})
    got = without_home([nf(1, "Robin Vale"), nf(2, "Robin Vale", "Rowan"), nf(3, "Zac")],
                       {"rowan": "C:/Rowan"}, {"zac"})
    assert got == {"robin vale": ("Robin Vale", 2)}, got
    print("ok")
