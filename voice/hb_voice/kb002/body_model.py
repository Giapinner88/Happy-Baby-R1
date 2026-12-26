"""Session-scoped full-body / clothing appearance descriptor using YOLO26n person boxes.

Runs continuously in parallel with FaceModel on the same RGB frame (CPU, 4 threads) so the robot keeps
recognising an already-identified person when they turn away, look down, or stand at a side/back angle.

Privacy & safety invariants:
- Body templates are strictly in-RAM per session (NEVER written to people.json, disk, logs, or LLM prompts).
- Face recognition ALWAYS takes priority: a clear front-facing stranger whose face fails ArcFace is NEVER
  overridden by clothing similarity.
- Multi-person scenes (2+ people in front with no readable face) NEVER guess a single identity.
- Pure stdlib + numpy + Pillow + onnxruntime (zero cv2/torch dependency).
"""
from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, NamedTuple

from .person_identity import FaceSample, MatchResult

YOLO_SIZE = 640
PERSON_CLASS = 0
PERSON_THRESH = 0.38
SAME_BOX_IOU = 0.50
BESIDE_PERSON = 0.55   # second person at least 55% as wide as the widest counts as standing in front too
SAME_BODY = 0.72       # cosine similarity floor for session-scoped clothing match
BODY_MARGIN = 0.08     # required margin above second-best session person
TTL_S = 900.0          # 15 minutes session expiry for clothing appearance
MAX_TEMPLATES = 3      # keep up to 3 diverse recent angles per person in RAM


class PersonBox(NamedTuple):
    score: float
    box: tuple[float, float, float, float]  # x0, y0, x1, y1 in image pixels
    vector: list[float] | None


class BodySeen(NamedTuple):
    persons_in_front: int
    primary_box: tuple[float, float, float, float] | None
    primary_vector: list[float] | None
    boxes: tuple[PersonBox, ...]
    why: str  # ok, nobody, several, small


def _box_iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    x0 = max(a[0], b[0])
    y0 = max(a[1], b[1])
    x1 = min(a[2], b[2])
    y1 = min(a[3], b[3])
    inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    if inter <= 0.0:
        return 0.0
    area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    return inter / max(1e-9, area_a + area_b - inter)


def _rgb_to_hsv(arr):
    import numpy as np
    r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    diff = mx - mn
    h = np.zeros_like(mx)
    mask = diff > 1e-6
    rm = mask & (mx == r)
    gm = mask & (mx == g) & ~rm
    bm = mask & ~rm & ~gm
    h[rm] = ((g[rm] - b[rm]) / diff[rm]) % 6.0
    h[gm] = ((b[gm] - r[gm]) / diff[gm]) + 2.0
    h[bm] = ((r[bm] - g[bm]) / diff[bm]) + 4.0
    h = (h / 6.0) % 1.0
    s = np.where(mx > 1e-6, diff / np.maximum(mx, 1e-6), 0.0)
    return h, s, mx


def body_descriptor(image, box: tuple[float, float, float, float]) -> list[float] | None:
    """Extract an L2-normalized 96-dim 3-zone clothing appearance descriptor from a person bbox."""
    import numpy as np
    from PIL import Image

    w, h_im = image.size
    x0, y0, x1, y1 = box
    bw, bh = x1 - x0, y1 - y0
    ix0 = max(0, int(x0 + 0.20 * bw))
    ix1 = min(w, int(x1 - 0.20 * bw))
    iy0 = max(0, int(y0 + 0.18 * bh))
    iy1 = min(h_im, int(y1 - 0.08 * bh))
    if ix1 - ix0 < 8 or iy1 - iy0 < 12:
        return None
    crop = image.crop((ix0, iy0, ix1, iy1)).resize((48, 72), Image.Resampling.BILINEAR)
    arr = np.asarray(crop, dtype=np.float32) / 255.0
    h_ch, s_ch, v_ch = _rgb_to_hsv(arr)

    feats = []
    for zone in range(3):
        zs, ze = zone * 24, (zone + 1) * 24
        hz, sz, vz = h_ch[zs:ze], s_ch[zs:ze], v_ch[zs:ze]
        chroma = (sz > 0.15) & (vz > 0.12)
        h_hist, _ = np.histogram(hz[chroma], bins=12, range=(0.0, 1.0), weights=sz[chroma])
        v_hist, _ = np.histogram(vz, bins=8, range=(0.0, 1.0))
        s_hist, _ = np.histogram(sz, bins=4, range=(0.0, 1.0))
        gx = np.abs(vz[:, 1:] - vz[:, :-1])
        gy = np.abs(vz[1:, :] - vz[:-1, :])
        g_hist, _ = np.histogram(np.concatenate([gx.ravel(), gy.ravel()]), bins=4, range=(0.0, 0.5))
        rgb_z = arr[zs:ze]
        s_rgb = np.maximum(rgb_z.sum(axis=-1), 1e-5)
        chroma_rg = np.array(
            [
                float((rgb_z[..., 0] / s_rgb).mean()),
                float((rgb_z[..., 1] / s_rgb).mean()),
                float(vz.mean()),
                float(sz.mean()),
            ],
            dtype=np.float32,
        )

        def _norm(x):
            n = float(np.linalg.norm(x))
            return x / n if n > 1e-8 else x

        feats.extend([
            _norm(h_hist) * 0.50,
            _norm(v_hist) * 0.22,
            _norm(s_hist) * 0.10,
            _norm(g_hist) * 0.08,
            _norm(chroma_rg) * 0.10,
        ])

    vec = np.concatenate(feats).astype(np.float32)
    norm = float(np.linalg.norm(vec))
    return (vec / norm).tolist() if norm > 1e-8 else None


def find_for_face(body: BodySeen | None, face_box: tuple[float, float, float, float] | None) -> list[float] | None:
    """Pick the body descriptor belonging to the person whose box contains `face_box`."""
    if body is None or not body.boxes:
        return None
    if face_box is None:
        return body.primary_vector if body.persons_in_front == 1 else None
    fcx = 0.5 * (face_box[0] + face_box[2])
    fcy = 0.5 * (face_box[1] + face_box[3])
    best_vec = None
    best_dist = math.inf
    for pb in body.boxes:
        if pb.vector is None:
            continue
        x0, y0, x1, y1 = pb.box
        if x0 <= fcx <= x1 and (y0 - 0.12 * (y1 - y0)) <= fcy <= (y0 + 0.55 * (y1 - y0)):
            dist = abs(0.5 * (x0 + x1) - fcx)
            if dist < best_dist:
                best_dist = dist
                best_vec = pb.vector
    if best_vec is not None:
        return best_vec
    return body.primary_vector if body.persons_in_front == 1 else None


class BodyModel:
    """YOLO26n CPU ONNX person detector + 3-zone clothing descriptor."""

    def __init__(self, onnx_path: Path, threads: int = 4) -> None:
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        opts.inter_op_num_threads = 1
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self._sess = ort.InferenceSession(str(onnx_path), sess_options=opts, providers=["CPUExecutionProvider"])
        self._input_name = self._sess.get_inputs()[0].name

    def warm(self) -> None:
        import numpy as np
        self._sess.run(None, {self._input_name: np.zeros((1, 3, YOLO_SIZE, YOLO_SIZE), np.float32)})

    def find_persons(self, image, threshold: float = PERSON_THRESH) -> list[tuple[float, tuple[float, float, float, float]]]:
        """Detect person boxes (score, (x0, y0, x1, y1)) sorted widest-first after IoU deduplication."""
        import numpy as np
        from PIL import Image

        w, h = image.size
        scale = min(YOLO_SIZE / max(w, 1), YOLO_SIZE / max(h, 1))
        nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
        left, top = (YOLO_SIZE - nw) // 2, (YOLO_SIZE - nh) // 2
        canvas = Image.new("RGB", (YOLO_SIZE, YOLO_SIZE), (114, 114, 114))
        canvas.paste(image.resize((nw, nh), Image.Resampling.BILINEAR), (left, top))
        x = np.asarray(canvas, dtype=np.float32).transpose(2, 0, 1)[None] / 255.0
        logits, pred_boxes = self._sess.run(None, {self._input_name: np.ascontiguousarray(x)})
        person_logits = logits[0, :, PERSON_CLASS]
        scores = 1.0 / (1.0 + np.exp(-np.clip(person_logits, -50.0, 50.0)))
        idxs = np.where(scores >= threshold)[0]
        raw: list[tuple[float, tuple[float, float, float, float]]] = []
        for idx in idxs[np.argsort(-scores[idxs])]:
            cx, cy, bw, bh = pred_boxes[0, idx]
            x0 = max(0.0, min(float(w), ((float(cx) - float(bw) / 2.0) * YOLO_SIZE - left) / scale))
            y0 = max(0.0, min(float(h), ((float(cy) - float(bh) / 2.0) * YOLO_SIZE - top) / scale))
            x1 = max(0.0, min(float(w), ((float(cx) + float(bw) / 2.0) * YOLO_SIZE - left) / scale))
            y1 = max(0.0, min(float(h), ((float(cy) + float(bh) / 2.0) * YOLO_SIZE - top) / scale))
            if x1 <= x0 + 20.0 or y1 <= y0 + 30.0:
                continue
            box = (x0, y0, x1, y1)
            if all(_box_iou(box, prev) < SAME_BOX_IOU for _, prev in raw):
                raw.append((float(scores[idx]), box))
        return sorted(raw, key=lambda item: -(item[1][2] - item[1][0]))

    def __call__(self, image) -> BodySeen:
        found = self.find_persons(image)
        if not found:
            return BodySeen(0, None, None, (), "nobody")
        widest = found[0][1][2] - found[0][1][0]
        near = [item for item in found if (item[1][2] - item[1][0]) >= BESIDE_PERSON * widest]
        boxes = tuple(PersonBox(sc, box, body_descriptor(image, box)) for sc, box in near[:4])
        if len(boxes) > 1:
            return BodySeen(len(boxes), boxes[0].box, boxes[0].vector, boxes, "several")
        pb = boxes[0]
        if pb.vector is None:
            return BodySeen(1, pb.box, None, boxes, "small")
        return BodySeen(1, pb.box, pb.vector, boxes, "ok")


def _cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        return -1.0
    return sum(x * y for x, y in zip(a, b))


@dataclass
class _SessionPerson:
    person_id: str
    call_name: str
    version: int
    updated_at: float
    templates: list[list[float]] = field(default_factory=list)


class SessionBodyMemory:
    """In-RAM session memory mapping recently face-confirmed people to their clothing appearance."""

    def __init__(
        self,
        *,
        threshold: float = SAME_BODY,
        margin: float = BODY_MARGIN,
        ttl_s: float = TTL_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.threshold = threshold
        self.margin = margin
        self.ttl_s = ttl_s
        self.clock = clock
        self._lock = threading.RLock()
        self._entries: dict[str, _SessionPerson] = {}

    def _prune(self, now: float) -> None:
        stale = [pid for pid, ent in self._entries.items() if now - ent.updated_at > self.ttl_s]
        for pid in stale:
            self._entries.pop(pid, None)

    def remember(
        self,
        person_id: str,
        call_name: str,
        version: int,
        vector: list[float] | None,
    ) -> bool:
        if not person_id or not call_name or not vector:
            return False
        now = self.clock()
        with self._lock:
            self._prune(now)
            ent = self._entries.get(person_id)
            if ent is None:
                self._entries[person_id] = _SessionPerson(
                    person_id=person_id,
                    call_name=call_name,
                    version=version,
                    updated_at=now,
                    templates=[list(vector)],
                )
                return True
            ent.call_name = call_name
            ent.version = version
            ent.updated_at = now
            for i, prev in enumerate(ent.templates):
                if _cosine(prev, vector) >= 0.96:
                    ent.templates[i] = list(vector)
                    return True
            ent.templates.append(list(vector))
            if len(ent.templates) > MAX_TEMPLATES:
                ent.templates.pop(0)
            return True

    def match_sample(self, sample: FaceSample) -> MatchResult | None:
        """Match a single foreground person's clothing when face was unreadable (never overrides a clear face mismatch)."""
        if sample.error or sample.body_persons != 1 or not sample.body_vector:
            return None
        now = self.clock()
        with self._lock:
            self._prune(now)
            if not self._entries:
                return None
            scored: list[tuple[float, _SessionPerson]] = []
            for ent in self._entries.values():
                best_for_ent = max((_cosine(sample.body_vector, tpl) for tpl in ent.templates), default=-1.0)
                scored.append((best_for_ent, ent))
            scored.sort(key=lambda item: -item[0])
            best_score, best_ent = scored[0]
            second_score = scored[1][0] if len(scored) > 1 else -1.0
            if best_score >= self.threshold and (len(scored) == 1 or (best_score - second_score) >= self.margin):
                return MatchResult(
                    status="matched",
                    person_id=best_ent.person_id,
                    call_name=best_ent.call_name,
                    version=best_ent.version,
                    source="body",
                )
            return None

    def forget(self, person_id: str | None = None) -> None:
        with self._lock:
            if person_id is None:
                self._entries.clear()
            else:
                self._entries.pop(person_id, None)

    def clear(self) -> None:
        self.forget(None)
