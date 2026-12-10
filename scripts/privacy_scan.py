"""Refuse to publish names that come from this computer.

The list of private terms is built at run time from MediaMind's own app data
(person names, and the folder and file names of every indexed file outside this
repository) plus the local, git-ignored file ``.claude/privacy-terms.txt``
(one term per line adds it, ``=Term`` adds it in that exact case, ``!term``
allows it). Nothing private is stored in
this script.

    python scripts/privacy_scan.py tree [REV]   tracked files (or those at REV)
    python scripts/privacy_scan.py history      every commit: added lines, paths, messages
    python scripts/privacy_scan.py objects      every reachable file version, commit and tag
    python scripts/privacy_scan.py push         git pre-push hook (refs on stdin)
    python scripts/privacy_scan.py message FILE git commit-msg hook
    python scripts/privacy_scan.py install      install both hooks

``tree`` and ``push`` also refuse media, database, log and archive files other
than the app's shipped assets.

Exit code 1 means something was found, 2 that the term list could not be built.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
LOCAL_TERMS = REPO / ".claude" / "privacy-terms.txt"
TARGET = Path(os.environ.get("PRIVACY_SCAN_TARGET") or REPO)  # the repository being scanned
# Third-party translations and tests, where short names are ordinary words.
UPSTREAM = re.compile(r"winui-frontend/Files/(src/Files\.App/Strings/(?!en-US/)|tests/)")
APP_DATA = Path(os.environ.get("MEDIAMIND_DATA_DIR") or Path(os.environ.get("APPDATA", "")) / "MediaMind")
WORD = re.compile(r"[^\W_]+")
BINARY = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".ttf", ".otf", ".woff", ".woff2", ".dll", ".exe", ".zip", ".msix", ".winmd", ".nupkg"}
DATA = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".bmp", ".tif", ".tiff", ".mp4", ".mov", ".mkv", ".avi", ".webm",
        ".db", ".sqlite", ".sqlite3", ".log", ".csv", ".zip", ".7z", ".rar", ".pdf", ".docx", ".xlsx"}
# The app's own artwork and the third-party files it is built from.
SHIPPED = re.compile(r"winui-frontend/Files/(\.github/assets/|tests/.*/(Data|Assets)/|src/[^/]+/Assets/)")
# Folder and file names that every computer has.
GENERIC = set("""users desktop documents downloads pictures videos music photos images media files folder
new test tests data temp backup camera screenshots screenshot assets docs src code codes app apps public
home local roaming appdata program windows system image video photo img untitled copy output input
faces person people group groups sorted unsorted other others misc archive thumbnails cache logs""".split())


def words(text: str) -> tuple[str, ...]:
    return tuple(WORD.findall(text.lower()))


def _rows(db: Path, query: str) -> list[tuple]:
    connection = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=10)
    try:
        return connection.execute(query).fetchall()
    except sqlite3.OperationalError as error:
        if "no such" in str(error):
            return []
        raise
    finally:
        connection.close()


def _path_terms(path: str, inside_repo: str) -> list[str]:
    normal = path.replace("\\", "/")
    if normal.lower().startswith(inside_repo):
        return []
    parts = [p for p in normal.split("/") if p and not p.endswith((":", "$"))]
    if not parts:
        return []
    stem = Path(parts[-1]).stem
    return parts[:-1] + ([stem] if len(stem) >= 8 else [])


def private_terms() -> dict[tuple[str, ...], str]:
    """Map of word tuples to the kind of source they came from."""
    if not (APP_DATA / "libraries.json").exists():
        raise SystemExit(f"privacy scan: no MediaMind app data at {APP_DATA}; refusing to pass unchecked")
    inside = REPO.as_posix().lower() + "/"
    names: set[str] = set()
    paths: set[str] = set()
    for library in json.loads((APP_DATA / "libraries.json").read_text(encoding="utf-8"))["libraries"]:
        paths.add(library["path"] + "/x")
    unified = APP_DATA / "index.sqlite3"  # the one index, once the app has moved to it
    for shared in (s for s in (APP_DATA / "global_people.sqlite3", unified) if s.exists()):
        names.update(r[0] for r in _rows(shared, "select name from global_persons"))
        names.update(r[0] for r in _rows(shared, "select name from example_cache"))
        paths.update(r[0] for r in _rows(shared, "select path from fingerprints"))
    for index in (*([unified] if unified.exists() else []), *APP_DATA.glob("library_index/*/index.db")):
        names.update(r[0] for r in _rows(index, "select name from persons"))
        paths.update(r[0] for r in _rows(index, "select path from files"))

    terms: dict[tuple[str, ...], str] = {}

    def add(text: str | None, kind: str) -> None:
        key = words(text or "")
        joined = "".join(key)
        if len(joined) < (4 if joined.isascii() else 2) or joined.isdigit():
            return
        if all(w in GENERIC or w.isdigit() or len(w) < 2 for w in key):
            return
        terms.setdefault(key, kind)

    for name in names:
        if name and not re.fullmatch(r"(?i)(person|unknown)[ _-]*\d*", name):
            add(name, "person")
            for part in words(name):
                if len(part) >= 4:
                    add(part, "name-part")
    for path in paths:
        for segment in _path_terms(path, inside):
            add(segment, "folder-or-file")
    add(os.environ.get("USERNAME"), "account")

    allowed: set[tuple[str, ...]] = set()
    if LOCAL_TERMS.exists():
        for line in LOCAL_TERMS.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("="):
                terms[(line,)] = "exact"
            elif line.startswith("!"):
                allowed.add(words(line[1:]))
            elif line and not line.startswith("#"):
                terms[words(line)] = "listed"
    return {k: v for k, v in terms.items() if k and k not in allowed}


class Matcher:
    def __init__(self, terms: dict[tuple[str, ...], str]) -> None:
        self.terms = terms
        self.lengths: dict[str, set[int]] = defaultdict(set)
        # Scripts written without spaces are matched as substrings.
        self.unspaced = [k for k, kind in terms.items() if kind != "exact" and not "".join(k).isascii()]
        self.exact = [(k, re.compile(rf"(?<!\w){re.escape(k[0][1:])}(?!\w)")) for k, kind in terms.items() if kind == "exact"]
        for key in terms:
            self.lengths[key[0]].add(len(key))

    def find(self, text: str) -> set[tuple[str, ...]]:
        line = words(text)
        found = {
            line[i : i + n]
            for i, first in enumerate(line)
            for n in self.lengths.get(first, ())
            if line[i : i + n] in self.terms
        }
        found.update(key for key, pattern in self.exact if pattern.search(text))
        if not text.isascii():
            low = text.lower()
            found.update(k for k in self.unspaced if " ".join(k) in low)
        return found


def git(*args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(TARGET), "-c", "core.quotepath=off", *args],
        capture_output=True, check=True,
    ).stdout.decode("utf-8", "replace")


def scan_tree(matcher: Matcher, rev: str | None = None):
    listing = git("ls-tree", "-r", "--name-only", rev) if rev else git("ls-files")
    blobs = _blobs(rev) if rev else None
    for name in listing.splitlines():
        for term in matcher.find(name):
            yield term, f"{name} (file name)"
        if Path(name).suffix.lower() in BINARY:
            continue
        if blobs is None:
            file = TARGET / name
            text = file.read_text(encoding="utf-8", errors="replace") if file.is_file() else ""
        else:
            text = blobs.get(name, "")
        for number, line in enumerate(text.splitlines(), 1):
            for term in matcher.find(line):
                yield term, f"{name}:{number}"


def _blobs(rev: str) -> dict[str, str]:
    entries = [line.split(None, 3) for line in git("ls-tree", "-r", rev).splitlines()]
    request = "".join(f"{e[2]}\n" for e in entries).encode()
    out = subprocess.run(["git", "-C", str(TARGET), "cat-file", "--batch"], input=request, capture_output=True, check=True).stdout
    result, at = {}, 0
    for entry in entries:
        end = out.index(b"\n", at)
        size = int(out[at:end].split()[2])
        result[entry[3]] = out[end + 1 : end + 1 + size].decode("utf-8", "replace")
        at = end + 2 + size
    return result


def scan_commits(matcher: Matcher, *selection: str):
    """Added lines, touched paths and messages of the selected commits."""
    log = git("log", *selection, "-p", "--diff-merges=separate", "--unified=0", "--no-color",
              "--format=%x01%h%n%B%x02")
    for block in log.split("\x01")[1:]:
        commit, _, rest = block.partition("\n")
        message, _, patch = rest.partition("\x02")
        for term in matcher.find(message):
            yield term, f"{commit} message"
        name = ""
        for line in patch.splitlines():
            if line.startswith("+++ "):
                name = line[6:]
                for term in matcher.find(name):
                    yield term, f"{commit} {name} (file name)"
            elif line.startswith("+") and Path(name).suffix.lower() not in BINARY:
                for term in matcher.find(line[1:]):
                    yield term, f"{commit} {name}"


def scan_objects(matcher: Matcher):
    """Every file version, commit and tag reachable from any ref, without relying on diffs."""
    listed = dict(line.partition(" ")[::2] for line in git("rev-list", "--objects", "--all").splitlines())
    for ref in git("for-each-ref", "--format=%(refname) %(objectname)").splitlines():
        name, oid = ref.split()
        listed.setdefault(oid, "")
        for term in matcher.find(name):
            yield term, f"ref {name}"
    out = subprocess.run(["git", "-C", str(TARGET), "cat-file", "--batch"],
                         input="".join(f"{oid}\n" for oid in listed).encode(), capture_output=True, check=True).stdout
    at = 0
    while at < len(out):
        end = out.index(b"\n", at)
        oid, kind, size = out[at:end].decode().split()
        data = out[end + 1 : end + 1 + int(size)]
        at = end + 2 + int(size)
        path = listed.get(oid, "")
        if kind == "tree":
            continue
        for term in matcher.find(path):
            yield term, f"{oid[:9]} {path} (file name)"
        if kind == "blob" and (Path(path).suffix.lower() in BINARY or b"\0" in data):
            continue
        for number, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
            for term in matcher.find(line):
                if not _upstream_word(matcher, term, path):
                    yield term, f"{oid[:9]} {path or kind}:{number}"


def _upstream_word(matcher: Matcher, term: tuple[str, ...], where: str) -> bool:
    return matcher.terms[term] in ("person", "name-part") and bool(UPSTREAM.search(where))


def data_files(names) -> int:
    """Media, databases, logs and archives are never published, whatever they are called."""
    found = sorted({n for n in names if Path(n).suffix.lower() in DATA and not SHIPPED.match(n)})
    for name in found:
        print(f"[data-file] {name}")
    return 1 if found else 0


def report(matcher: Matcher, hits, limit: int = 4) -> int:
    grouped: dict[tuple[str, ...], list[str]] = defaultdict(list)
    for term, where in hits:
        if not _upstream_word(matcher, term, where):
            grouped[term].append(where)
    for term, places in sorted(grouped.items(), key=lambda item: (matcher.terms[item[0]], item[0])):
        print(f"[{matcher.terms[term]}] {' '.join(term)}: {len(places)} hit(s)")
        for where in places[:limit]:
            print(f"    {where}")
    print(f"privacy scan: {len(grouped)} term(s), {sum(map(len, grouped.values()))} hit(s)")
    return 1 if grouped else 0


def install() -> int:
    hooks = Path(git("rev-parse", "--git-path", "hooks").strip())
    hooks = hooks if hooks.is_absolute() else REPO / hooks
    python = Path(sys.executable).as_posix()
    script = Path(__file__).resolve().as_posix()
    for hook, call in (("pre-push", "push"), ("commit-msg", 'message "$1"')):
        (hooks / hook).write_text(f'#!/bin/sh\nexec "{python}" "{script}" {call}\n', encoding="utf-8", newline="\n")
        (hooks / hook).chmod(0o755)
    print(f"installed pre-push and commit-msg in {hooks}")
    return 0


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    mode = argv[0] if argv else "tree"
    if mode == "install":
        return install()
    matcher = Matcher(private_terms())
    if mode == "tree":
        rev = argv[1] if len(argv) > 1 else None
        listing = git("ls-tree", "-r", "--name-only", rev) if rev else git("ls-files")
        return max(data_files(listing.splitlines()), report(matcher, scan_tree(matcher, rev)))
    if mode == "history":
        return report(matcher, scan_commits(matcher, "--all"))
    if mode == "objects":
        return report(matcher, scan_objects(matcher))
    if mode == "message":
        text = Path(argv[1]).read_text(encoding="utf-8", errors="replace")
        kept = "\n".join(l for l in text.splitlines() if not l.startswith("#"))
        return report(matcher, ((t, "commit message") for t in matcher.find(kept)))
    if mode == "push":
        hits, added = [], []
        for line in sys.stdin.read().splitlines():
            ref, local, _, _ = line.split()
            if set(local) == {"0"}:
                continue  # deleting a remote ref publishes nothing
            hits.extend((t, f"ref name {ref}") for t in matcher.find(ref))
            hits.extend(scan_commits(matcher, local, "--not", "--remotes"))
            added.extend(git("log", local, "--not", "--remotes", "--diff-merges=separate", "--diff-filter=AR",
                             "--name-only", "--format=").splitlines())
        return max(data_files(added), report(matcher, hits))
    raise SystemExit(__doc__)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, sqlite3.Error, subprocess.CalledProcessError, ValueError, KeyError) as error:
        print(f"privacy scan failed, nothing was checked: {error!r}", file=sys.stderr)
        sys.exit(2)
