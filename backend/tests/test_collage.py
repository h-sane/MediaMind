from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from mediamind.api.app import create_app
from mediamind.core import collage
from mediamind.core.collage import Spec, plan


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    with TestClient(create_app()) as c:
        yield c


def _pic(path: Path, size, colour) -> Path:
    Image.new("RGB", size, colour).save(path)
    return path


def test_row_keeps_every_picture_whole_at_one_height():
    w, h, places = plan([(400, 300), (300, 600)], Spec("row"))
    assert (w, h) == (800 + 300, 600)  # 400x300 scaled to 600 high is 800 wide
    assert [(p.x, p.w, p.h, p.crop) for p in places] == [(0, 800, 600, False), (800, 300, 600, False)]


def test_border_goes_around_and_between():
    w, h, places = plan([(100, 100), (100, 100)], Spec("row", border=10))
    assert (w, h) == (230, 120)
    assert [p.x for p in places] == [10, 120]


def test_column_and_grid():
    w, h, _ = plan([(200, 100), (100, 100)], Spec("column"))
    assert (w, h) == (200, 300)
    w, h, places = plan([(100, 100)] * 3, Spec("grid"))
    assert (w, h) == (200, 200)
    assert places[2].x == 50  # the short last row is centred
    _, _, whole = plan([(200, 100), (100, 100), (100, 100)], Spec("grid", columns=3, fill=False))
    assert whole[0].h == 50 and not whole[0].crop  # shown whole inside its square cell


def test_bad_requests():
    with pytest.raises(collage.CollageError):
        plan([], Spec())
    with pytest.raises(collage.CollageError):
        plan([(1, 1)], Spec("spiral"))


def test_save_never_replaces_a_file(tmp_path):
    a = _pic(tmp_path / "a.jpg", (400, 300), "red")
    b = _pic(tmp_path / "b.png", (300, 600), "blue")
    (tmp_path / "collage_001.jpg").write_bytes(b"mine")
    saved = collage.save([a, b], Spec("row", border=2, background="#000000"))
    assert saved.name == "collage_002.jpg"
    assert (tmp_path / "collage_001.jpg").read_bytes() == b"mine"
    with Image.open(saved) as im:
        assert im.size == (1136, 624)  # 600 high plus a 12 px border each side; 800 + 300 wide plus three borders
        assert max(im.getpixel((5, 5))) < 30  # the black border (JPEG is lossy)
    assert collage.save([a, b], Spec()).name == "collage_003.jpg"
    a.unlink()  # the originals can be removed right after (no file left open on Windows)
    b.unlink()


def test_unreadable_picture_is_named(tmp_path):
    a = _pic(tmp_path / "a.jpg", (10, 10), "red")
    broken = tmp_path / "broken.jpg"
    broken.write_bytes(b"not a picture")
    with pytest.raises(collage.CollageError, match="broken.jpg"):
        collage.save([a, broken], Spec())
    assert not list(tmp_path.glob("collage_*"))


def test_preview_is_small(tmp_path):
    a = _pic(tmp_path / "a.jpg", (4000, 3000), "red")
    b = _pic(tmp_path / "b.jpg", (3000, 3000), "blue")
    assert max(collage.render([a, b], Spec(), max_side=800).size) == 800


def test_api_preview_and_save(client, tmp_path):
    a = _pic(tmp_path / "a.jpg", (400, 300), "red")
    b = _pic(tmp_path / "b.jpg", (300, 600), "blue")
    body = {"paths": [str(a), str(b)], "layout": "grid", "border": 1}
    r = client.post("/v1/studio/collage/preview", json={**body, "max_side": 300})
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    r = client.post("/v1/studio/collage/save", json=body)
    assert r.status_code == 200 and Path(r.json()["path"]).name == "collage_001.jpg"
    r = client.post("/v1/studio/collage/save", json={**body, "paths": [str(a), str(tmp_path / "gone.jpg")]})
    assert r.status_code == 404
