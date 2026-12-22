"""Pick the public pictures for counting people and fingers (T027). Pictures stay outside Git; only ids are committed.

    vision_fetch.py OUT        writes OUT/{dev,sealed}/*.jpg, OUT/{dev,sealed}.json

Sources: COCO val2017 (only pictures whose own licence is CC BY, CC BY-SA, no known restriction or US government) and the HaGRID
sample of cj-mills (CC BY-SA 4.0, adults who took part for that purpose). COCO pictures whose captions speak of children are left out.
The two splits share no picture, and no person of HaGRID. Nobody looks at `sealed` before the configuration is frozen.
Both archives are read by byte range, so only the chosen pictures are downloaded.
"""
import io
import json
import random
import re
import sys
import urllib.request
import zipfile
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

COCO = "http://images.cocodataset.org/annotations/annotations_trainval2017.zip"
HAGRID = ("https://huggingface.co/datasets/cj-mills/hagrid-sample-30k-384p/resolve/"
          "40b00da827c57b98efb5bc73f5abf49307c713d4/hagrid-sample-30k-384p.zip")
OPEN = {4, 5, 7, 8}
CHILD = re.compile(r"\b(?:child|children|kid|kids|boy|boys|girl|girls|baby|babies|toddler|infant|son|daughter|teen\w*|little league|school)\b", re.I)
PERSON = re.compile(r"\b(?:man|men|woman|women|person|people|lady|guy|player|rider|skier|surfer|someone|crowd|he|she|his|her|hand|hands)\b", re.I)
FINGERS = {"fist": 0, "one": 1, "peace": 2, "two_up": 2, "three": 3, "three2": 3, "four": 4, "palm": 5, "stop": 5}
PER_COUNT = 8


class Remote(io.RawIOBase):
    """A read-only file over HTTP ranges with a small read-ahead, enough for zipfile."""

    def __init__(self, url):
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Range": "bytes=0-0"}), timeout=60) as r:
            self.url, self.size = r.url, int(r.headers["Content-Range"].split("/")[1])
        self.at, self.start, self.data = 0, 0, b""

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self.at

    def seek(self, offset, whence=0):
        self.at = offset + (0, self.at, self.size)[whence]
        return self.at

    def read(self, n=-1):
        n = self.size - self.at if n < 0 else min(n, self.size - self.at)
        if n <= 0:
            return b""
        if not (self.start <= self.at and self.at + n <= self.start + len(self.data)):
            end = min(self.size, self.at + max(n, 1 << 18)) - 1
            request = urllib.request.Request(self.url, headers={"Range": "bytes=%d-%d" % (self.at, end)})
            with urllib.request.urlopen(request, timeout=120) as r:
                self.start, self.data = self.at, r.read()
        out = self.data[self.at - self.start:][:n]
        self.at += len(out)
        return out


def overlap(a, b):
    w = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    h = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    return max(0, w) * max(0, h) / min(a[2] * a[3], b[2] * b[3])


def coco(rng):
    archive = zipfile.ZipFile(Remote(COCO))
    boxes = json.loads(archive.read("annotations/instances_val2017.json"))
    texts = defaultdict(str)
    for c in json.loads(archive.read("annotations/captions_val2017.json"))["annotations"]:
        texts[c["image_id"]] += " " + c["caption"]
    people = defaultdict(list)
    for a in boxes["annotations"]:
        if a["category_id"] == 1:
            people[a["image_id"]].append(a)
    groups = defaultdict(list)
    for image in sorted(boxes["images"], key=lambda i: i["id"]):
        text, found = texts[image["id"]], people[image["id"]]
        if image["license"] not in OPEN or CHILD.search(text) or any(a["iscrowd"] for a in found):
            continue
        area = image["width"] * image["height"]
        share = [a["bbox"][2] * a["bbox"][3] / area for a in found]
        covered = any(overlap(a["bbox"], b["bbox"]) > .3 for i, a in enumerate(found) for b in found[:i])
        if not found and not PERSON.search(text):
            groups["absent"].append((image, 0))
        elif 1 <= len(found) <= 6 and min(share) > .02 and not covered:
            groups["clear%d" % min(len(found), 3)].append((image, len(found)))
        elif 2 <= len(found) <= 8 and min(share) > .004:
            groups["hard"].append((image, len(found)))
    for group, want in (("absent", 30), ("clear1", 14), ("clear2", 12), ("clear3", 12), ("hard", 24)):
        rng.shuffle(groups[group])
        for split, chosen in (("dev", groups[group][:want]), ("sealed", groups[group][want:2 * want])):
            for image, count in chosen:
                raw = urllib.request.urlopen(image["coco_url"].replace("https", "http"), timeout=60).read()
                yield split, "coco%012d" % image["id"], "people", group[:5] if group.startswith("clear") else group, count, "scene%d" % image["id"], raw


def jpeg(frame):
    return cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 95])[1].tobytes()


def hagrid(rng):
    archive = zipfile.ZipFile(Remote(HAGRID))
    names = {Path(n).stem: n for n in archive.namelist() if n.endswith(".jpg")}
    rows = defaultdict(list)
    for name in sorted(n for n in archive.namelist() if n.endswith(".json")):
        gesture = Path(name).stem
        if gesture in FINGERS:
            for key, a in sorted(json.loads(archive.read(name)).items()):
                if key in names and a["labels"] == [gesture]:  # a second visible hand has no finger count
                    rows[FINGERS[gesture]].append((key, a))
    side, used = {}, defaultdict(int)
    for count in sorted(rows):
        rng.shuffle(rows[count])
        left = {"dev": PER_COUNT, "sealed": PER_COUNT}
        for key, a in rows[count]:
            if not any(left.values()):
                break
            who = a["user_id"]
            split = side.get(who) or max(left, key=left.get)
            if not left[split] or used[who] >= 2:
                continue
            side[who], left[split] = split, left[split] - 1
            used[who] += 1
            raw = archive.read(names[key])
            yield split, "hagrid-" + key, "fingers", "one_hand", count, who, raw
            frame = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
            h, w = frame.shape[:2]
            x, y, bw, bh = a["bboxes"][0]
            x0, y0, x1, y1 = int(x * w), int(y * h), int((x + bw) * w), int((y + bh) * h)
            if left[split] % 4 == 0:  # the finger side of the hand is behind something
                hidden = frame.copy()
                hidden[max(0, y0 - 4):(y0 + 2 * y1) // 3, max(0, x0 - 4):x1 + 4] = 96
                yield split, "hagrid-%s-hidden" % key, "fingers", "hidden", None, who, jpeg(hidden)
            if left[split] % 4 == 1:  # a loose hand is no reason to count a person
                pad = int(.15 * max(x1 - x0, y1 - y0))
                crop = frame[max(0, y0 - pad):y1 + pad, max(0, x0 - pad):x1 + pad]
                yield split, "hagrid-%s-loose" % key, "people", "loose_hand", None, who, jpeg(cv2.resize(crop, None, fx=3, fy=3))
            if left[split] % 4 == 2 and y0 > .35 * h:
                yield split, "hagrid-%s-nohand" % key, "fingers", "no_hand", None, who, jpeg(frame[:int(y0 - .02 * h)])


def main(out):
    rng, rows = random.Random(20261222), {"dev": [], "sealed": []}
    for split in rows:
        (out / split).mkdir(parents=True)
    for source in (hagrid, coco):
        for split, name, kind, group, count, cluster, raw in source(rng):
            (out / split / (name + ".jpg")).write_bytes(raw)
            rows[split].append({"id": name, "kind": kind, "group": group, "count": count, "cluster": cluster})
    for split, items in rows.items():
        (out / (split + ".json")).write_text(json.dumps(items, indent=0), encoding="utf-8")
        table = defaultdict(int)
        for r in items:
            table[r["kind"], r["group"]] += 1
        print(split, len(items), dict(table))
    assert not {r["cluster"] for r in rows["dev"]} & {r["cluster"] for r in rows["sealed"]}


if __name__ == "__main__":
    main(Path(sys.argv[1]))
