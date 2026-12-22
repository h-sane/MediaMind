"""A copy that arrives in a watched folder is recorded before the face model answers."""

from __future__ import annotations

import shutil
import threading

from mediamind.core import ingest
from mediamind.store import global_people as gp_store
from mediamind.store.db import open_library_db

from test_watch_flow import RED, _picture, _source_scanned_once, client  # noqa: F401


def test_a_copy_is_shown_while_faces_are_still_being_looked_for(client, tmp_path, monkeypatch) -> None:  # noqa: F811
    src, lib_id = _source_scanned_once(client, tmp_path)
    original = _picture(src / "fresh.png", RED, 900)
    client.app.state.ingest_worker._process_batch(lib_id, [str(original)])
    copy = src / "fresh again.png"
    shutil.copy(original, copy)
    looking, release = threading.Event(), threading.Event()
    real = ingest._match_faces_to_existing_persons

    def held(*args):
        looking.set()
        release.wait(30)
        return real(*args)

    monkeypatch.setattr(ingest, "_match_faces_to_existing_persons", held)
    batch = threading.Thread(target=client.app.state.ingest_worker._process_batch, args=(lib_id, [str(copy)]))
    batch.start()
    try:
        assert looking.wait(30)
        gp = gp_store.open_global_db()
        try:
            assert gp.execute("SELECT COUNT(*) FROM arrival_copies WHERE path = ?", (str(copy),)).fetchone()[0] == 1
        finally:
            gp.close()
        conn = open_library_db(src)
        try:
            assert conn.execute("SELECT 1 FROM duplicate_members WHERE path = ?", (copy.name,)).fetchone()
        finally:
            conn.close()
    finally:
        release.set()
        batch.join(60)
    job = [j for j in client.app.state.job_manager._jobs.values() if j.type == "arrivals"][-1]
    assert job.state == "succeeded", job.error
    assert (job.result["copies"], job.result["duplicates"], len(job.result["exact_copies"])) == (1, 1, 1)
