"""A folder that is slow to read must not hold the Suggestions page up on every visit."""

import threading
import time

from fastapi.testclient import TestClient

from mediamind.api.app import create_app
from mediamind.api.routes import suggestions


def test_slow_folder_is_waited_for_once(tmp_path, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(suggestions, "_library_part",
                        lambda lib: release.wait(30) and {"flags": [], "pending": []})
    monkeypatch.setattr(suggestions, "WAIT_SECONDS", 1.0)
    monkeypatch.setattr(suggestions, "reads_unified", lambda: False)  # a folder is read, waiting or not
    monkeypatch.setattr(suggestions, "_todo", lambda libraries: [])  # read apart, with a wait of its own
    try:
        with TestClient(create_app()) as client:
            client.post("/v1/libraries", json={"path": str(tmp_path)})
            client.get("/v1/suggestions")
            started = time.monotonic()
            body = client.get("/v1/suggestions").json()
            took = time.monotonic() - started  # the engine's own end is not part of the answer
        assert body["still_reading"] == 1
        assert took < 0.8
    finally:
        release.set()
