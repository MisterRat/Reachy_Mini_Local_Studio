"""Face work for the robot, done on this computer while Studio runs.

Every 3 seconds, while the conversation app is watching for faces, the Reachy
tab asks the app for a photo (``faces.photo``), sends it here, and passes the
result back (``faces.seen``). Only faceprints and face boxes go back to the
robot; the photo is not kept. The maths is the conversation app's own
(faces.py): the same two models, the same alignment, so a faceprint made here
matches one the robot made itself.
"""

from __future__ import annotations

import hashlib
import io
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from reachy_studio.robot_faces import MODELS

DETECTOR_FILE = "face_detection_yunet_2023mar.onnx"
RECOGNIZER_FILE = "face_recognition_sface_2021dec.onnx"
MODEL_SHA256 = {name: checksum for name, (_url, checksum) in MODELS.items()}
DETECT_SIZE = 640
MIN_SCORE = 0.75

# ArcFace's 5-point template in the 112x112 aligned face: right eye, left eye, nose, mouth corners.
_TEMPLATE = np.array(
    [[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366], [41.5493, 92.3655], [70.7299, 92.2041]],
    dtype=np.float32,
)


@dataclass(frozen=True)
class FoundFace:
    """A face in pixel coordinates: box (x, y, w, h), five landmarks, confidence."""

    box: tuple[float, float, float, float]
    landmarks: NDArray[np.float32]  # 5 x 2
    score: float


def _resize_nearest(image: NDArray[np.uint8], height: int, width: int) -> NDArray[np.uint8]:
    rows = np.minimum((np.arange(height) * image.shape[0] / height).astype(np.int64), image.shape[0] - 1)
    cols = np.minimum((np.arange(width) * image.shape[1] / width).astype(np.int64), image.shape[1] - 1)
    out: NDArray[np.uint8] = image[rows][:, cols]
    return out


def _nms(boxes: NDArray[np.float32], scores: NDArray[np.float32], threshold: float = 0.3) -> list[int]:
    x1, y1 = boxes[:, 0], boxes[:, 1]
    x2, y2 = x1 + boxes[:, 2], y1 + boxes[:, 3]
    area = boxes[:, 2] * boxes[:, 3]
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size:
        i = int(order[0])
        keep.append(i)
        rest = order[1:]
        w = np.clip(np.minimum(x2[i], x2[rest]) - np.maximum(x1[i], x1[rest]), 0, None)
        h = np.clip(np.minimum(y2[i], y2[rest]) - np.maximum(y1[i], y1[rest]), 0, None)
        inter = w * h
        order = rest[inter / (area[i] + area[rest] - inter + 1e-6) <= threshold]
    return keep


def similarity_transform(src: NDArray[np.float32], dst: NDArray[np.float32]) -> NDArray[np.float64]:
    """2x3 matrix mapping *src* points onto *dst* by rotation, uniform scale and shift (Umeyama)."""
    src, dst = src.astype(np.float64), dst.astype(np.float64)
    mu_s, mu_d = src.mean(axis=0), dst.mean(axis=0)
    s0, d0 = src - mu_s, dst - mu_d
    cov = d0.T @ s0 / len(src)
    u, sig, vt = np.linalg.svd(cov)
    d = np.ones(2)
    if np.linalg.det(u) * np.linalg.det(vt) < 0:
        d[-1] = -1
    rot = u @ np.diag(d) @ vt
    var = (s0**2).sum() / len(src)
    scale = (sig * d).sum() / var if var > 0 else 1.0
    m = np.zeros((2, 3))
    m[:, :2] = scale * rot
    m[:, 2] = mu_d - scale * rot @ mu_s
    return m


def warp_affine(image: NDArray[np.uint8], m: NDArray[np.float64], size: int) -> NDArray[np.uint8]:
    """Sample *image* (H x W x 3) into a size x size output through the 2x3 map *m* (bilinear)."""
    full = np.vstack([m, [0.0, 0.0, 1.0]])
    inv = np.linalg.inv(full)[:2]
    ys, xs = np.mgrid[0:size, 0:size].astype(np.float64)
    sx = inv[0, 0] * xs + inv[0, 1] * ys + inv[0, 2]
    sy = inv[1, 0] * xs + inv[1, 1] * ys + inv[1, 2]
    h, w = image.shape[:2]
    x0 = np.clip(np.floor(sx).astype(np.int64), 0, w - 1)
    y0 = np.clip(np.floor(sy).astype(np.int64), 0, h - 1)
    x1, y1 = np.clip(x0 + 1, 0, w - 1), np.clip(y0 + 1, 0, h - 1)
    fx = np.clip(sx - np.floor(sx), 0, 1)[..., None]
    fy = np.clip(sy - np.floor(sy), 0, 1)[..., None]
    img = image.astype(np.float32)
    top = img[y0, x0] * (1 - fx) + img[y0, x1] * fx
    bottom = img[y1, x0] * (1 - fx) + img[y1, x1] * fx
    out = top * (1 - fy) + bottom * fy
    outside = (sx < 0) | (sy < 0) | (sx > w - 1) | (sy > h - 1)
    out[outside] = 0
    result: NDArray[np.uint8] = out.astype(np.uint8)
    return result


class FaceEngine:
    """YuNet (find faces) and SFace (faceprints) on ONNX Runtime, one CPU thread each."""

    def __init__(self, folder: Path) -> None:
        """Load both models from *folder*, checking their SHA-256 first."""
        import onnxruntime as ort

        sessions = {}
        for name, checksum in MODEL_SHA256.items():
            path = folder / name
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != checksum:
                raise ValueError(f"{name} isn't the expected model file")
            options = ort.SessionOptions()
            options.intra_op_num_threads = 1
            options.inter_op_num_threads = 1
            options.log_severity_level = 3
            sessions[name] = ort.InferenceSession(data, options, providers=["CPUExecutionProvider"])
        self._detector = sessions[DETECTOR_FILE]
        self._recognizer = sessions[RECOGNIZER_FILE]
        self._det_input = self._detector.get_inputs()[0].name
        self._det_outputs = [o.name for o in self._detector.get_outputs()]
        self._rec_input = self._recognizer.get_inputs()[0].name

    def detect(self, frame_bgr: NDArray[np.uint8]) -> list[FoundFace]:
        """Return the faces in a BGR frame, most confident first."""
        h, w = frame_bgr.shape[:2]
        scale = DETECT_SIZE / max(h, w)
        nh, nw = max(1, int(round(h * scale))), max(1, int(round(w * scale)))
        canvas = np.zeros((DETECT_SIZE, DETECT_SIZE, 3), dtype=np.uint8)
        canvas[:nh, :nw] = _resize_nearest(frame_bgr, nh, nw)
        blob = canvas.astype(np.float32).transpose(2, 0, 1)[np.newaxis]
        out = dict(zip(self._det_outputs, self._detector.run(None, {self._det_input: blob}), strict=True))
        boxes, scores, marks = [], [], []
        for stride in (8, 16, 32):
            cols = DETECT_SIZE // stride
            score = np.sqrt(
                np.clip(out[f"cls_{stride}"][0, :, 0], 0, 1) * np.clip(out[f"obj_{stride}"][0, :, 0], 0, 1)
            )
            idx = np.nonzero(score >= MIN_SCORE)[0]
            if idx.size == 0:
                continue
            bbox = out[f"bbox_{stride}"][0][idx]
            kps = out[f"kps_{stride}"][0][idx]
            cx = (idx % cols + bbox[:, 0]) * stride
            cy = (idx // cols + bbox[:, 1]) * stride
            bw, bh = np.exp(bbox[:, 2]) * stride, np.exp(bbox[:, 3]) * stride
            boxes.append(np.stack([cx - bw / 2, cy - bh / 2, bw, bh], axis=1))
            scores.append(score[idx])
            pts = np.empty((idx.size, 5, 2), dtype=np.float32)
            for p in range(5):
                pts[:, p, 0] = (idx % cols + kps[:, 2 * p]) * stride
                pts[:, p, 1] = (idx // cols + kps[:, 2 * p + 1]) * stride
            marks.append(pts)
        if not boxes:
            return []
        all_boxes = np.concatenate(boxes).astype(np.float32)
        all_scores = np.concatenate(scores).astype(np.float32)
        all_marks = np.concatenate(marks)
        return [
            FoundFace(
                box=(
                    float(all_boxes[i, 0]) / scale,
                    float(all_boxes[i, 1]) / scale,
                    float(all_boxes[i, 2]) / scale,
                    float(all_boxes[i, 3]) / scale,
                ),
                landmarks=(all_marks[i] / scale).astype(np.float32),
                score=float(all_scores[i]),
            )
            for i in _nms(all_boxes, all_scores)
        ]

    def faceprint(self, frame_bgr: NDArray[np.uint8], face: FoundFace) -> NDArray[np.float32]:
        """Return the face's faceprint: 128 numbers, length 1."""
        aligned = warp_affine(frame_bgr, similarity_transform(face.landmarks, _TEMPLATE), 112)
        blob = aligned[:, :, ::-1].astype(np.float32).transpose(2, 0, 1)[np.newaxis]  # SFace wants RGB, 0-255
        vec = np.asarray(self._recognizer.run(None, {self._rec_input: blob})[0][0], dtype=np.float32)
        unit: NDArray[np.float32] = (vec / (np.linalg.norm(vec) + 1e-9)).astype(np.float32)
        return unit


_engine: FaceEngine | None = None
_engine_lock = threading.Lock()


def engine(folder: Path) -> FaceEngine:
    """The face engine, loaded once from *folder* (Studio's downloads/faces)."""
    global _engine
    with _engine_lock:
        if _engine is None:
            _engine = FaceEngine(folder)
        return _engine


def analyze_jpeg(folder: Path, jpeg: bytes) -> list[dict[str, list[float]]]:
    """Find the faces in a photo: box and faceprint for each, most confident first."""
    from PIL import Image

    rgb = np.asarray(Image.open(io.BytesIO(jpeg)).convert("RGB"), dtype=np.uint8)
    bgr = np.ascontiguousarray(rgb[:, :, ::-1])
    eng = engine(folder)
    with _engine_lock:
        found = eng.detect(bgr)
        return [{"box": [round(v, 1) for v in f.box], "faceprint": [float(x) for x in eng.faceprint(bgr, f)]}
                for f in found]
