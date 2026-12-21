"""Deterministic synthetic scenes with JSON answer keys (card I03, input for I04).

Generated on demand, never committed. Pixel-level checks only: they say whether
colour, orientation and count survive a resize. They say nothing about what a
vision model can read; that stays NOT_RUN until a local VLM exists.
"""
from __future__ import annotations

import io
import json
import os
import random
from collections import deque
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

W, H = 1280, 720
QUALITY = 85
BG = (235, 235, 235)
SEED = 103

FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
)
VI_TEXT_LARGE = "Số 7 – Cà phê sữa đá"
VI_TEXT_SMALL = "Mã đơn 4821 – Ngô Thị Ánh"
VI_GLYPHS = "ăâđêôơưạảấầẩẫậắằẳẵặẹẻẽếềểễệ"

PALETTE = {
    "red": (220, 30, 30), "green": (30, 170, 50), "blue": (30, 60, 220),
    "yellow": (240, 220, 30), "cyan": (30, 200, 210), "magenta": (210, 40, 180),
}
CARD_ORDER = ("red", "blue", "green", "yellow", "magenta", "cyan")  # red/blue far apart: BGR trap


class FontMissingError(RuntimeError):
    pass


def find_font() -> str:
    """Return a font file that really draws Vietnamese glyphs, or fail clearly."""
    candidates = ([os.environ["HB_VISION_FONT"]] if os.environ.get("HB_VISION_FONT") else []) + list(FONT_CANDIDATES)
    for path in candidates:
        if not Path(path).is_file():
            continue
        font = ImageFont.truetype(path, 40)
        notdef = bytes(font.getmask("\U0010ffff"))
        if all(bytes(font.getmask(ch)) != notdef for ch in VI_GLYPHS):
            return path
    raise FontMissingError(
        "no font with Vietnamese glyphs found; tried %s. Install fonts-dejavu-core or set HB_VISION_FONT."
        % ", ".join(candidates)
    )


@dataclass
class Scene:
    name: str
    image: Image.Image
    key: dict

    def jpeg(self, quality: int = QUALITY) -> bytes:
        return to_jpeg(self.image, quality)

    def key_json(self) -> str:
        return json.dumps({"scene": self.name, "size": list(self.image.size), **self.key}, ensure_ascii=False, indent=1, sort_keys=True)


def to_jpeg(image: Image.Image, quality: int = QUALITY) -> bytes:
    out = io.BytesIO()
    image.save(out, "JPEG", quality=quality)
    return out.getvalue()


def _canvas(bg=BG) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    image = Image.new("RGB", (W, H), bg)
    return image, ImageDraw.Draw(image)


def _colour_cards() -> Scene:
    image, draw = _canvas()
    cards = []
    for i, name in enumerate(CARD_ORDER):
        box = [80 + i * 190, 280, 80 + i * 190 + 160, 440]
        draw.rectangle(box, fill=PALETTE[name])
        cards.append({"colour": name, "rgb": list(PALETTE[name]), "box": box})
    return Scene("colour_cards", image, {"kind": "colour", "cards_left_to_right": cards})


def _text(name: str, text: str, size: int, lines: int) -> Scene:
    font_path = find_font()
    image, draw = _canvas((255, 255, 255))
    font = ImageFont.truetype(font_path, size)
    y = 80
    for _ in range(lines):
        draw.text((60, y), text, fill=(0, 0, 0), font=font)
        y += int(size * 2.2)
    ink = np.asarray(image.convert("L")) < 128
    rows = np.where(ink.any(axis=1))[0]
    return Scene(name, image, {"kind": "text", "text": text, "lines": lines, "font_px": size,
                               "font": Path(font_path).name, "ink_rows_first_line": [int(rows[0]), int(rows[0] + size)]})


def _mirror_lr() -> Scene:
    image, draw = _canvas()
    draw.ellipse([230, 270, 410, 450], fill=PALETTE["red"])
    draw.rectangle([870, 270, 1050, 450], fill=PALETTE["blue"])
    return Scene("mirror_lr", image, {"kind": "left_right", "left": {"colour": "red", "shape": "circle"},
                                      "right": {"colour": "blue", "shape": "square"}})


def _orient_base() -> Image.Image:
    image, draw = _canvas()
    draw.rectangle([0, 0, W, 60], fill=PALETTE["green"])        # bar on the top edge
    draw.rectangle([0, 80, 130, 210], fill=PALETTE["red"])      # marker under the top-left corner
    return image


def _orientation_upright() -> Scene:
    return Scene("orient_upright", _orient_base(), {"kind": "orientation", "green_bar_edge": "top", "red_marker_corner": "top-left"})


def _orientation_rotated() -> Scene:
    # 90 degrees clockwise, pixels really rotated (no EXIF tag): bar ends on the right edge.
    return Scene("orient_rot90cw", _orient_base().transpose(Image.Transpose.ROTATE_270),
                 {"kind": "orientation", "green_bar_edge": "right", "red_marker_corner": "top-right"})


def _two_identical() -> Scene:
    image, draw = _canvas()
    for x in (300, 830):
        draw.rectangle([x, 285, x + 150, 435], fill=PALETTE["red"])
    return Scene("two_identical", image, {"kind": "count", "counts": {"red": 2}, "note": "identical objects, only position tells them apart",
                                          "centres_x": [375, 905]})


def _blank() -> Scene:
    image, _ = _canvas((128, 128, 128))
    return Scene("blank", image, {"kind": "count", "counts": {c: 0 for c in ("red", "green", "blue", "yellow")}, "note": "empty frame"})


def _far_small() -> Scene:
    image, draw = _canvas((200, 200, 200))
    draw.ellipse([1166, 113, 1180, 127], fill=PALETTE["blue"])  # 15 px disc, far right/top
    return Scene("far_small", image, {"kind": "far_small", "counts": {"blue": 1}, "diameter_px": 15, "centre": [1173, 120]})


def _counts() -> Scene:
    rng = random.Random(SEED)
    image, draw = _canvas()
    cells = [(c, r) for r in range(3) for c in range(5)]
    rng.shuffle(cells)
    plan = ["yellow"] * 7 + ["green"] * 3
    for (c, r), colour in zip(cells, plan):
        cx, cy = 130 + c * 250 + rng.randint(-30, 30), 150 + r * 210 + rng.randint(-30, 30)
        if colour == "yellow":
            draw.ellipse([cx - 28, cy - 28, cx + 28, cy + 28], fill=PALETTE[colour])
        else:
            draw.rectangle([cx - 28, cy - 28, cx + 28, cy + 28], fill=PALETTE[colour])
    return Scene("counts", image, {"kind": "count", "counts": {"yellow": 7, "green": 3}, "seed": SEED})


def _texture() -> Scene:
    """Photo-like noise to give byte/CPU numbers a realistic payload. Not a real camera noise model."""
    rng = np.random.default_rng(SEED)
    y, x = np.mgrid[0:H, 0:W]
    base = np.stack([128 + 90 * np.sin(x / 170.0), 128 + 90 * np.sin(y / 90.0 + x / 400.0), 128 + 90 * np.cos((x + y) / 230.0)], axis=-1)
    noise = rng.normal(0, 14, size=(H, W, 3))
    image = Image.fromarray(np.clip(base + noise, 0, 255).astype(np.uint8), "RGB")
    return Scene("payload_texture", image, {"kind": "payload_only", "note": "no answer; byte and CPU stress only"})


def build_scenes() -> dict[str, Scene]:
    find_font()
    made = [_colour_cards(), _text("text_large", VI_TEXT_LARGE, 72, 2), _text("text_small", VI_TEXT_SMALL, 16, 6), _mirror_lr(),
            _orientation_upright(), _orientation_rotated(), _two_identical(), _blank(), _far_small(), _counts(), _texture()]
    return {s.name: s for s in made}


def write_scenes(out_dir: Path) -> list[Path]:
    """Write <scene>.jpg and <scene>.json under out_dir (outside git)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for scene in build_scenes().values():
        jpg, key = out_dir / (scene.name + ".jpg"), out_dir / (scene.name + ".json")
        jpg.write_bytes(scene.jpeg())
        key.write_text(scene.key_json(), encoding="utf-8")
        paths += [jpg, key]
    return paths


# ---- pixel-level checks (work on a decoded image of any size) ----

def _mask(rgb: np.ndarray, colour: str) -> np.ndarray:
    r, g, b = (rgb[..., i].astype(int) for i in range(3))
    return {
        "red": (r > 150) & (g < 90) & (b < 90),
        "green": (g > 120) & (r < 90) & (b < 110),
        "blue": (b > 150) & (r < 90) & (g < 110),
        "yellow": (r > 180) & (g > 170) & (b < 110),
    }[colour]


def components(mask: np.ndarray) -> list[tuple[int, float, float]]:
    """4-connected blobs as (area, centroid_x, centroid_y)."""
    seen, out = np.zeros_like(mask, dtype=bool), []
    for y0, x0 in np.argwhere(mask):
        if seen[y0, x0]:
            continue
        seen[y0, x0] = True
        queue, pts = deque([(y0, x0)]), []
        while queue:
            y, x = queue.popleft()
            pts.append((y, x))
            for ny, nx in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
                if 0 <= ny < mask.shape[0] and 0 <= nx < mask.shape[1] and mask[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    queue.append((ny, nx))
        arr = np.array(pts)
        out.append((len(pts), float(arr[:, 1].mean()), float(arr[:, 0].mean())))
    return out


def count_blobs(image: Image.Image, colour: str, min_area: int) -> int:
    return sum(1 for area, _, _ in components(_mask(np.asarray(image.convert("RGB")), colour)) if area >= min_area)


def check_colour(image: Image.Image, key: dict) -> dict:
    """Nearest palette colour at each card centre, plus worst channel error."""
    rgb, (w, h) = np.asarray(image.convert("RGB")).astype(int), image.size
    ok, worst = 0, 0
    for card in key["cards_left_to_right"]:
        x0, y0, x1, y1 = card["box"]
        cx, cy = (x0 + x1) / 2 * w / W, (y0 + y1) / 2 * h / H
        r = max(1, int(30 * w / W))
        patch = rgb[int(cy) - r:int(cy) + r + 1, int(cx) - r:int(cx) + r + 1].reshape(-1, 3).mean(axis=0)
        nearest = min(PALETTE, key=lambda n: sum((patch[i] - PALETTE[n][i]) ** 2 for i in range(3)))
        ok += nearest == card["colour"]
        worst = max(worst, int(max(abs(patch[i] - card["rgb"][i]) for i in range(3))))
    return {"correct": ok, "total": len(key["cards_left_to_right"]), "max_channel_error": worst}


def check_left_right(image: Image.Image) -> bool:
    rgb, (w, _) = np.asarray(image.convert("RGB")), image.size
    red = [c for c in components(_mask(rgb, "red")) if c[0] >= 4]
    blue = [c for c in components(_mask(rgb, "blue")) if c[0] >= 4]
    return len(red) == 1 and len(blue) == 1 and red[0][1] < w / 2 < blue[0][1]


def green_bar_edge(image: Image.Image) -> str:
    rgb = np.asarray(image.convert("RGB"))
    ys, xs = np.nonzero(_mask(rgb, "green"))
    h, w = rgb.shape[:2]
    dist = {"top": ys.mean(), "bottom": h - ys.mean(), "left": xs.mean(), "right": w - xs.mean()}
    return min(dist, key=dist.get)


def check_blob_counts(image: Image.Image, key: dict, scale: float) -> dict:
    """Blob counts per colour; min area is 25% of the expected object area at this scale."""
    expected_area = {"red": 150 * 150, "yellow": 3.14 * 28 * 28, "green": 56 * 56, "blue": 3.14 * 7.5 ** 2 if key["kind"] == "far_small" else 180 * 180}
    got = {c: count_blobs(image, c, max(2, int(0.25 * expected_area[c] * scale * scale))) for c in key["counts"]}
    return {"got": got, "expected": key["counts"], "ok": got == key["counts"]}


def far_small_area(image: Image.Image) -> int:
    blobs = components(_mask(np.asarray(image.convert("RGB")), "blue"))
    return max((a for a, _, _ in blobs), default=0)


def ink_height_px(image: Image.Image) -> int:
    """Rows from first to last dark pixel of the first text line (heuristic size, not legibility)."""
    ink = np.asarray(image.convert("L")) < 128
    rows = np.where(ink.any(axis=1))[0]
    if rows.size == 0:
        return 0
    first = rows[0]
    gap = np.where(np.diff(rows) > 1)[0]
    last = rows[gap[0]] if gap.size else rows[-1]
    return int(last - first + 1)


def check_scene(scene: Scene, image: Image.Image) -> dict:
    """One pixel-level verdict for `image` (possibly resized) against scene.key."""
    kind, scale = scene.key["kind"], image.size[0] / scene.image.size[0]
    if kind == "colour":
        r = check_colour(image, scene.key)
        return {"ok": r["correct"] == r["total"], **r}
    if kind == "left_right":
        return {"ok": check_left_right(image)}
    if kind == "orientation":
        edge = green_bar_edge(image)
        return {"ok": edge == scene.key["green_bar_edge"], "edge": edge}
    if kind in ("count", "far_small"):
        if scene.name == "far_small":
            area = far_small_area(image)
            return {"ok": area >= 4, "area_px": area, "min_area_px": 4}
        return check_blob_counts(image, scene.key, scale)
    if kind == "text":
        return {"ok": True, "ink_height_px": ink_height_px(image), "verdict": "size only; legibility is NOT_RUN"}
    return {"ok": True, "skipped": "payload_only"}
