import json
import shutil
from pathlib import Path

import numpy as np
from PIL import Image

from mediamind.cli import main
from mediamind.core.libraries import LibraryRegistry
from mediamind.store.db import open_library_db
from mediamind.store.duplicates import load_scan


def _photo(path: Path, seed: int, brightness: int = 0) -> None:
    rng = np.random.default_rng(seed)
    pixels = rng.integers(0, 200, (64, 64, 3), dtype=np.uint8) + brightness
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(pixels).save(path, quality=95)


def _media(root: Path) -> list[Path]:
    return sorted(p.relative_to(root) for p in root.rglob("*.jpg") if ".mediamind" not in p.parts)


def test_scan_apply_undo(tmp_path, capsys):
    root = tmp_path / "media"
    _photo(root / "a" / "beach.jpg", 1)
    (root / "b").mkdir()
    shutil.copy2(root / "a" / "beach.jpg", root / "b" / "beach copy.jpg")
    shutil.copy2(root / "a" / "beach.jpg", root / "b" / "beach again.jpg")
    _photo(root / "a" / "beach_brighter.jpg", 1, brightness=20)  # look-alike, not identical
    _photo(root / "c" / "dog.jpg", 2)
    shutil.copy2(root / "c" / "dog.jpg", root / "c" / "dog copy.jpg")
    _photo(root / "c" / "alone.jpg", 3)

    assert main(["dupes", "scan", str(root), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["exact_copies_to_remove"] == 3
    # The scan is the app's: the folder is a library and its results are stored for the app.
    lib = LibraryRegistry().find(root.resolve())
    assert lib is not None
    conn = open_library_db(Path(lib.path))
    assert load_scan(conn) is not None
    conn.close()

    # Editing either dog file after the scan must make the pair skipped, not moved.
    edited = root / "c" / "dog copy.jpg"
    edited.write_bytes(edited.read_bytes() + b"\0")
    before = _media(root)

    assert main(["dupes", "apply", str(root), "--json"]) == 0  # dry run
    capsys.readouterr()
    assert _media(root) == before

    assert main(["dupes", "apply", str(root), "--yes", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["count_check"] == "ok"
    assert result["moved"] == 2 and result["skipped_changed"] == 1
    left = {p.name for p in _media(root)}
    assert {"beach_brighter.jpg", "alone.jpg", "dog.jpg", "dog copy.jpg"} <= left
    assert len([n for n in left if n.startswith("beach") and n != "beach_brighter.jpg"]) == 1

    # Moved copies no longer show in the app's list.
    conn = open_library_db(Path(lib.path))
    trashed = [m for g in load_scan(conn).groups for m in g.files if m.resolution == "trashed"]
    conn.close()
    assert len(trashed) == 2

    assert main(["dupes", "undo", result["manifest"], "--yes", "--json"]) == 0
    capsys.readouterr()
    assert _media(root) == before


def test_registry_sees_changes_from_another_process(tmp_path):
    app, cli = LibraryRegistry(), LibraryRegistry()  # two processes sharing libraries.json
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    cli.add(tmp_path / "a")
    assert app.find((tmp_path / "a").resolve()) is not None
    app.add(tmp_path / "b")  # the app's save must keep the CLI's library
    assert {Path(lib.path).name for lib in LibraryRegistry().list()} == {"a", "b"}


def test_delete_whole_group(tmp_path, capsys):
    root = tmp_path / "media"
    _photo(root / "a" / "cat.jpg", 5)
    (root / "b").mkdir()
    shutil.copy2(root / "a" / "cat.jpg", root / "b" / "cat.jpg")
    _photo(root / "a" / "tree.jpg", 6)
    shutil.copy2(root / "a" / "tree.jpg", root / "a" / "tree copy.jpg")
    assert main(["dupes", "scan", str(root)]) == 0
    capsys.readouterr()
    assert main(["dupes", "groups", str(root), "--json"]) == 0
    groups = json.loads(capsys.readouterr().out)
    cat = next(g["group"] for g in groups if any(f["path"].endswith("cat.jpg") for f in g["files"]))

    assert main(["dupes", "delete", str(root), "--group", str(cat), "--json"]) == 0  # dry run
    assert json.loads(capsys.readouterr().out)["to_move"] == 2
    assert len(_media(root)) == 4

    assert main(["dupes", "delete", str(root), "--group", str(cat), "--yes", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["moved"] == 2 and result["count_check"] == "ok"
    assert {p.name for p in _media(root)} == {"tree.jpg", "tree copy.jpg"}  # both cats gone, other group untouched

    assert main(["dupes", "delete", str(root), "--group", "99999"]) == 2  # unknown group
    assert main(["dupes", "undo", result["manifest"], "--yes"]) == 0
    assert len(_media(root)) == 4
