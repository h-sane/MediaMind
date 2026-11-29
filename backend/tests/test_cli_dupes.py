import json
import shutil
from pathlib import Path

import numpy as np
from PIL import Image

from mediamind.cli import main


def _photo(path: Path, seed: int, brightness: int = 0) -> None:
    rng = np.random.default_rng(seed)
    pixels = rng.integers(0, 200, (64, 64, 3), dtype=np.uint8) + brightness
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(pixels).save(path, quality=95)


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
    plan = tmp_path / "plan.json"

    assert main(["dupes", "scan", str(root), "--plan", str(plan), "--json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["exact_copies_to_remove"] == 3

    # A copy edited after the scan must be skipped, not moved.
    edited = root / "c" / "dog copy.jpg"
    edited.write_bytes(edited.read_bytes() + b"\0")
    data = json.loads(plan.read_text(encoding="utf-8"))
    dog_copy_marked = any(
        f["remove_as_copy_of"] and Path(f["path"]).name == "dog copy.jpg"
        for g in data["groups"] for f in g["files"]
    )
    before = sorted(p.relative_to(root) for p in root.rglob("*.jpg"))

    assert main(["dupes", "apply", str(plan), "--json"]) == 0  # dry run
    capsys.readouterr()
    assert sorted(p.relative_to(root) for p in root.rglob("*.jpg")) == before

    assert main(["dupes", "apply", str(plan), "--yes", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["count_check"] == "ok"
    assert result["moved"] == 2 and result["skipped_changed"] == 1
    left = {p.name for p in root.rglob("*.jpg") if ".mediamind" not in p.parts}
    assert {"beach_brighter.jpg", "alone.jpg", "dog.jpg", "dog copy.jpg"} <= left
    assert len([n for n in left if n.startswith("beach") and n != "beach_brighter.jpg"]) == 1

    assert main(["dupes", "undo", result["manifest"], "--yes", "--json"]) == 0
    capsys.readouterr()
    assert sorted(p.relative_to(root) for p in root.rglob("*.jpg") if ".mediamind" not in p.parts) == before
