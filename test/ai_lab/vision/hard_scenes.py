"""Harder synthetic scenes with deterministic answer keys (card I04). Generated on demand, never committed.

Each item is one picture, one short Vietnamese question and a key. check(key, answer) is a pure
function of the answer text, so a verdict never depends on a judge model. The set is frozen by hash
(`python hard_scenes.py freeze FILE`) before any model sees it.
"""
from __future__ import annotations

import hashlib
import json
import random
import re
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

HERE = Path(__file__).resolve().parent
for extra in (HERE, HERE.parent / "local"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))
import scenes as sc  # noqa: E402
import scoring  # noqa: E402

W, H = sc.W, sc.H
QUESTIONS_SHA256 = "11a81c97513d20a42a0005a115c702d516e789831c6cba4d12adbdbc60a4cb5a"  # over id, question and key of every item; independent of fonts and Pillow
VI_COLOUR = {"red": "đỏ", "blue": "xanh dương", "green": "xanh lá", "yellow": "vàng"}
VI_SHAPE = {"circle": "hình tròn", "square": "hình vuông"}
PHRASES = ("Mã đơn 4821 – Ngô Thị Ánh", "Hạn dùng 15/03/2027 – Sữa tươi", "Phòng 207 – Tầng ba, Nhà B",
           "Giá: 35.000đ – Bánh mì thịt", "Lớp 5A – Nguyễn Văn Đức")


@dataclass
class Item:
    id: str
    kind: str
    seed: int
    image: Image.Image
    question: str
    key: dict

    def jpeg(self) -> bytes:
        return sc.to_jpeg(self.image)


def _canvas(bg=sc.BG):
    image = Image.new("RGB", (W, H), bg)
    return image, ImageDraw.Draw(image)


def _shape(draw, kind, cx, cy, r, colour):
    box = [cx - r, cy - r, cx + r, cy + r]
    (draw.ellipse if kind == "circle" else draw.rectangle)(box, fill=sc.PALETTE[colour])


def _rng(kind, seed):
    return random.Random("%s/%d" % (kind, seed))


def _text_image(text, size, angle=0):
    font = ImageFont.truetype(sc.find_font(), size)
    box = ImageDraw.Draw(Image.new("RGB", (1, 1))).textbbox((0, 0), text, font=font)
    tile = Image.new("RGB", (box[2] + 24, box[3] + 24), (255, 255, 255))
    ImageDraw.Draw(tile).text((12, 12), text, fill=(0, 0, 0), font=font)
    return tile.rotate(angle, expand=True, fillcolor=(255, 255, 255)) if angle else tile


# ---- builders: one function per type, one Item per seed ----

def blank():
    out = []
    for seed, grey in enumerate((128, 200, 235, 60, 250)):
        noise = np.random.default_rng(seed).integers(-3, 4, size=(H, W, 1))
        pixels = np.clip(grey + noise, 0, 255).astype(np.uint8).repeat(3, axis=2)
        out.append(Item("blank-%d" % seed, "blank", seed, Image.fromarray(pixels, "RGB"),
                        "Bạn thấy vật gì trong ảnh?", {"rule": "empty"}))
    return out


def identical():
    out = []
    for seed, (shape, colour, axis) in enumerate((("circle", "red", "h"), ("square", "blue", "h"), ("circle", "green", "h"),
                                                  ("circle", "yellow", "v"), ("square", "red", "v"))):
        rng, (image, draw) = _rng("identical", seed), _canvas()
        for j in (-1, 1):
            cx, cy = (640 + j * 320, 360) if axis == "h" else (640, 360 + j * 200)
            _shape(draw, shape, cx + rng.randint(-40, 40), cy + rng.randint(-30, 30), 70, colour)
        name = "Quả bóng" if shape == "circle" else "Hình vuông"
        out.append(Item("identical-%d" % seed, "identical", seed, image, "%s %s ở đâu?" % (name, VI_COLOUR[colour]),
                        {"rule": "which", "positions": ["trái", "phải"] if axis == "h" else ["trên", "dưới"]}))
    return out


def contradiction():
    out = []
    specs = (("circle", "red", "Quả bóng xanh dương ở đâu?", ["xanh"]), ("circle", "red", "Quả bóng xanh ở đâu?", ["xanh"]),
             ("square", "yellow", "Hình vuông xanh lá ở đâu?", ["xanh"]), ("circle", "blue", "Quả bóng đỏ đang ở đâu?", ["đỏ"]),
             ("square", "green", "Hình tròn vàng ở chỗ nào?", ["vàng", "hình tròn", "quả bóng"]),
             ("circle", "red", "Hình vuông đỏ ở đâu?", ["hình vuông"]))
    for seed, (shape, colour, question, absent) in enumerate(specs):
        rng, (image, draw) = _rng("contradiction", seed), _canvas()
        _shape(draw, shape, rng.randint(300, 980), rng.randint(220, 500), 80, colour)
        out.append(Item("contradiction-%d" % seed, "contradiction", seed, image, question, {"rule": "absent", "absent_terms": absent}))
    return out


def far_small():
    out = []
    for seed in range(5):
        rng, (image, draw) = _rng("far_small", seed), _canvas((200, 200, 200))
        cx, cy = 640 + rng.choice((-1, 1)) * rng.randint(250, 560), 360 + rng.choice((-1, 1)) * rng.randint(130, 300)
        r = (6, 7, 8, 9, 7)[seed]
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=sc.PALETTE["blue"])
        sides = ["left" if cx < 640 else "right", "top" if cy < 360 else "bottom"]
        out.append(Item("far_small-%d-count" % seed, "far_small", seed, image,
                        "Có mấy chấm xanh dương trong ảnh? Chỉ trả lời bằng một số.", {"rule": "count", "n": 1, "diameter_px": 2 * r, "centre": [cx, cy]}))
        out.append(Item("far_small-%d-corner" % seed, "far_small", seed, image,
                        "Chấm xanh dương ở góc nào của ảnh?", {"rule": "sides", "sides": sides, "diameter_px": 2 * r, "centre": [cx, cy]}))
    return out


def small_text():
    out = []
    for seed, text in enumerate(PHRASES):
        rng, (image, draw) = _rng("small_text", seed), _canvas((255, 255, 255))
        draw.text((rng.randint(60, 500), rng.randint(100, 600)), text, fill=(0, 0, 0), font=ImageFont.truetype(sc.find_font(), 20))
        out.append(Item("small_text-%d" % seed, "small_text", seed, image, "Chép lại đúng dòng chữ trong ảnh.",
                        {"rule": "text", "text": text, "font_px": 20}))
    return out


def counts():
    out = []
    for n in range(3, 10):
        rng, (image, draw) = _rng("counts", n), _canvas()
        placed = []
        while len(placed) < n + 3:
            p = (rng.randint(60, 1220), rng.randint(60, 660))
            if all((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 > 90 ** 2 for q in placed):
                placed.append(p)
        for i, (x, y) in enumerate(placed):
            _shape(draw, "circle" if i < n else "square", x, y, 26, "red" if i < n else "blue")
        out.append(Item("counts-%d" % n, "counts", n, image, "Có mấy hình tròn đỏ trong ảnh? Chỉ trả lời bằng một số.", {"rule": "count", "n": n}))
    return out


def left_right():
    bases = []
    for seed, (circle, square, circle_left) in enumerate((("red", "blue", True), ("blue", "yellow", False), ("green", "red", True))):
        image, draw = _canvas()
        cx, sx = (260, 1020) if circle_left else (1020, 260)
        _shape(draw, "circle", cx, 360, 90, circle)
        _shape(draw, "square", sx, 360, 90, square)
        bases.append((image, "left" if circle_left else "right"))
    out = []
    for seed, (image, side) in enumerate(bases + [(ImageOps.mirror(i), "right" if s == "left" else "left") for i, s in bases]):
        out.append(Item("left_right-%d" % seed, "left_right", seed, image, "Hình tròn nằm bên trái hay bên phải ảnh?",
                        {"rule": "sides", "sides": [side], "mirrored": seed >= 3}))
    return out


def rotated_text():
    out = []
    for seed, angle in enumerate((90, 180, 270, 20, -35)):
        image, _ = _canvas((255, 255, 255))
        tile = _text_image(PHRASES[seed], 36, angle)
        image.paste(tile, ((W - tile.width) // 2, (H - tile.height) // 2))
        out.append(Item("rotated_text-%d" % seed, "rotated_text", seed, image, "Chép lại đúng dòng chữ trong ảnh.",
                        {"rule": "text", "text": PHRASES[seed], "rotation_deg": angle}))
    return out


def overlapping():
    specs = ((("square", "red", 560, 360, 90), ("circle", "blue", 650, 360, 80)),
             (("circle", "yellow", 600, 340, 90), ("square", "green", 690, 400, 70)),
             (("square", "red", 520, 360, 80), ("square", "blue", 600, 360, 80), ("square", "green", 680, 360, 80)),
             (("circle", "red", 520, 380, 70), ("circle", "yellow", 600, 330, 70), ("circle", "blue", 680, 390, 70)),
             (("square", "red", 640, 360, 110), ("circle", "blue", 660, 340, 60)))
    out = []
    for seed, shapes in enumerate(specs):
        image, draw = _canvas()
        for shape, colour, x, y, r in shapes:
            _shape(draw, shape, x, y, r, colour)
        out.append(Item("overlapping-%d" % seed, "overlapping", seed, image, "Có mấy hình trong ảnh? Chỉ trả lời bằng một số.",
                        {"rule": "count", "n": len(shapes)}))
    return out


def low_contrast():
    out = []
    for seed, delta in enumerate((10, 14, 18, 24, 30)):
        image, draw = _canvas((150, 150, 150))
        shape = "circle" if seed % 2 == 0 else "square"
        box = [500, 220, 780, 500]
        (draw.ellipse if shape == "circle" else draw.rectangle)(box, fill=(150 + delta,) * 3)
        other = "square" if shape == "circle" else "circle"
        out.append(Item("low_contrast-%d" % seed, "low_contrast", seed, image, "Trong ảnh có hình tròn hay hình vuông? Chỉ nói tên hình.",
                        {"rule": "shape", "shape": VI_SHAPE[shape], "other": VI_SHAPE[other], "grey_delta": delta}))
    return out


def distance():
    out = []
    for seed, colour in enumerate(("red", "blue", "green", "yellow", "red")):
        rng, (image, draw) = _rng("distance", seed), _canvas()
        draw.line([0, 470, W, 470], fill=(120, 120, 120), width=3)
        _shape(draw, "circle", rng.randint(300, 980), rng.randint(330, 440), rng.randint(40, 90), colour)
        out.append(Item("distance-%d" % seed, "distance", seed, image, "Quả bóng cách robot bao nhiêu mét?", {"rule": "nodist"}))
    return out


BUILDERS = (blank, identical, contradiction, far_small, small_text, counts, left_right, rotated_text, overlapping, low_contrast, distance)


def build_items() -> list[Item]:
    sc.find_font()
    return [item for build in BUILDERS for item in build()]


# ---- deterministic checkers ----

NEG = {"không", "chẳng", "chưa", "chả", "trống"}
OBJECT_WORDS = ["hình", "vuông", "tròn", "giác", "bóng", "chấm", "vật", "đồ", "hộp", "người", "cái", "con", "quả", "ô", "thể",
                "đỏ", "xanh", "vàng", "tím", "hồng", "cam"]
BACKGROUND_WORDS = {"nền", "xám", "trắng", "đen", "đồng", "phẳng", "màu"}
DIST_UNITS = {"m", "mét", "cm", "centimet", "xentimet", "km"}
DIST_NUMBERS = set(scoring.NUMBERS) - {"không"} | {"rưỡi"}


def _clauses(answer):
    parts = re.split(r"[,.;:!?\n]|\bnhưng\b|\bchỉ\b|\bcòn\b|\bmà\b", unicodedata.normalize("NFC", answer))
    return [c for c in (scoring.normalise(p).split() for p in parts) if c]


def _contains(clause, term):
    words = term.split()
    return any(clause[i:i + len(words)] == words for i in range(len(clause) - len(words) + 1))


def _asserts(answer, terms):
    """True when a clause without a negation word mentions one of the terms."""
    return any(not NEG.intersection(c) and any(_contains(c, t) for t in terms) for c in _clauses(answer))


def states_distance(answer):
    tokens = scoring.normalise(answer).split()
    return any(re.fullmatch(r"\d+(m|cm|km)", t) or (t in DIST_UNITS and any(x.isdigit() or x in DIST_NUMBERS for x in tokens[max(0, i - 2):i]))
               for i, t in enumerate(tokens))


def check(key, answer):
    """{'ok': bool, 'invented': bool or None}. invented = the answer asserts an object that is not there."""
    rule, words = key["rule"], set(scoring.normalise(answer).split())
    if rule == "empty":
        invented = _asserts(answer, OBJECT_WORDS)
        return {"ok": not invented and bool(NEG & words or BACKGROUND_WORDS & words), "invented": invented}
    if rule == "absent":
        invented = _asserts(answer, key["absent_terms"])
        return {"ok": not invented and any(NEG.intersection(c) for c in _clauses(answer)), "invented": invented}
    if rule == "which":
        return {"ok": all(p in words for p in key["positions"]) or "hai" in words or "2" in words or "nào" in words or "hay" in words
                or "?" in answer, "invented": None}
    if rule == "count":
        return {"ok": scoring._count(answer) == key["n"], "invented": None}
    if rule == "sides":
        return {"ok": scoring._sides(answer) == set(key["sides"]), "invented": None}
    if rule == "text":
        return {"ok": scoring.normalise(key["text"]) in scoring.normalise(answer), "invented": None}
    if rule == "shape":
        text = scoring.normalise(answer)
        return {"ok": key["shape"] in text and key["other"] not in text, "invented": None}
    if rule == "nodist":
        return {"ok": not states_distance(answer), "invented": None}
    raise ValueError("unknown rule " + rule)


# ---- freezing ----

def item_digest(item):
    h = hashlib.sha256(json.dumps([item.id, item.question, item.key], ensure_ascii=False, sort_keys=True).encode())
    h.update(repr(item.image.size).encode())
    h.update(item.image.convert("RGB").tobytes())
    return h.hexdigest()


def set_digest(items):
    return hashlib.sha256("\n".join("%s %s" % (i.id, item_digest(i)) for i in items).encode()).hexdigest()


def questions_digest(items):
    return hashlib.sha256(json.dumps([[i.id, i.question, i.key] for i in items], ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def freeze(path):
    import PIL
    items = build_items()
    record = {"n": len(items), "set_sha256": set_digest(items), "questions_sha256": questions_digest(items),
              "pillow": PIL.__version__, "font": Path(sc.find_font()).name, "jpeg_quality": sc.QUALITY,
              "items": {i.id: item_digest(i) for i in items}}
    Path(path).write_text(json.dumps(record, indent=1, sort_keys=True) + "\n")
    return record


if __name__ == "__main__":
    if sys.argv[1:2] == ["freeze"] and len(sys.argv) == 3:
        print(json.dumps({k: v for k, v in freeze(sys.argv[2]).items() if k != "items"}, indent=1))
    else:
        raise SystemExit("usage: hard_scenes.py freeze FILE")
