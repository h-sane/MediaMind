"""People view layout: pins and user-made collections (design:
docs/PEOPLE_VIEW_V2_DESIGN.md).

One small JSON file in the app data dir, mirroring `core/quick_access.py`. It
stores only pointers and names — moving a person into a collection or pinning
a card never touches a file on disk (safety rule 4).

Item keys are flat strings so a person keeps their pin/collection when naming
or linking changes which cross-library identity they belong to:
  - `p:<library_id>:<local_person_id>` — one library's person (a linked identity
    has several; it matches a pin/collection if *any* of its keys is stored)
  - `f:<absolute folder path>`         — a folder card
  - `c:<collection id>`                — a collection (pin only)

Tags (family, friend, a group's name) are kept per person under `n:<name key>` for a named person,
so a tag survives renumbering and merging, or under the person's `p:` key before they have a name.
"""

from __future__ import annotations

import json
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path

from mediamind.config import people_layout_path, replace_file


MAX_TAGS = 20
MAX_TAG_LENGTH = 40


def person_key(library_id: str, local_person_id: int) -> str:
    return f"p:{library_id}:{local_person_id}"


def folder_key(abs_path: str) -> str:
    return f"f:{abs_path}"


class PeopleLayoutStore:
    def __init__(self, store_path: Path | None = None):
        self._path = store_path or people_layout_path()
        self._lock = threading.Lock()
        self._seen: tuple[int, int] | None = None  # the file as last read or written here
        self._pins: list[str] = []
        self._hidden: list[str] = []
        self._unusable: list[str] = []
        self._collections: list[dict] = []  # {"id", "name", "members": [key, ...]}
        self._not_same: list[list[str]] = []  # pairs of name keys the user said are two people
        self._tags: dict[str, list[str]] = {}  # person key -> their tags, in the user's spelling
        self._load()

    def _stamp(self) -> tuple[int, int] | None:
        try:
            found = self._path.stat()
        except OSError:
            return None
        return found.st_mtime_ns, found.st_size

    @contextmanager
    def _held(self):
        """The lock, over what is on disk now: the engine, the process that answers the pages and
        the command line each have a store on the same file."""
        with self._lock:
            if self._stamp() != self._seen:
                self._load()
            yield

    def _load(self) -> None:
        seen = self._stamp()
        if seen is None:
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            # A corrupt store must never block the app; pins can be re-added.
            return
        self._seen = seen
        self._collections = []
        self._pins = [k for k in data.get("pins", []) if isinstance(k, str)]
        self._not_same = [p for p in data.get("not_same", []) if isinstance(p, list) and len(p) == 2]
        self._hidden = [k for k in data.get("hidden", []) if isinstance(k, str)]
        self._unusable = [k for k in data.get("unusable", []) if isinstance(k, str)]
        tags = data.get("tags", {})
        self._tags = {}
        if isinstance(tags, dict):
            self._tags = {k: [t for t in v if isinstance(t, str)] for k, v in tags.items()
                          if isinstance(k, str) and isinstance(v, list)}
        for c in data.get("collections", []):
            if isinstance(c, dict) and isinstance(c.get("id"), str) and isinstance(c.get("name"), str):
                members = [m for m in c.get("members", []) if isinstance(m, str)]
                self._collections.append({"id": c["id"], "name": c["name"], "members": members})

    def _save(self) -> None:
        tmp = self._path.with_suffix(".tmp")
        payload = {"pins": self._pins, "hidden": self._hidden, "unusable": self._unusable,
                   "collections": self._collections, "not_same": self._not_same, "tags": self._tags}
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        replace_file(tmp, self._path)
        self._seen = self._stamp()

    # -- two names that are two people ---------------------------------------

    def not_same(self) -> set[frozenset[str]]:
        with self._held():
            return {frozenset(p) for p in self._not_same}

    def keep_apart(self, a: str, b: str) -> None:
        with self._held():
            pair = sorted((a, b))
            if pair not in self._not_same:
                self._not_same.append(pair)
                self._save()

    # -- tags ---------------------------------------------------------------

    def tags(self) -> dict[str, list[str]]:
        with self._held():
            return {k: list(v) for k, v in self._tags.items()}

    def set_tags(self, key: str, tags: list[str], old_keys: list[str] = ()) -> list[str]:
        """Replace one person's tags. `old_keys` are the person's other keys, whose tags this list
        replaces too (a person named since, or two names merged). Returns the tags kept: trimmed,
        each once whatever its case, at most MAX_TAGS of MAX_TAG_LENGTH characters."""
        clean: list[str] = []
        for tag in tags:
            tag = " ".join(tag.split())[:MAX_TAG_LENGTH]
            if tag and tag.casefold() not in {t.casefold() for t in clean}:
                clean.append(tag)
        clean = clean[:MAX_TAGS]
        with self._held():
            for k in old_keys:
                self._tags.pop(k, None)
            if clean:
                self._tags[key] = clean
            else:
                self._tags.pop(key, None)
            self._save()
        return clean

    # -- pins ---------------------------------------------------------------

    def pins(self) -> list[str]:
        with self._held():
            return list(self._pins)

    def pin(self, key: str) -> None:
        with self._held():
            if key not in self._pins:
                self._pins.append(key)
                self._save()

    def unpin(self, keys: list[str]) -> None:
        """Removes every given key — an identity with several member keys is
        unpinned in one call."""
        with self._held():
            kept = [k for k in self._pins if k not in set(keys)]
            if len(kept) != len(self._pins):
                self._pins = kept
                self._save()

    def reorder_pins(self, ordered: list[str]) -> None:
        """Applies a caller-supplied order; unknown keys are ignored and any
        stored pin missing from `ordered` keeps its place at the end."""
        with self._held():
            known = set(self._pins)
            head = [k for k in dict.fromkeys(ordered) if k in known]
            self._pins = head + [k for k in self._pins if k not in set(head)]
            self._save()

    # -- hidden people ------------------------------------------------------

    def hidden(self) -> list[str]:
        with self._held():
            return list(self._hidden)

    def hide(self, keys: list[str]) -> None:
        """Ignore these people everywhere in the People view (and drop their pin
        and collection place); their photos and scan data are untouched."""
        with self._held():
            gone = set(keys)
            self._hidden.extend(k for k in dict.fromkeys(keys) if k not in self._hidden)
            self._pins = [k for k in self._pins if k not in gone]
            for c in self._collections:
                c["members"] = [m for m in c["members"] if m not in gone]
            self._save()

    def unhide(self, keys: list[str]) -> None:
        with self._held():
            gone = set(keys)
            self._hidden = [k for k in self._hidden if k not in gone]
            self._save()

    # -- unusable persons ---------------------------------------------------

    def unusable(self) -> set[str]:
        with self._held():
            return set(self._unusable)

    def mark_unusable(self, key: str) -> None:
        """A "person" none of whose faces can be cropped is a recognition mistake,
        not a person: it is left out of the People view for good (and is not
        offered for restore). A rescan gives real people new ids, so this never
        hides one."""
        with self._held():
            if key not in self._unusable:
                self._unusable.append(key)
                self._pins = [k for k in self._pins if k != key]
                self._save()

    # -- collections --------------------------------------------------------

    def collections(self) -> list[dict]:
        with self._held():
            return [{**c, "members": list(c["members"])} for c in self._collections]

    def create_collection(self, name: str) -> dict:
        with self._held():
            c = {"id": uuid.uuid4().hex[:12], "name": name.strip(), "members": []}
            self._collections.append(c)
            self._save()
            return {**c, "members": []}

    def rename_collection(self, collection_id: str, name: str) -> bool:
        with self._held():
            c = self._find(collection_id)
            if c is None:
                return False
            c["name"] = name.strip()
            self._save()
            return True

    def delete_collection(self, collection_id: str) -> bool:
        """Members return to their automatic place; also drops a pin on it."""
        with self._held():
            c = self._find(collection_id)
            if c is None:
                return False
            self._collections.remove(c)
            self._pins = [k for k in self._pins if k != f"c:{collection_id}"]
            self._save()
            return True

    def add_members(self, collection_id: str, keys: list[str]) -> bool:
        """A key lives in at most one collection: adding it here removes it
        from any other (a drag moves, it does not copy)."""
        with self._held():
            c = self._find(collection_id)
            if c is None:
                return False
            moving = set(keys)
            for other in self._collections:
                other["members"] = [m for m in other["members"] if m not in moving]
            c["members"].extend(k for k in dict.fromkeys(keys))
            self._save()
            return True

    def remove_members(self, keys: list[str]) -> None:
        with self._held():
            gone = set(keys)
            for c in self._collections:
                c["members"] = [m for m in c["members"] if m not in gone]
            self._save()

    def _find(self, collection_id: str) -> dict | None:
        return next((c for c in self._collections if c["id"] == collection_id), None)
