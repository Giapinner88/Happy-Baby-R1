"""The faces of a picture, and 512 numbers that say whose face one is. numpy, Pillow and onnxruntime only, like hand_model.py.

The two files are InsightFace's buffalo_sc: SCRFD-500M finds faces with five points, MobileFaceNet (ArcFace, WebFace600K) describes the
face that was turned upright by these points. The weights are free for non-commercial use only. The picture stays in memory.
"""
from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

FIND, DESCRIBE = "det_500m.onnx", "w600k_mbf.onnx"
VERSION = "w600k_mbf-1"  # of the vectors: another model or another way to cut out the face needs a new name, old vectors are not compared then
FIND_SIDE, FACE_SIDE = 640, 112  # the square inputs
FOUND = .5
SAME_FACE = .4  # overlap from which two boxes are one face
BESIDE = .5  # a face at least this wide against the widest one belongs to somebody who also stands in front of the robot


class Limits(NamedTuple):
    """What a picture has to show, or the robot does not say whose face it is."""
    smallest: float  # pixels between the sides of the box
    turned: float  # at most: how far the nose may be from the middle of the eyes, as a share of their distance
    sharp: float  # variance of the Laplacian of the upright face


# Measured 2026-12-25 with six pictures of one person from the camera of the robot and 950 strangers. The owner is .46 or more like the other
# pictures at 24 pixels and one pixel of blur, and nobody else is above .37, sharp or not. The camera itself gives a sharpness of 22 to 45.
KEEP = Limits(40, .35, 5.)   # somebody asked to be remembered
ADD = Limits(40, .6, 5.)     # the owner adds photos
KNOW = Limits(24, .6, 2.)    # known again?
# Where eyes, nose and corners of the mouth lie in the upright face, from ArcFace.
UPRIGHT = ((38.2946, 51.6963), (73.5318, 51.5014), (56.0252, 71.7366), (41.5493, 92.3655), (70.7299, 92.2041))


class Face(NamedTuple):
    score: float
    box: tuple  # x0, y0, x1, y1 in pixels of the picture
    points: tuple  # 5 x (x, y)

    @property
    def width(self):
        return self.box[2] - self.box[0]


class Seen(NamedTuple):
    faces: int  # people who stand in front of the robot, not everybody in the background
    quality: float  # 0 when the face cannot be used, otherwise the certainty of the detector
    vector: list | None
    why: str  # ok, nobody, several, small, turned, blurred
    box: tuple | None = None  # x0, y0, x1, y1 of the primary face in image pixels


def session(path, threads):
    from .hand_model import session as open_
    return open_(path, threads)


def upright(points):
    """(a, b, c, d, e, f) for Pillow: from a pixel of the upright face to the pixel of the picture. Least squares; turn, scale and shift only."""
    import numpy as np
    there, here = np.asarray(UPRIGHT, np.float64), np.asarray(points, np.float64)
    x, y = there[:, 0], there[:, 1]
    one, zero = np.ones(5), np.zeros(5)
    rows = np.concatenate([np.stack([x, -y, one, zero], 1), np.stack([y, x, zero, one], 1)])
    p, q, left, top = np.linalg.lstsq(rows, np.concatenate([here[:, 0], here[:, 1]]), rcond=None)[0]
    return p, -q, left, q, p, top


def sharpness(face):
    """Variance of the Laplacian of the grey picture."""
    import numpy as np
    g = np.asarray(face.convert("L"), np.float32)
    return float((g[:-2, 1:-1] + g[2:, 1:-1] + g[1:-1, :-2] + g[1:-1, 2:] - 4 * g[1:-1, 1:-1]).var())


def turned(points):
    """0 when the face looks at the camera; the nose moves away from the middle of the eyes when it does not."""
    (lx, ly), (rx, ry), (nx, ny) = points[:3]
    dx, dy = rx - lx, ry - ly
    long = dx * dx + dy * dy
    return abs(((nx - lx) * dx + (ny - ly) * dy) / long - .5) if long > 0 else 1.


class FaceModel:
    def __init__(self, folder, threads=2):
        self._find = session(Path(folder) / FIND, threads)
        self._describe = session(Path(folder) / DESCRIBE, threads)

    def find(self, image):
        """Every face, the widest first."""
        import numpy as np
        from PIL import Image
        scale = max(max(image.size) / FIND_SIDE, 1e-6)
        square = image.transform((FIND_SIDE, FIND_SIDE), Image.Transform.AFFINE, (scale, 0, 0, 0, scale, 0), Image.Resampling.BILINEAR)
        x = (np.asarray(square, np.float32).transpose(2, 0, 1)[None] - 127.5) / 128
        out = self._find.run(None, {self._find.get_inputs()[0].name: np.ascontiguousarray(x)})
        rows = []
        for i, step in enumerate((8, 16, 32)):  # scores, boxes and points of each step; two boxes for each cell
            score = out[i].reshape(-1)
            keep = score >= FOUND
            if not keep.any():
                continue
            v, u = np.mgrid[:FIND_SIDE // step, :FIND_SIDE // step]
            centre = np.repeat(np.stack([u.ravel(), v.ravel()], 1), 2, axis=0)[keep] * step
            box, points = out[i + 3].reshape(-1, 4)[keep] * step, out[i + 6].reshape(-1, 10)[keep] * step
            rows.append(np.concatenate([score[keep, None], centre - box[:, :2], centre + box[:, 2:], points + np.tile(centre, 5)], 1))
        if not rows:
            return []
        rows = np.concatenate(rows)
        rows, faces = rows[np.argsort(-rows[:, 0])], []
        while len(rows):
            best = rows[0]
            faces.append(Face(float(best[0]), tuple((best[1:5] * scale).tolist()), tuple(map(tuple, (best[5:].reshape(5, 2) * scale).tolist()))))
            w = np.minimum(best[3], rows[:, 3]) - np.maximum(best[1], rows[:, 1])
            h = np.minimum(best[4], rows[:, 4]) - np.maximum(best[2], rows[:, 2])
            both = np.maximum(0, w) * np.maximum(0, h)
            area = (rows[:, 3] - rows[:, 1]) * (rows[:, 4] - rows[:, 2])
            apart = both / np.maximum(1e-9, area + area[0] - both) <= SAME_FACE
            apart[0] = False
            rows = rows[apart]
        return sorted(faces, key=lambda face: -face.width)

    def cut(self, image, face):
        from PIL import Image
        a, b, c, d, e, f = upright(face.points)
        shrink = max(1, int((a * a + d * d) ** .5))  # a near face is made smaller first, or single pixels would be picked out of it
        if shrink > 1:
            image = image.reduce(shrink)
            a, b, c, d, e, f = (value / shrink for value in (a, b, c, d, e, f))
        return image.transform((FACE_SIDE, FACE_SIDE), Image.Transform.AFFINE, (a, b, c, d, e, f), Image.Resampling.BILINEAR)

    def describe(self, upright_face):
        """512 numbers of length 1; the product of two says how alike the faces are."""
        import numpy as np
        x = (np.asarray(upright_face, np.float32).transpose(2, 0, 1)[None] - 127.5) / 127.5
        vector = self._describe.run(None, {self._describe.get_inputs()[0].name: np.ascontiguousarray(x)})[0][0]
        return (vector / max(1e-9, float(np.linalg.norm(vector)))).tolist()

    def __call__(self, image, limits: Limits = KEEP) -> Seen:
        """The one person in front of the robot. A picture (Pillow, RGB)."""
        faces = self.find(image)
        if not faces:
            return Seen(0, 0., None, "nobody")
        near = [face for face in faces if face.width >= BESIDE * faces[0].width]
        if len(near) > 1:
            return Seen(len(near), 0., None, "several")
        face = near[0]
        if face.width < limits.smallest:
            return Seen(1, 0., None, "small", face.box)
        if turned(face.points) > limits.turned:
            return Seen(1, 0., None, "turned", face.box)
        cut = self.cut(image, face)
        if sharpness(cut) < limits.sharp:
            return Seen(1, 0., None, "blurred", face.box)
        return Seen(1, face.score, self.describe(cut), "ok", face.box)
