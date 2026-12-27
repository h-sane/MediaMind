"""How fast is the engine outside Who's who? (docs/ENGINE_SPEED.md)

Times, on invented pictures in a throwaway app-data folder: starting the engine process until it
answers, listing a big folder, searching it, thumbnails (first and kept), a duplicate check (first
and again), and new files taken in by a watched folder. No real files and no real names. Run:

    python backend/scripts/bench_engine.py                      # about a minute
    python backend/scripts/bench_engine.py --json before.json

The app's own share (drawing the grid, scrolling) is not in here: that needs the WinUI app on
Windows. Who's who and Sort people: bench_whos_who.py. The People page: bench_people_hub.py.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image


def _pictures(folder: Path, count: int, seed: int, size: int = 640) -> list[Path]:
    """Distinct pictures that look nothing alike to the perceptual hash; one in 20 is a copy."""
    folder.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    out: list[Path] = []
    for i in range(count):
        path = folder / f"IMG_{seed:02d}_{i:05d}.jpg"
        if i % 20 == 19:
            shutil.copy(out[-1], path)
        else:
            blocks = rng.integers(0, 255, (16, 16, 3), dtype=np.uint8)
            Image.fromarray(blocks).resize((size, size * 3 // 4), Image.BICUBIC).save(path, quality=85)
        # A file changed in the last minutes is looked through for an unfinished download first
        # (core/downloading.py); a library's pictures are older than that.
        os.utime(path, (1_600_000_000 + i, 1_600_000_000 + i))
        out.append(path)
    return out


def _start_engine(env: dict) -> float:
    """Seconds from starting the process to its first answer, as the app waits for it."""
    began = time.perf_counter()
    process = subprocess.Popen([sys.executable, "-m", "mediamind"], env=env, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, text=True)
    try:
        port = None
        for line in process.stdout:
            if line.startswith("MEDIAMIND_PORT="):
                port = int(line.strip().split("=")[1])
                break
        if port is None:
            raise RuntimeError("the engine ended without giving its port")
        ask = urllib.request.Request(f"http://127.0.0.1:{port}/v1/libraries",
                                     headers={"X-MediaMind-Token": env["MEDIAMIND_TOKEN"]})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        while True:
            try:
                opener.open(ask, timeout=5).read()
                return time.perf_counter() - began
            except OSError:
                if time.perf_counter() - began > 30:
                    raise
                time.sleep(0.01)
    finally:
        process.terminate()
        process.wait(20)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--pictures", type=int, default=1500, help="pictures for the duplicate check and thumbnails")
    ap.add_argument("--listed", type=int, default=20000, help="files in the folder that is listed and searched")
    ap.add_argument("--arrivals", type=int, default=60, help="new files a watched folder takes in")
    ap.add_argument("--json", default=None, help="write the numbers here")
    args = ap.parse_args()

    work = Path(tempfile.mkdtemp(prefix="mm-engine-"))
    os.environ["MEDIAMIND_DATA_DIR"] = str(work / "appdata")
    os.environ["MEDIAMIND_INDEX"] = "unified"
    results: list[tuple[str, float]] = []

    def timed(label: str, fn, repeat: int = 1):
        times = []
        for _ in range(repeat):
            t = time.perf_counter()
            out = fn()
            times.append(time.perf_counter() - t)
        results.append((label, statistics.median(times) * 1000))
        return out

    from fastapi.testclient import TestClient

    from mediamind.api.app import create_app

    try:
        media = work / "media"
        pictures = _pictures(media, args.pictures, 1)
        listed = work / "listed"
        listed.mkdir()
        for i in range(args.listed):
            (listed / f"holiday {i:05d}.jpg").touch()

        with TestClient(create_app()) as client:
            client.app.state.watcher.stop()  # new files are handed over below, without its 2 s wait

            def get(url, **params):
                r = client.get(url, params=params)
                if r.status_code >= 400:
                    raise RuntimeError(f"{url}: {r.status_code} {r.text[:200]}")
                return r

            timed(f"list a folder of {args.listed:,} files", lambda: get("/v1/fs/list", path=str(listed)), 5)
            timed(f"search {args.listed:,} files", lambda: get("/v1/fs/search", path=str(listed), query="19999"), 5)

            lib = client.post("/v1/libraries", json={"path": str(media)}).json()["id"]

            def check():
                job = client.post(f"/v1/libraries/{lib}/scans", json={"type": "dedupe"}).json()
                while True:
                    now = client.get(f"/v1/libraries/{lib}/scans/{job['id']}").json()
                    if now["state"] not in ("queued", "running"):
                        if now["state"] != "succeeded":
                            raise RuntimeError(now)
                        return
                    time.sleep(0.05)

            timed(f"duplicate check, {args.pictures:,} new pictures", check)
            timed("duplicate check again, nothing changed", check, 3)
            timed("open Duplicates", lambda: get(f"/v1/libraries/{lib}/duplicates"), 5)

            shown = [p for i, p in enumerate(pictures) if i % 20 != 19][:300]
            for label in ("first", "kept"):
                timed(f"300 thumbnails, {label}", lambda: [get("/v1/fs/thumbnail", path=str(p)) for p in shown])

            client.put("/v1/libraries/watch", json={"path": str(media), "watched": True}).raise_for_status()
            worker = client.app.state.ingest_worker
            batch = _pictures(media / "new", args.arrivals, 2)
            timed(f"watched folder takes in {args.arrivals} files",
                  lambda: worker._process_batch(lib, [str(p) for p in batch]))
            one = _pictures(media / "one", 1, 3)
            timed("watched folder takes in 1 file", lambda: worker._process_batch(lib, [str(one[0])]))

        env = {**os.environ, "MEDIAMIND_TOKEN": "bench"}
        timed("start the engine", lambda: _start_engine(env), 3)
    finally:
        shutil.rmtree(work, ignore_errors=True)

    print(f"\n{'what':48} {'ms':>9}")
    for label, ms in results:
        print(f"{label:48} {ms:9.1f}")
    if args.json:
        Path(args.json).write_text(json.dumps(results, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
