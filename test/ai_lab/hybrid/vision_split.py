"""The committed manifest of the public vision pictures, and its check (T027). Standard library only.

    python -m hybrid.vision_split build DATA SALT     writes hybrid/vision_manifest.json
    python -m hybrid.vision_split check DATA SALT

DATA is what vision_fetch.py wrote: {dev,sealed}.json and the pictures. The split was made there; this freezes it with
splits.py. The manifest holds ids and salted hashes only. The salt stays outside Git and is made on the first build.
A sealed picture is read as bytes to hash it, never shown.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

from . import splits

MANIFEST = Path(__file__).with_name("vision_manifest.json")
SEED = 20261222  # the one vision_fetch.py shuffled with
LETTERS = str.maketrans("0123456789", "ghijklmnop")  # splits compares the letters of a text, a digest keeps all of it


def read_salt(path, make=False):
    path = Path(path)
    if make and not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            out.write(os.urandom(32))
    return path.read_bytes()


def load(data, salt):
    """side -> cases in the form splits.py takes. `text` stands for the picture itself, so the manifest binds its bytes."""
    data, sides = Path(data), {}
    for side in splits.SIDES:
        sides[side] = []
        for item in json.loads((data / (side + ".json")).read_text(encoding="utf-8")):
            picture = data / side / (item["id"] + ".jpg")
            cluster = "c" + hashlib.sha256(salt + item["cluster"].encode("utf-8")).hexdigest()[:16]
            sides[side].append({
                "id": item["id"], "group": "%s.%s" % (item["kind"], item["group"]), "kind": item["kind"],
                "count": item["count"], "text": hashlib.sha256(picture.read_bytes()).hexdigest().translate(LETTERS),
                # one HaGRID person or one COCO picture
                ("person" if item["id"].startswith("hagrid-") else "scene"): cluster})
    return sides


def build(sides, salt):
    manifest = {"version": 1, "seed": SEED}
    for side in splits.SIDES:
        manifest[side] = [{k: case.get(k) for k in splits.ROW} for case in sorted(sides[side], key=lambda c: c["id"])]
    manifest["sha256"] = splits._digest(sides["sealed"], salt)  # the digest splits.check compares with
    return manifest


def check(manifest, sides, salt):
    """Problems, empty when the files match the manifest and no picture or cluster is on both sides."""
    cases = [case for side in splits.SIDES for case in sides[side]]
    report = splits.check(manifest, cases, salt)
    listed = {row["id"]: side for side in splits.SIDES for row in manifest[side]}
    moved = ["on the other side than the manifest says: %s" % case["id"]
             for side in splits.SIDES for case in sides[side] if listed.get(case["id"], side) != side]
    return report.problems + moved


def dump(manifest, path):
    rows = {side: ",\n".join(json.dumps(row, sort_keys=True) for row in manifest[side]) for side in splits.SIDES}
    text = '{"version": %d, "seed": %d, "sha256": "%s",\n"dev": [\n%s\n],\n"sealed": [\n%s\n]}\n' % (
        manifest["version"], manifest["seed"], manifest["sha256"], rows["dev"], rows["sealed"])
    Path(path).write_text(text, encoding="utf-8")


def main(argv):
    action, data, salt_path = argv
    salt = read_salt(salt_path, make=action == "build")
    sides = load(data, salt)
    if action == "build":
        dump(build(sides, salt), MANIFEST)
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    problems = check(manifest, sides, salt)
    for side in splits.SIDES:
        groups = {}
        for row in manifest[side]:
            groups[row["group"]] = groups.get(row["group"], 0) + 1
        clusters = {row["person"] or row["scene"] for row in manifest[side]}
        print(side, len(manifest[side]), "pictures", len(clusters), "clusters", dict(sorted(groups.items())))
    print("problems:", problems or "none")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
