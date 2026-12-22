"""OpenVINO's first inference in a process must run on one thread: two at once stop Python for good
(providers/insightface_provider.py). A fake OpenVINO, so no model or GPU is needed."""

from __future__ import annotations

import sys
from types import SimpleNamespace

from mediamind.providers import insightface_provider as ip


def _fakes(monkeypatch, tmp_path):
    ran: list[tuple] = []

    class Request:
        def infer(self, feed):
            ran.append(feed[0].shape)
            return {"out": "result"}

    compiled = SimpleNamespace(output=lambda i: "out", create_infer_request=Request)

    class Core:
        available_devices = ["GPU"]
        set_property = lambda self, p: None
        get_property = lambda self, device, name: "Fake GPU"
        read_model = lambda self, file: SimpleNamespace(reshape=lambda shape: None)
        compile_model = lambda self, model, device, config: compiled

    monkeypatch.setitem(sys.modules, "openvino", SimpleNamespace(Core=Core))
    monkeypatch.delenv(ip.FACE_DEVICE_ENV, raising=False)
    monkeypatch.chdir(tmp_path)
    onnx = SimpleNamespace(get_outputs=lambda: [SimpleNamespace(name="boxes")])
    app = SimpleNamespace(models={t: SimpleNamespace(model_file="x", session=onnx) for t in ("detection", "recognition")})
    return app, ran


def test_both_models_have_run_once_before_anyone_can_use_them(monkeypatch, tmp_path):
    app, ran = _fakes(monkeypatch, tmp_path)
    assert ip._use_openvino(app, 640, tmp_path / "cache") == "GPU"
    assert ran == [(1, 3, 640, 640), (1, 3, 112, 112)]
    assert not any(app.models[t].session._failed for t in app.models)
