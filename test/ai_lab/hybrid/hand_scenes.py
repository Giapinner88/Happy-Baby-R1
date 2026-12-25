"""Composed pictures for counting fingers and reading numbers: what the camera of the robot sees at 0.7 to 3 m. Nothing here goes into Git.

    python -m hybrid.hand_scenes DATA OUT   needs cv2, Pillow and the network; writes OUT/{dev,sealed}/*.jpg and OUT/{dev,sealed}.json

DATA is what vision_fetch.py wrote. A person of HaGRID (CC BY-SA 4.0) is scaled to the size that they have at a distance and put on a COCO picture without people (open licences). The camera has
1280x720 pixels over 110 degrees, so 9 cm from the wrist to the middle knuckle are 40 pixels at 1 m. Digits are drawn with free fonts or with
MNIST (MIT). Dev scenes come from dev pictures and sealed ones from sealed pictures, so no person is on both sides. There are no scenes with two
hands of one person: a pasted second hand hangs in the air and says nothing about real ones. Composed pictures show what the rules do with sizes,
sides and numbers. They are no field test.
"""
import gzip
import json
import random
import sys
import urllib.request
import zipfile
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .vision_fetch import FINGERS, HAGRID, Remote

WIDTH, HEIGHT, PALM_1M = 1280, 720, 40.
FAR = (.7, 1., 1.5, 2., 3.)
MNIST = "https://storage.googleapis.com/cvdf-datasets/mnist/%s"
FONTS = ("dejavu/DejaVuSans.ttf", "dejavu/DejaVuSans-Bold.ttf", "liberation/LiberationSans-Regular.ttf", "dejavu/DejaVuSerif-Bold.ttf",
         "liberation/LiberationSerif-Regular.ttf", "liberation/LiberationSans-Bold.ttf")


def boxes_of(ids):
    archive, out = zipfile.ZipFile(Remote(HAGRID)), {}
    for name in archive.namelist():
        if name.endswith(".json") and Path(name).stem in FINGERS:
            for key, a in json.loads(archive.read(name)).items():
                if key in ids:
                    out[key] = a["bboxes"][0]
    return out


def mnist():
    def get(name):
        return gzip.decompress(urllib.request.urlopen(MNIST % name, timeout=120).read())
    images = np.frombuffer(get("t10k-images-idx3-ubyte.gz"), np.uint8, offset=16).reshape(-1, 28, 28)
    return images, np.frombuffer(get("t10k-labels-idx1-ubyte.gz"), np.uint8, offset=8)


class Maker:
    def __init__(self, data, split, boxes, digits, rng):
        self.rng, self.digits = rng, digits
        items = json.loads((data / (split + ".json")).read_text(encoding="utf-8"))

        def read(item):
            return cv2.imread(str(data / split / (item["id"] + ".jpg")))
        self.hands, self.rooms = [], [read(i) for i in items if i["group"] == "absent"]
        for item in items:
            if item["group"] == "one_hand":
                frame = read(item)
                h, w = frame.shape[:2]
                x, y, bw, bh = boxes[item["id"].removeprefix("hagrid-")]
                self.hands.append({"frame": frame, "box": (x * w, y * h, (x + bw) * w, (y + bh) * h), "count": item["count"], "who": item["cluster"],
                                   # a fist is as long as the palm, stretched fingers make the box nearly twice as long
                                   "palm": bh * h * (.8 if item["count"] == 0 else .5)})

    def room(self):
        room = self.rng.choice(self.rooms)
        scale = max(WIDTH / room.shape[1], HEIGHT / room.shape[0])
        big = cv2.resize(room, None, fx=scale + .01, fy=scale + .01)
        return big[:HEIGHT, :WIDTH].copy()

    def put(self, canvas, person, metres, middle, top=None):
        """The person at this distance. Returns the scale and the corner."""
        scale = PALM_1M / metres / person["palm"]
        small = cv2.resize(person["frame"], None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
        h, w = small.shape[:2]
        x = int(max(0, min(WIDTH - w, middle - w / 2))) if w < WIDTH else 0
        y = int(max(0, min(HEIGHT - h, HEIGHT * .45 - h / 2 if top is None else top))) if h < HEIGHT else 0
        part = small[:HEIGHT - y, :WIDTH - x]
        canvas[y:y + part.shape[0], x:x + part.shape[1]] = part
        return scale, x, y

    def one(self, person, metres):
        canvas = self.room()
        self.put(canvas, person, metres, self.rng.uniform(.3, .7) * WIDTH)
        return canvas

    def paper(self, text, written, size):
        """A sheet with a number, `size` pixels high: (picture, mask), tilted."""
        rng, S = self.rng, 400
        width = int(S * (.75 if len(text) < 3 else 1.35))
        sheet = Image.new("L", (width, S), rng.randint(225, 250))
        if written:
            images, labels = self.digits
            each = int(min(S * .75, width * .9 / len(text)))
            for i, digit in enumerate(text):
                pick = images[rng.choice(np.flatnonzero(labels == int(digit)).tolist())]
                ink = Image.fromarray(pick).resize((each, each), Image.Resampling.BICUBIC).point(lambda v: min(255, int(v * 1.6)))
                sheet.paste(rng.randint(10, 60), (int((width - each * len(text)) / 2 + i * each * .92), (S - each) // 2), ink)
        else:
            font = ImageFont.truetype("/usr/share/fonts/truetype/" + rng.choice(FONTS), int(min(S * .8, width * 1.45 / max(1, len(text)))))
            ImageDraw.Draw(sheet).text((width / 2, S / 2), text, rng.randint(0, 40), font, anchor="mm")
        h = size
        w = size * width / S
        turn, lean = np.radians(rng.uniform(-22, 22)), rng.uniform(-.15, .15)
        corners = np.array([[-w / 2, -h / 2 * (1 + lean)], [w / 2, -h / 2 * (1 - lean)], [w / 2, h / 2 * (1 - lean)], [-w / 2, h / 2 * (1 + lean)]])
        corners = corners @ np.array([[np.cos(turn), np.sin(turn)], [-np.sin(turn), np.cos(turn)]])
        side = int(1.5 * max(w, h)) + 4
        matrix = cv2.getPerspectiveTransform(np.float32([[0, 0], [width, 0], [width, S], [0, S]]), np.float32(corners + side / 2))
        gray = np.asarray(sheet)
        shade = .75 + .2 * rng.random()
        flat = cv2.warpPerspective(gray, matrix, (side, side), flags=cv2.INTER_AREA)
        mask = cv2.warpPerspective(np.full_like(gray, 255), matrix, (side, side), flags=cv2.INTER_AREA)
        return cv2.merge([flat] * 3) * np.array([.96, .99, 1.]) * shade, mask[..., None] / 255.

    def holds(self, person, metres, text, written):
        """A sheet of about 21 cm in front of the raised hand, whose lower part stays visible."""
        canvas = self.room()
        scale, x, y = self.put(canvas, person, metres, self.rng.uniform(.35, .65) * WIDTH)
        size = max(8, PALM_1M / .09 * .24 / metres)
        sheet, mask = self.paper(text, written, size)
        x0, y0, x1, y1 = person["box"]
        cx, cy = x + scale * (x0 + x1) / 2, y + scale * (y0 + .75 * (y1 - y0)) - .5 * size
        side = sheet.shape[0]
        left = int(max(0, min(WIDTH - side, cx - side / 2)))
        top = int(max(0, min(HEIGHT - side, cy - side / 2)))
        spot = canvas[top:top + side, left:left + side]
        spot[...] = (spot * (1 - mask) + sheet * mask).astype(np.uint8)
        return canvas

    def finish(self, canvas):
        """The softness, the noise and the JPEG of a camera."""
        canvas = cv2.GaussianBlur(canvas, (0, 0), self.rng.uniform(.4, .8))
        noise = np.random.default_rng(self.rng.randrange(1 << 30)).normal(0, 2.5, canvas.shape)
        return cv2.imencode(".jpg", np.clip(canvas + noise, 0, 255).astype(np.uint8), [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()

    def scenes(self):
        """(group, what is right: a count, a number as text, or None, picture)"""
        rng = self.rng
        for metres in FAR:
            for person in self.hands:
                yield "one_%.1fm" % metres, person["count"], self.one(person, metres)
        for kind in ("one_shows", "nearer_shows", "both_show"):
            for person in self.hands[1::2]:
                other = rng.choice([h for h in self.hands if h["who"] != person["who"]])
                canvas, near = self.room(), {"nearer_shows": .8}.get(kind, 1.2)
                sides = rng.sample((.27, .73), 2)
                if kind == "one_shows":
                    x0, _, x1, _ = other["box"]  # the side of the body without the hand
                    frame = other["frame"]
                    other = dict(other, frame=frame[:, :int(x0)] if x0 > frame.shape[1] - x1 else frame[:, int(x1):])
                self.put(canvas, other, {"nearer_shows": 1.9}.get(kind, 1.2), sides[1] * WIDTH)
                self.put(canvas, person, near, sides[0] * WIDTH)
                yield "people_" + kind, None if kind == "both_show" else person["count"], canvas
        fists = [h for h in self.hands if h["count"] in (0, 1, 5)]
        for written in (False, True):
            for length in (1, 2, 3, 4):
                for i in range(18):
                    text = str(rng.randint(10 ** (length - 1) if length > 1 else 0, 10 ** length - 1))
                    metres = (.7, 1., 1.5)[i % 3]
                    yield "number_%s_%d_%.1fm" % ("written" if written else "printed", length, metres), text, self.holds(rng.choice(fists), metres, text, written)
        for i in range(12):
            yield "number_blank", None, self.holds(rng.choice(fists), (1., 1.5)[i % 2], "", False)


def main(data, out):
    rows = {split: json.loads((data / (split + ".json")).read_text(encoding="utf-8")) for split in ("dev", "sealed")}
    boxes = boxes_of({i["id"].removeprefix("hagrid-") for items in rows.values() for i in items if i["group"] == "one_hand"})
    images, labels = mnist()
    half = len(labels) // 2  # the two halves of the test set come from different writers
    for split, part in (("dev", slice(0, half)), ("sealed", slice(half, None))):
        (out / split).mkdir(parents=True, exist_ok=True)
        maker = Maker(data, split, boxes, (images[part], labels[part]), random.Random("scenes-" + split))
        listed = []
        for number, (group, right, canvas) in enumerate(maker.scenes()):
            name = "%s-%03d" % (group, number)
            (out / split / (name + ".jpg")).write_bytes(maker.finish(canvas))
            listed.append({"id": name, "group": group, "right": right})
        (out / (split + ".json")).write_text(json.dumps(listed, indent=0), encoding="utf-8")
        print(split, len(listed))


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:3]))
