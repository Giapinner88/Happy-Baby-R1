"""Development and sealed cases, and the order of the branches (T010). Standard library only.

A case is a dict: id, group, family (intent family), scene, person, text (str or list of str), plus anything else
(answers, expected tools). family, scene and person are optional but at least one is needed. Cases that share any of
them, directly or through a third case, go to the same side.

The manifest goes into Git and holds ids only. The salt of its hash stays outside Git, so that a sealed question
cannot be confirmed by guessing it and hashing.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import re
import unicodedata
from pathlib import Path
from typing import NamedTuple

CLUSTERS = ("family", "scene", "person")
SIDES = ("dev", "sealed")
ROW = ("id", "group", *CLUSTERS)
PLAIN = re.compile(r"[A-Za-z0-9_.-]{1,64}")  # an id cannot carry a sentence into the manifest
# Two Latin squares: three repeats put every branch once in every place, six cases use all six orders.
ORDERS = (((0, 1, 2), (1, 2, 0), (2, 0, 1)), ((0, 2, 1), (2, 1, 0), (1, 0, 2)))


class Report(NamedTuple):
    problems: list  # empty means the file matches and nothing leaks
    notes: list  # same words about different scenes: listed for a person to judge


def skeleton(text):
    """What is left of a sentence without accents, digits and punctuation."""
    whole = " ".join(text) if isinstance(text, list) else text
    plain = unicodedata.normalize("NFD", whole.casefold().replace("đ", "d"))
    words = "".join(c if c.isalpha() else " " for c in plain if not unicodedata.combining(c)).split()
    # a sentence of digits only keeps them, or every sum would be the same sentence
    return " ".join(words) or "".join(whole.split()).casefold()


def freeze(cases, seed, salt):
    """The manifest. Half of every group goes to each side, as near as whole clusters allow. The same input gives the same result."""
    _salted(salt)
    cases = sorted(_valid(cases), key=lambda c: c["id"])
    parent = {c["id"]: c["id"] for c in cases}

    def root(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    first = {}
    for c in cases:
        for kind in CLUSTERS:
            if c.get(kind):
                parent[root(c["id"])] = root(first.setdefault((kind, c[kind]), c["id"]))
    for one, two in _twins(cases):
        if not _other_scene(one, two):
            parent[root(one["id"])] = root(two["id"])
    parts = {}
    for c in cases:
        parts.setdefault(root(c["id"]), []).append(c)

    def shuffled(part):
        return hashlib.sha256(("%d:%s" % (seed, part[0]["id"])).encode()).hexdigest()

    lead, side_of = {}, {}  # lead: sealed minus dev, for each group
    for part in sorted(parts.values(), key=lambda p: (-len(p), shuffled(p))):  # large clusters first balance better
        counts = {g: sum(c["group"] == g for c in part) for g in {c["group"] for c in part}}
        cost = [sum(abs(lead.get(g, 0) + sign * n) for g, n in counts.items()) for sign in (-1, 1)]
        side = cost.index(min(cost)) if cost[0] != cost[1] else int(shuffled(part)[-1], 16) % 2
        for g, n in counts.items():
            lead[g] = lead.get(g, 0) + (n if side else -n)
        side_of.update({c["id"]: SIDES[side] for c in part})
    for group in sorted({c["group"] for c in cases}):
        if {side_of[c["id"]] for c in cases if c["group"] == group} != set(SIDES):
            raise ValueError("group %s cannot be split: its cases hang together in one cluster" % group)
    manifest = {"version": 1, "seed": seed}
    for side in SIDES:
        manifest[side] = [{k: c.get(k) for k in ROW} for c in cases if side_of[c["id"]] == side]
    manifest["sha256"] = _digest([c for c in cases if side_of[c["id"]] == "sealed"], salt)
    return manifest


def check(manifest, cases, salt):
    """Does the case file (both sides) match the manifest, and does anything leak from one side to the other?"""
    _salted(salt)
    problems, notes, by_id = [], [], {}
    for c in cases:
        if c["id"] in by_id:
            problems.append("duplicate id in the case file: %s" % c["id"])
        by_id[c["id"]] = c
    rows = [(side, row) for side in SIDES for row in manifest[side]]
    side_of = {row["id"]: side for side, row in rows}
    if len(side_of) != len(rows):
        problems.append("duplicate id in the manifest")
    problems += ["missing from the case file: %s" % i for i in sorted(set(side_of) - set(by_id))]
    problems += ["unknown to the manifest: %s" % i for i in sorted(set(by_id) - set(side_of))]
    for _, row in rows:
        c = by_id.get(row["id"])
        if c and any(c.get(k) != row[k] for k in ROW):
            problems.append("group or cluster changed: %s" % row["id"])
    for kind in CLUSTERS:
        both = set.intersection(*({row[kind] for side, row in rows if side == s and row[kind]} for s in SIDES))
        problems += ["leak: %s %s is on both sides" % (kind, name) for name in sorted(both)]
    sealed = [by_id[i] for i, side in sorted(side_of.items()) if side == "sealed" and i in by_id]
    if _digest(sealed, salt) != manifest["sha256"]:
        problems.append("sealed content differs from the manifest, or the salt is not its own")
    known = sorted((c for c in by_id.values() if c["id"] in side_of), key=lambda c: c["id"])
    for one, two in _twins(known):
        if side_of[one["id"]] != side_of[two["id"]]:
            found = "near duplicate across the splits: %s and %s" % (one["id"], two["id"])
            (notes if _other_scene(one, two) else problems).append(found)
    return Report(problems, notes)


def open_sealed(manifest, cases, salt, log, reason):
    """The sealed cases and how many times this set has now been opened. The line is written before they are returned."""
    if not reason.strip():
        raise ValueError("say why the sealed set is opened")
    cases = list(cases)
    report = check(manifest, cases, salt)
    if report.problems:
        raise ValueError("not opened: " + "; ".join(report.problems))
    log = Path(log)
    before = log.read_text(encoding="utf-8").count(manifest["sha256"]) if log.exists() else 0
    line = {"at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), "sha256": manifest["sha256"],
            "opening": before + 1, "reason": reason}
    with log.open("a", encoding="utf-8") as out:
        out.write(json.dumps(line, ensure_ascii=False) + "\n")
    wanted = {row["id"] for row in manifest["sealed"]}
    return [c for c in cases if c["id"] in wanted], before + 1


def orders(cases, repeats, branches=("A", "B", "C")):
    """(case id, repeat) -> the order in which the branches run, rotated inside each group."""
    if len(branches) != 3:
        raise ValueError("the rotation is made for three branches")
    cases, out = list(cases), {}
    for group in sorted({c["group"] for c in cases}):
        for rank, name in enumerate(sorted(c["id"] for c in cases if c["group"] == group)):
            square = ORDERS[rank // 3 % 2]
            for repeat in range(repeats):
                out[(name, repeat)] = tuple(branches[i] for i in square[(rank + repeat) % 3])
    return out


def _valid(cases):
    cases = list(cases)
    if not cases or len({c["id"] for c in cases}) != len(cases):
        raise ValueError("no cases, or an id twice")
    for c in cases:
        names = [c["id"], c["group"], *(c[k] for k in CLUSTERS if c.get(k))]
        if not all(isinstance(n, str) and PLAIN.fullmatch(n) for n in names):
            raise ValueError("ids are short plain names: %r" % (c["id"],))
        if len(names) == 2:
            raise ValueError("case %s has no family, scene or person" % c["id"])
        if not skeleton(c["text"]):
            raise ValueError("case %s has no text" % c["id"])
    return cases


def _twins(cases):
    seen = {}
    for c in cases:
        for other in seen.setdefault(skeleton(c["text"]), []):
            yield other, c
        seen[skeleton(c["text"])].append(c)


def _other_scene(one, two):
    """The same question about two different pictures is two items; the scene cluster guards the picture itself."""
    return bool(one.get("scene") and two.get("scene") and one["scene"] != two["scene"])


def _digest(cases, salt):
    body = json.dumps(sorted(cases, key=lambda c: c["id"]), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(salt + body.encode("utf-8")).hexdigest()


def _salted(salt):
    if not isinstance(salt, bytes) or len(salt) < 16:
        raise ValueError("the salt is at least 16 random bytes")
