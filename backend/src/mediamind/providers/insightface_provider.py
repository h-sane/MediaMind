"""InsightFace provider — the V0 engine behind the FaceProvider interface.

Wraps `FaceAnalysis` (detection + recognition modules) for any InsightFace
model pack (buffalo_sc/m/l, antelopev2, ...). The default `buffalo_l` pack
pairs SCRFD-10G detection with ArcFace ResNet-50 recognition trained on
WebFace600K; antelopev2 uses ResNet-100 trained on Glint360K. NOTE: all
InsightFace model-zoo weights are licensed for non-commercial research use
only — the provider catalog must surface this before download.

Requires the `faces` extra (insightface + onnxruntime).
"""

from __future__ import annotations

import copy
import logging
import os
import threading
import time
from pathlib import Path

import numpy as np

from mediamind.providers.base import DetectedFace

logger = logging.getLogger("mediamind.providers.insightface")


def load_what_stops_the_engine() -> None:
    """One file the face library needs (ml_dtypes, for onnx) holds Python's lock from start to end
    while Windows loads it: 0.6 s with nothing beside it, 4 to 8 s beside a scan and other busy
    programs, and nothing in the engine answers meanwhile (2026-12-27). So the engine loads it on its
    own a few seconds after it starts, not in the middle of the first look for faces. The rest of the face
    library stops nobody and is left until it is needed."""
    started = time.monotonic()
    try:
        import ml_dtypes  # noqa: F401
    except ImportError:
        return
    logger.info("Loaded the part of the face library that stops the engine, in %.2f s", time.monotonic() - started)


def _scan_thread_budget() -> int:
    """How many CPU threads a scan may use, leaving headroom so the single
    backend process can still serve browsing/thumbnail requests for the app's
    other tabs while a scan runs. Reserve `MEDIAMIND_SCAN_RESERVED_CORES`
    (default 2) logical cores; never drop below 1."""
    reserved = int(os.environ.get("MEDIAMIND_SCAN_RESERVED_CORES", "2"))
    return max(1, (os.cpu_count() or 4) - reserved)


def _apply_cpu_budget() -> None:
    """Cap the two things a face scan otherwise lets run wild across every
    core — ONNX Runtime inference and OpenCV image decoding — so a scan can't
    starve the request-serving threads in the same process. Idempotent and
    fully defensive: any failure here must never stop a scan from running.

    ONNX Runtime defaults `intra_op_num_threads` to 0 (= all cores) and
    InsightFace exposes no way to pass SessionOptions, so we inject a
    thread-capped SessionOptions into the one place it builds sessions."""
    n = _scan_thread_budget()
    try:
        import cv2

        cv2.setNumThreads(n)
    except Exception:
        pass
    try:
        import onnxruntime as ort
        from insightface.model_zoo import model_zoo as mz

        if getattr(mz.PickableInferenceSession, "_mm_thread_capped", False):
            return
        orig_init = mz.PickableInferenceSession.__init__

        def _capped_init(self, model_path, **kwargs):
            if "sess_options" not in kwargs:
                so = ort.SessionOptions()
                so.intra_op_num_threads = n
                so.inter_op_num_threads = n
                kwargs["sess_options"] = so
            orig_init(self, model_path, **kwargs)

        mz.PickableInferenceSession.__init__ = _capped_init
        mz.PickableInferenceSession._mm_thread_capped = True
        logger.info("Face-scan CPU budget: %d threads (of %d cores)", n, os.cpu_count() or 0)
    except Exception as exc:
        logger.warning("Could not cap ONNX Runtime threads (scan may use all cores): %s", exc)


# Where face inference runs: "auto" (Intel GPU through OpenVINO, else OpenVINO on the CPU,
# else ONNX Runtime), or "gpu", "cpu" (OpenVINO) or "onnx" to pin one. OpenVINO runs at full
# FP32 precision, so faces and embeddings match ONNX Runtime's (cosine 1.0000 measured).
FACE_DEVICE_ENV = "MEDIAMIND_FACE_DEVICE"


# The closer look (get_faces_hard). Measured on files the usual pass found nothing in: faces of
# 23-44 px scored 0.79-0.90, and large ones scored 0.3-0.5 at the usual grid and 0.6-0.7 at 1280.
HARD_THRESHOLD = 0.3
HARD_DET_SIZE = 1280
HARD_MIN_FACE = 20
SMALL_FACE = 40
SMALL_FACE_MIN_SCORE = 0.6


def _overlap(a: np.ndarray, b: np.ndarray) -> float:
    """Intersection over union of two boxes (x1, y1, x2, y2)."""
    iw, ih = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    if iw <= 0 or ih <= 0:
        return 0.0
    inter = iw * ih
    return float(inter / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter))


class _OpenVinoSession:
    """Stands in for an ONNX Runtime session inside InsightFace's models: the same run() call
    with OpenVINO underneath. An input of another shape than it was compiled for, and any
    OpenVINO failure, goes to the original session, so a GPU fault never costs a file."""

    def __init__(self, compiled, fallback, shape: tuple[int, ...], label: str):
        self._compiled = compiled
        self._fallback = fallback
        self._shape = shape
        self._label = label
        # OpenVINO may rename output tensors; the outputs keep the ONNX graph's order.
        self._outputs = {o.name: compiled.output(i) for i, o in enumerate(fallback.get_outputs())}
        self._local = threading.local()
        self._failed = False

    def run(self, output_names, feed):
        (blob,) = feed.values()
        if self._failed or tuple(blob.shape) != self._shape:
            return self._fallback.run(output_names, feed)
        try:
            request = getattr(self._local, "request", None)
            if request is None:  # one request per thread: requests are not shared across threads
                request = self._local.request = self._compiled.create_infer_request()
            result = request.infer({0: blob})
            return [result[self._outputs[name]] for name in output_names]
        except Exception:
            logger.exception("OpenVINO %s inference failed; using ONNX Runtime from now on", self._label)
            self._failed = True
            return self._fallback.run(output_names, feed)

    def __getattr__(self, name):
        return getattr(self._fallback, name)


# One model gets ready at a time, its first inference included (see _use_openvino).
_getting_ready = threading.Lock()


def _use_openvino(app, det_size: int, cache_dir: Path) -> str | None:
    """Move detection and recognition onto OpenVINO (Intel GPU first). Returns the device used,
    or None when ONNX Runtime stays (OpenVINO missing, pinned off, or failing to compile)."""
    choice = os.environ.get(FACE_DEVICE_ENV, "auto").strip().lower()
    if choice == "onnx":
        return None
    try:
        import openvino as ov
    except Exception:
        logger.info("Face inference: OpenVINO not installed; using ONNX Runtime on the CPU")
        return None
    try:
        core = ov.Core()
        cache_dir.mkdir(parents=True, exist_ok=True)
        core.set_property({"CACHE_DIR": str(cache_dir)})  # first GPU compile ~15 s, later ~1 s
        devices = core.available_devices
        wanted = {"gpu": ["GPU"], "cpu": ["CPU"]}.get(choice, ["GPU", "CPU"])
        device = next((d for d in wanted if d in devices), None)
        if device is None:
            logger.info("Face inference: no OpenVINO device among %s; using ONNX Runtime", devices)
            return None
        config = {"INFERENCE_PRECISION_HINT": "f32"}
        if device == "CPU":
            config["INFERENCE_NUM_THREADS"] = _scan_thread_budget()
        started = time.monotonic()
        # Intel's GPU compiler can drop a diagnostic kernel.errors.txt into the working folder
        # while compiling; remove it only if it was not there before.
        driver_note = Path.cwd() / "kernel.errors.txt"
        note_existed = driver_note.exists()
        swaps = (("detection", (1, 3, det_size, det_size)), ("recognition", (1, 3, 112, 112)))
        sessions = {}
        for task, shape in swaps:
            model = app.models[task]
            ov_model = core.read_model(model.model_file)
            ov_model.reshape(list(shape))
            compiled = core.compile_model(ov_model, device, config)
            sessions[task] = _OpenVinoSession(compiled, model.session, shape, task)
        # OpenVINO checks NumPy's version once, inside the first inference of the process. Two threads
        # in there together wait for each other for good while holding Python's lock, which stops the
        # whole engine (4 of 9 cold starts, 2026-12-22). So the first one runs here, alone.
        for (task, shape), session in zip(swaps, sessions.values()):
            session.run([o.name for o in session.get_outputs()], {task: np.zeros(shape, np.float32)})
        for task, session in sessions.items():
            app.models[task].session = session
        if not note_existed:
            driver_note.unlink(missing_ok=True)
        logger.info("Face inference: OpenVINO on %s (%s), ready in %.1fs",
                    device, core.get_property(device, "FULL_DEVICE_NAME"), time.monotonic() - started)
        return device
    except Exception:
        logger.exception("Face inference: OpenVINO setup failed; using ONNX Runtime on the CPU")
        return None


class InsightFaceProvider:
    def __init__(
        self,
        pack: str = "buffalo_l",
        ctx_id: int = -1,
        det_size: int = 640,
        root: str | None = None,
        embedding_dim: int = 512,
    ):
        self.id = f"insightface-{pack.replace('_', '-')}"
        self.embedding_dim = embedding_dim
        self._pack = pack
        self._ctx_id = ctx_id  # -1 = CPU
        self._det_size = det_size
        self._root = root  # model weights directory; None = InsightFace default (~/.insightface)
        self._app = None
        self._prepare_lock = threading.Lock()
        self.device = "onnx-cpu"

    def prepare(self) -> None:
        with self._prepare_lock:  # shared by every job (ProviderManager.create): the second one waits
            if self._app is None:
                self._app = self._load()

    def _load(self):
        _apply_cpu_budget()
        from insightface.app import FaceAnalysis

        kwargs = dict(name=self._pack, allowed_modules=["detection", "recognition"])
        if self._root is not None:
            kwargs["root"] = self._root
        app = FaceAnalysis(**kwargs)
        app.prepare(ctx_id=self._ctx_id, det_size=(self._det_size, self._det_size))
        if self._ctx_id < 0 and self._root is not None:
            with _getting_ready:
                self.device = _use_openvino(app, self._det_size, Path(self._root) / "openvino_cache") or "onnx-cpu"
        return app

    def get_faces_hard(self, frame_bgr: np.ndarray) -> list[DetectedFace]:
        """A closer look for a frame the usual pass found nobody in: a lower confidence cutoff, the
        detector run again on a finer grid (small and far-away faces), and faces down to
        HARD_MIN_FACE px, those under SMALL_FACE px only when the detector is sure. Its lower cutoff
        is on a detector of its own (the same loaded model): another job may be looking with the
        shared one at that moment."""
        assert self._app is not None, "prepare() must be called first"
        from insightface.app.common import Face

        det, found = copy.copy(self._app.det_model), []
        det.det_thresh = HARD_THRESHOLD
        for size in (self._det_size, HARD_DET_SIZE):
            boxes, points = det.detect(frame_bgr, input_size=(size, size), max_num=0, metric="default")
            if boxes is None or points is None:
                continue
            found += [(float(b[4]), b[:4].astype(float), p) for b, p in zip(boxes, points)]
        kept: list[tuple[float, np.ndarray, np.ndarray]] = []
        for score, box, pts in sorted(found, key=lambda f: -f[0]):
            side = min(box[2] - box[0], box[3] - box[1])
            if side < HARD_MIN_FACE or (side < SMALL_FACE and score < SMALL_FACE_MIN_SCORE):
                continue
            if any(_overlap(box, k[1]) > 0.4 for k in kept):
                continue
            kept.append((score, box, pts))
        faces = []
        for score, box, pts in kept:
            face = Face(bbox=box, kps=pts, det_score=score)
            self._app.models["recognition"].get(frame_bgr, face)
            if face.normed_embedding is not None:
                faces.append(DetectedFace(bbox=tuple(float(v) for v in box), embedding=face.normed_embedding))
        return faces

    def get_faces(self, frame_bgr: np.ndarray) -> list[DetectedFace]:
        assert self._app is not None, "prepare() must be called first"
        faces = []
        for f in self._app.get(frame_bgr):
            if f.normed_embedding is None:
                continue
            x1, y1, x2, y2 = (float(v) for v in f.bbox)
            faces.append(DetectedFace(bbox=(x1, y1, x2, y2), embedding=f.normed_embedding))
        return faces
