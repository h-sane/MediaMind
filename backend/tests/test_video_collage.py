from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

from mediamind.core import collage, video_collage
from mediamind.core.collage import Spec

av = pytest.importorskip("av")


def _clip(path: Path, size, rgb, seconds=1.0, fps=10, sound=False) -> Path:
    width, height = size
    with av.open(str(path), "w") as out:
        video = out.add_stream("libx264", rate=fps)
        video.width, video.height, video.pix_fmt = width, height, "yuv420p"
        audio = out.add_stream("aac", rate=44100) if sound else None
        image = np.full((height, width, 3), rgb, dtype=np.uint8)
        for n in range(round(seconds * fps)):
            for packet in video.encode(av.VideoFrame.from_ndarray(image, format="rgb24")):
                out.mux(packet)
        for packet in video.encode(None):
            out.mux(packet)
        if audio is not None:
            for n in range(int(seconds * 44100 / 1024)):
                frame = av.AudioFrame.from_ndarray(np.zeros((1, 1024), np.float32), format="fltp", layout="mono")
                frame.sample_rate, frame.pts, frame.time_base = 44100, n * 1024, Fraction(1, 44100)
                for packet in audio.encode(frame):
                    out.mux(packet)
            for packet in audio.encode(None):
                out.mux(packet)
    return path


def _frames(path: Path):
    with av.open(str(path)) as con:
        return [f.to_ndarray(format="rgb24") for f in con.decode(video=0)]


def test_save_runs_as_long_as_the_longest_and_holds_the_shorter(tmp_path):
    a = _clip(tmp_path / "a.mp4", (64, 48), (200, 0, 0), seconds=1.0, fps=10, sound=True)
    b = _clip(tmp_path / "b.mp4", (49 * 2, 96), (0, 0, 200), seconds=2.0, fps=5)
    (tmp_path / "collage_001.mp4").write_bytes(b"mine")
    result = video_collage.save([a, b], Spec("row"))
    saved = Path(result["path"])
    assert saved.name == "collage_002.mp4" and (tmp_path / "collage_001.mp4").read_bytes() == b"mine"
    assert (result["width"], result["height"]) == (226, 96) and not result["problem"]
    frames = _frames(saved)
    assert len(frames) == 20  # two seconds at the faster video's 10 a second
    last = frames[-1]
    assert last[48, 20, 0] > 150 and last[48, 20, 2] < 60  # the ended one still shows its picture
    assert last[48, 180, 2] > 150 and last[48, 180, 0] < 60
    with av.open(str(saved)) as con:
        assert con.streams.audio[0].codec_context.name == "aac"
    a.unlink()  # nothing left open
    b.unlink()
    assert not list(tmp_path.glob(".collage*"))


def test_cancel_leaves_nothing(tmp_path):
    a = _clip(tmp_path / "a.mp4", (64, 48), (200, 0, 0))
    b = _clip(tmp_path / "b.mp4", (64, 48), (0, 200, 0))

    class Cancelled:
        def cancelled(self):
            return True

    assert video_collage.save([a, b], Spec(), Cancelled()) == {"cancelled": True}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.mp4", "b.mp4"]


def test_preview_draws_a_still_of_each_and_mixes_are_refused(tmp_path):
    from PIL import Image

    a = _clip(tmp_path / "a.mp4", (64, 48), (200, 0, 0))
    b = _clip(tmp_path / "b.mp4", (64, 48), (0, 200, 0))
    image = collage.render([a, b], Spec(), max_side=800)
    assert image.size == (128, 48) and image.getpixel((20, 20))[0] > 150
    picture = tmp_path / "p.jpg"
    Image.new("RGB", (10, 10), "red").save(picture)
    with pytest.raises(collage.CollageError):
        video_collage.save([a, picture], Spec())
    with pytest.raises(collage.CollageError):
        collage.save([a, b], Spec())
    assert not list(tmp_path.glob("collage_*"))


def test_broken_video_is_named(tmp_path):
    a = _clip(tmp_path / "a.mp4", (64, 48), (200, 0, 0))
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"not a video")
    with pytest.raises(collage.CollageError, match="broken.mp4"):
        video_collage.save([a, broken], Spec())
    assert not list(tmp_path.glob("*collage*"))


def test_api_saves_videos_as_a_job(tmp_path, monkeypatch):
    import time

    from fastapi.testclient import TestClient

    from mediamind.api.app import create_app

    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(tmp_path / "appdata"))
    a = _clip(tmp_path / "a.mp4", (64, 48), (200, 0, 0))
    b = _clip(tmp_path / "b.mp4", (64, 48), (0, 200, 0))
    body = {"paths": [str(a), str(b)], "layout": "column", "max_side": 0}
    with TestClient(create_app()) as client:
        r = client.post("/v1/studio/collage/preview", json={**body, "max_side": 300})
        assert r.status_code == 200
        assert client.post("/v1/studio/collage/save", json=body).status_code == 422  # not as a picture
        job = client.post("/v1/studio/collage/video", json=body).json()
        assert job["type"] == "studio-collage"
        for _ in range(200):
            job = client.get(f"/v1/jobs/{job['id']}").json()
            if job["state"] in ("succeeded", "failed", "cancelled"):
                break
            time.sleep(0.05)
    assert job["state"] == "succeeded", job["error"]
    assert Path(job["result"]["path"]).name == "collage_001.mp4"
