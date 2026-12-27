"""One invented person with files on a local drive and on a network share, and open questions, for
checking deletes and answers in "MediaMind (test Delete)" by eye.

Run by name (pytest does not collect it): python -m pytest tests/seed_delete_check.py
Then scripts/test-app.ps1 -Name Delete. Writes only under %USERPROFILE%/MediaMind-TestDelete."""

from __future__ import annotations

import json
import shutil
import subprocess
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.core.faces import teach
from mediamind.store.db import moved_marker, open_library_db

from conftest import insert
from test_arrivals import P, _face, _index, _pm
from test_person_page import AXES, NETTLE, Band, _like


def test_seed(tmp_path, monkeypatch):
    base = Path.home() / "MediaMind-TestDelete"
    monkeypatch.setenv("MEDIAMIND_DATA_DIR", str(base / "data"))
    monkeypatch.setenv("MEDIAMIND_INDEX", "unified")
    # The machine's own share of the same disk: a network path, so without a Recycle Bin.
    share = Path(f"//localhost/{base.drive[0]}$") / base.relative_to(base.anchor) / "share"
    with TestClient(create_app(provider_manager=_pm(tmp_path))) as client:
        for n, root in enumerate((base / "local", share)):
            band = Band(client, root)
            with closing(open_library_db(root)) as conn:
                for i in range(6):
                    band.add(conn, f"Nettle/f{n}{i}.png", 100 * n + i, (_like(NETTLE, 0.8, 5 + i), "Nettle"))
                # A video that plays while it is deleted.
                clip = root / "Nettle" / f"clip{n}.mp4"
                subprocess.run([shutil.which("ffmpeg"), "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=15:duration={6 + n}",
                                "-pix_fmt", "yuv420p", str(clip)], check=True, timeout=60)
                teach.add_examples(conn, [_face(conn, _index(conn, root, clip, kind="video"), _like(NETTLE, 0.8, 60 + n))], name="Nettle")
                nettle = conn.execute("SELECT id FROM persons WHERE name = 'Nettle'").fetchone()[0]
                for i in range(4):
                    band.add(conn, f"inbox/ask{n}{i}.png", 100 * n + 50 + i, (_like(NETTLE, 0.45, 20 + 10 * n + i), None), (AXES[45 + 5 * n + i], None))
                    insert(conn, "INSERT INTO pending_matches (face_id, person_id, confidence) VALUES (?, ?, 0.45)",
                           (band.faces[f"inbox/ask{n}{i}.png", 0], nettle))
                insert(conn, "INSERT INTO scans (id, type, state, params, started_at, finished_at) "
                             "VALUES (?, 'faces', 'succeeded', ?, 0, 1)", (f"seed-{n}", json.dumps({"provider_id": P})))
                conn.commit()
            band.homes(Nettle="Nettle")
        # The app opens the one index only once this marker is there.
        moved_marker().parent.mkdir(parents=True, exist_ok=True)
        moved_marker().write_text("seed")
