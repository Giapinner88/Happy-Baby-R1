"""P02 synthetic scenes with an answer key. Nothing here was measured on a robot.

This module is deliberately independent of the planner: forward kinematics, the nominal mount and the fisheye inverse
are written again (scipy rotations, a lookup table), so a planner bug cannot cancel out in the answer key.
Frames: waist_yaw_link (x forward, y left, z up) and camera_optical (x right, y down, z forward). Metres, radians.
"""
import hashlib
import json
import math
from pathlib import Path
import xml.etree.ElementTree as ET

import numpy as np
from scipy.spatial.transform import Rotation

ROOT = Path(__file__).resolve().parents[3]
URDF = ROOT / "assistant/app/assets/R1.urdf"
CALIBRATION = ROOT / "assistant/app/data/calibration/r1_camera.npz"
CONTRACT = json.loads((Path(__file__).parent / "contract.json").read_text(encoding="utf-8"))
ENVELOPE = CONTRACT["decisions"]["head_envelope_rad"]
WH = (1280, 720)
BOARD = 255  # id of every grey occluder in the id image

RGB = {"đỏ": (200, 30, 30), "cam": (235, 120, 20), "vàng": (225, 205, 30), "xanh lá": (40, 160, 60),
       "xanh dương": (30, 80, 200), "tím": (130, 50, 170), "hồng": (235, 90, 160)}
NAMES = {"ball": "quả bóng", "box": "cái hộp", "cup": "cái cốc"}
SOLVABLE = ("plain", "same_colour", "left_right", "part_hidden")
REFUSE = {"absent": ("not_found", "label_contradiction"), "ambiguous": ("ambiguous",),
          "too_hidden": ("not_found", "partial"), "out_of_view": ("not_found", "label_contradiction"),
          "beyond_yaw": ("head_envelope",), "beyond_pitch": ("head_envelope",), "bad_data": ("invalid_input",)}
RANGES = (1.0, 1.5, 2.5)
# split -> (seed, solvable scenes per type and range, refusal scenes per type)
SPLITS = {"dev": (20260201, 6, 10), "heldout": (20260202, 14, 20), "unseen": (20260203, 0, 0)}
UNSEEN = (12, 8)  # solvable per range, refusal per type (absent, ambiguous)
# P03, for the real cloud model: (type, scenes, style). Range, side and kind are balanced inside each type.
CLOUD_SEED = 20260301
CLOUD = (("plain", 18, "seen"), ("distractor", 18, "seen"), ("same_colour", 18, "seen"), ("left_right", 12, "seen"),
         ("part_hidden", 18, "seen"), ("absent", 18, "seen"), ("ambiguous", 18, "seen"),
         ("plain", 18, "unseen"), ("absent", 6, "unseen"), ("ambiguous", 6, "unseen"))
BAD_DATA = ("nan_state", "inf_state", "half_size_image", "portrait_image", "stale_state", "missing_frame",
            "wrong_base_frame", "missing_unit", "float_nan_image", "nan_clock")


# ---------------------------------------------------------------- truth geometry
def _joints():
    out = {}
    for j in ET.parse(URDF).getroot().findall("joint"):
        o, a = j.find("origin"), j.find("axis")
        if a is not None:
            out[j.get("name")] = (np.array(o.get("xyz").split(), float), np.array(o.get("rpy").split(), float),
                                  np.array(a.get("xyz").split(), float))
    return out


JOINTS = _joints()


def fk(names, angles):
    """Pose of the last child link in waist_yaw_link."""
    R, t = Rotation.identity(), np.zeros(3)
    for name, angle in zip(names, angles, strict=True):
        xyz, rpy, axis = JOINTS[name]
        t = t + R.apply(xyz)
        R = R * Rotation.from_euler("xyz", rpy) * Rotation.from_rotvec(axis * angle)
    return R.as_matrix(), t


def true_camera(pitch, yaw):
    """Nominal mount: camera at the head_yaw_link origin, looking along its +x."""
    R, t = fk(("head_pitch_joint", "head_yaw_joint"), (pitch, yaw))
    right, down, forward = -R[:, 1], -R[:, 2], R[:, 0]
    return np.column_stack([right, down, forward]), t


def needed_head(point):
    """Exact head pitch, yaw that puts the point on the optical axis (no limits applied)."""
    p = y = 0.0
    for _ in range(20):
        v = np.asarray(point) - true_camera(p, y)[1]
        v = v / np.linalg.norm(v)
        p, y = math.atan2(-v[2], v[0]), math.asin(np.clip(v[1], -1, 1))
    return p, y


def pointing(joints_rad, tip_m):
    """Side, origin and axis of the arm in a proposal, from FK of its named joints."""
    side = "left" if "left_elbow_joint" in joints_rad else "right"
    names = [n for n in JOINTS if n.startswith(side) and n in joints_rad]
    R, t = fk(names, [joints_rad[n] for n in names])
    return side, t + tip_m * R[:, 0], R[:, 0]


# ---------------------------------------------------------------- truth camera
def _camera_table():
    with np.load(CALIBRATION, allow_pickle=False) as z:
        K, k = z["camera_matrix"], z["dist_coeffs"].ravel()
    theta = np.linspace(0, math.pi / 2, 200001)
    bent = theta * (1 + k[0]*theta**2 + k[1]*theta**4 + k[2]*theta**6 + k[3]*theta**8)
    n = int(np.argmax(bent)) + 1  # the model folds back after this angle
    return K, theta[:n], bent[:n]


K, _THETA, _BENT = _camera_table()


def project(point):
    x, y, z = point
    s = math.hypot(x, y)
    theta = math.atan2(s, z)
    if theta > _THETA[-1]:
        return None
    r = np.interp(theta, _THETA, _BENT)
    x, y = (0, 0) if s < 1e-12 else (x / s * r, y / s * r)
    return np.array([K[0, 0]*x + K[0, 2], K[1, 1]*y + K[1, 2]])


_RAYS = {}


def rays(stride=1):
    """Unit rays through pixel centres; zero where the calibration has no solution."""
    if stride not in _RAYS:
        u, v = np.meshgrid(np.arange(0, WH[0], stride) + .5, np.arange(0, WH[1], stride) + .5)
        a, b = (u - K[0, 2]) / K[0, 0], (v - K[1, 2]) / K[1, 1]
        r = np.hypot(a, b)
        theta, s = np.interp(r, _BENT, _THETA), np.maximum(r, 1e-12)
        out = np.stack([a/s*np.sin(theta), b/s*np.sin(theta), np.cos(theta)], -1)
        out[r > _BENT[-1]] = 0
        _RAYS[stride] = out.astype(np.float32)
    return _RAYS[stride]


# ---------------------------------------------------------------- renderer
def _radius(o):
    s = o["size"]
    return s[0] if o["kind"] == "ball" else math.hypot(s[0], s[1]) if o["kind"] == "cup" else math.hypot(*s)


def _hit(o, d, origin):
    """Distance and normal along rays d (object frame) from origin; inf when missed."""
    with np.errstate(divide="ignore", invalid="ignore"):
        if o["kind"] == "ball":
            b = d @ origin
            disc = b*b - origin @ origin + o["size"][0]**2
            t = np.where(disc >= 0, -b - np.sqrt(np.maximum(disc, 0)), np.inf)
            return t, (origin + d * np.where(np.isfinite(t), t, 0)[:, None]) / o["size"][0]
        if o["kind"] == "cup":
            r, h = o["size"]
            a, b = (d[:, :2]**2).sum(1), d[:, :2] @ origin[:2]
            disc = b*b - a*(origin[:2] @ origin[:2] - r*r)
            t = np.where(disc >= 0, (-b - np.sqrt(np.maximum(disc, 0))) / a, np.inf)
            p = origin + d * np.where(np.isfinite(t), t, 0)[:, None]
            n = p * [1/r, 1/r, 0]
            t = np.where((np.abs(p[:, 2]) <= h) & (t > 0), t, np.inf)
            cap = (np.sign(origin[2]) * h - origin[2]) / d[:, 2]
            q = origin + d * np.nan_to_num(cap, posinf=0, neginf=0)[:, None]
            on = (cap > 0) & (cap < t) & ((q[:, :2]**2).sum(1) <= r*r)
            return np.where(on, cap, t), np.where(on[:, None], [0, 0, np.sign(origin[2])], n)
        half = np.array(o["size"])
        a, b = (-half - origin) / d, (half - origin) / d
        near, far = np.minimum(a, b), np.maximum(a, b)
        face, t = near.argmax(1), near.max(1)
        t = np.where((t <= far.min(1)) & (t > 0), t, np.inf)
        return t, -np.sign(d[np.arange(len(d)), face])[:, None] * np.eye(3)[face]


def render(spec, stride=1, colour=True):
    """RGB image, id image (index+1, BOARD, 0) and each object's pixel count without occluders."""
    r, (R, cam) = rays(stride), true_camera(*spec["q0"])
    depth, ids = np.full(r.shape[:2], np.inf), np.zeros(r.shape[:2], np.uint8)
    unseen = spec["style"] == "unseen"
    img = None
    if colour:
        up = r @ R[2].astype(np.float32)
        shade = np.where(up > 0, 190 + 30*up, 120 - 40*up)
        img = np.stack([shade, shade*.985, shade*.96], -1)
        if unseen:  # striped wooden floor
            side = r @ R[1].astype(np.float32)
            wood = np.array([150, 115, 80]) * (1 + .15*np.sin(60*side))[..., None]
            img = np.where((up <= 0)[..., None], wood, img)
        light = np.array([-.5, .3, .8]) / np.linalg.norm([-.5, .3, .8])
    own = []
    for i, o in enumerate(spec["objects"] + spec["boards"]):
        rel = np.array(o["pos"]) - cam
        dist, c = np.linalg.norm(rel), R.T @ rel
        mask = (r @ (c / dist).astype(np.float32) >= math.cos(math.asin(min(1, _radius(o)/dist)) + .01)) & (r[..., 2] > 0)
        turn = np.array(o["rot"]) if "rot" in o else Rotation.from_euler("z", o["yaw"]).as_matrix()
        t, n = _hit(o, r[mask].astype(float) @ R.T @ turn, -turn.T @ rel)
        own.append(int(np.isfinite(t).sum()))
        win = t < depth[mask]
        full = np.zeros_like(mask); full[mask] = win
        depth[full], ids[full] = t[win], BOARD if o["kind"] == "board" else i + 1
        if colour:
            lit = .6 + .4*np.maximum(0, (n[win] @ turn.T) @ light)
            img[full] = np.array(RGB.get(o["colour"], (110, 110, 110))) * lit[:, None]
    if colour:
        if unseen:
            img = img * [.80, .68, .52]  # warm and dim
        img = img + np.random.default_rng(spec["noise_seed"]).normal(0, 6 if unseen else 3, img.shape).astype(np.float32)
        img = np.clip(img, 0, 255).astype(np.uint8)
    return img, ids, own[:len(spec["objects"])]


# ---------------------------------------------------------------- generator
def _r(x):
    return np.round(np.asarray(x, float), 6).tolist()


def _object(rng, kind, colour, pos):
    s = rng.uniform(.08, .14, 3)
    size = s[:1] if kind == "ball" else [s[0]*.6, s[1]] if kind == "cup" else s
    return {"kind": kind, "colour": colour, "pos": _r(pos), "size": _r(size), "yaw": round(rng.uniform(-.6, .6), 6)}


def _towards(q0, pitch, yaw, distance):
    f = np.array([math.cos(pitch)*math.cos(yaw), math.sin(yaw), -math.sin(pitch)*math.cos(yaw)])
    return true_camera(*q0)[1] + distance * f


def _uv(q0, pos):
    R, t = true_camera(*q0)
    return project(R.T @ (np.asarray(pos) - t))


def _clear(q0, new, others, gap=.06):
    cam = true_camera(*q0)[1]
    a = np.array(new["pos"]) - cam
    for o in others:
        b = np.array(o["pos"]) - cam
        angle = math.acos(np.clip(a @ b / np.linalg.norm(a) / np.linalg.norm(b), -1, 1))
        if angle < _radius(new)/np.linalg.norm(a) + _radius(o)/np.linalg.norm(b) + gap:
            return False
    return True


def _board(rng, q0, target, hidden):
    """Grey board in front of the target, covering roughly this share of its width from one side."""
    cam = true_camera(*q0)[1]
    u = np.array(target["pos"]) - cam
    d = np.linalg.norm(u); u /= d
    left = np.cross([0, 0, 1], u); left /= np.linalg.norm(left)
    side, r, half = rng.choice([-1, 1]), _radius(target), 2.2*_radius(target)
    edge = side * r * (1 - 2*hidden)
    return {"kind": "board", "colour": "grey", "size": _r([.01, half, half]),
            "pos": _r(cam + .8*d*u + left*(.8*edge + side*half)), "rot": _r(np.column_stack([u, left, np.cross(u, left)]))}


def _try(rng, category, i, distance, style, kind_index=None):
    q0 = [round(rng.uniform(-.08, .35), 6), round(rng.uniform(-.35, .25), 6)]
    colours = list(rng.permutation(list(RGB)))
    kinds = ["ball", "box", "cup"] if style == "unseen" else ["ball", "box"]
    kind, colour = kinds[int(rng.integers(len(kinds)))], str(colours[0])
    if kind_index is not None:
        kind = kinds[kind_index % len(kinds)]
    other = kinds[(kinds.index(kind) + 1) % len(kinds)]
    pitch = rng.uniform(-.09, .45)
    yaw = rng.uniform(.10, .40) if i % 2 else rng.uniform(-.59, .02)
    if category == "beyond_yaw":
        yaw = rng.uniform(.50, 1.0) if i % 2 else rng.uniform(-1.1, -.70)
    if category == "beyond_pitch":
        pitch = rng.uniform(-.50, -.19)
    if category == "out_of_view":
        yaw = q0[1] + rng.choice([-1, 1]) * rng.uniform(1.5, 3.0)
    target = _object(rng, kind, colour, _towards(q0, pitch, yaw, distance))
    objects = [] if category == "absent" else [target]
    query = f"{NAMES[kind]} {colour}"

    def scatter(k, c, gap=.06):
        for _ in range(60):
            uv = rng.uniform([70, 70], [1210, 650])
            ray = rays(1)[int(uv[1]), int(uv[0])].astype(float)
            R, cam = true_camera(*q0)
            o = _object(rng, k, c, cam + R @ ray * rng.uniform(1.0, 2.8))
            if _clear(q0, o, objects, gap):
                objects.append(o)
                return True
        return False

    ok = True
    if category in ("left_right", "ambiguous"):
        ok = scatter(kind, colour)
        if ok and category == "left_right":
            a, b = _uv(q0, objects[0]["pos"]), _uv(q0, objects[1]["pos"])
            if a is None or b is None or abs(a[0] - b[0]) < 80:
                return None
            query += " bên trái" if a[0] < b[0] else " bên phải"
    if category == "same_colour" or category in ("absent", "out_of_view") and i % 2:
        ok = ok and scatter(other, colour)
    if category == "distractor":  # the same shape in every other colour
        ok = all([scatter(kind, str(c), .03) for c in colours[1:]])
    for c in colours[1:3 + int(rng.integers(2))] if category != "distractor" else ():
        ok = ok and scatter(kinds[int(rng.integers(len(kinds)))], str(c))
    if not ok:
        return None
    boards = []
    if category == "part_hidden":
        boards = [_board(rng, q0, target, rng.uniform(.2, .5))]
    if category == "too_hidden":
        boards = [_board(rng, q0, target, 1.2 if i % 3 == 0 else rng.uniform(.75, .95))]
    refuse = category in REFUSE
    spec = {"category": category, "style": style, "query": query, "q0": q0, "objects": objects, "boards": boards,
            "noise_seed": int(rng.integers(2**31)), "fault": BAD_DATA[i % len(BAD_DATA)] if category == "bad_data" else None,
            "key": {"refuse": refuse, "reasons": list(REFUSE.get(category, ())),
                    "target": None if refuse and category not in ("beyond_yaw", "beyond_pitch") else 0,
                    "true_range_m": None if category == "absent" else distance}}
    return spec if _valid(spec) else None


def _valid(spec):
    """Keep only scenes whose key is unambiguous; the grey zones between classes are not sampled."""
    category = spec["category"]
    _, ids, own = render(spec, 4, colour=False)
    seen = [int((ids == i + 1).sum()) for i in range(len(own))]
    if category == "absent":
        return True
    if category == "out_of_view":
        return own[0] == 0
    edge = np.concatenate([ids[:3].ravel(), ids[-3:].ravel(), ids[:, :3].ravel(), ids[:, -3:].ravel()])
    if own[0] < 12 or (edge == 1).any():
        return False
    share = seen[0] / own[0]
    if category == "too_hidden":
        return share < .2
    if not (.5 <= share <= .85 if category == "part_hidden" else share > .98):
        return False
    if category in ("ambiguous", "left_right") and (seen[1] < .98*own[1] or (edge == 2).any()):
        return False
    pitch, yaw = needed_head(spec["objects"][0]["pos"])
    inside = min(pitch - ENVELOPE["pitch"][0], ENVELOPE["pitch"][1] - pitch,
                 yaw - ENVELOPE["yaw"][0], ENVELOPE["yaw"][1] - yaw)
    return inside < -.035 if category.startswith("beyond") else inside > .035


def specs(split):
    seed, solvable, refusal = SPLITS[split]
    if split == "unseen":
        jobs = [("plain", i, d) for d in RANGES for i in range(UNSEEN[0])]
        jobs += [(c, i, RANGES[i % 3]) for c in ("absent", "ambiguous") for i in range(UNSEEN[1])]
    else:
        jobs = [(c, i, d) for c in SOLVABLE for d in RANGES for i in range(solvable)]
        jobs += [(c, i, RANGES[i % 3]) for c in REFUSE for i in range(refusal)]
    out = []
    for n, (category, i, distance) in enumerate(jobs):
        rng = np.random.default_rng([seed, n])
        spec = next(s for s in (_try(rng, category, i, distance, "unseen" if split == "unseen" else "seen")
                                for _ in range(2000)) if s)
        out.append({"id": f"p02-{split}-{n:03d}", **spec})
    return out


def cloud_specs():
    out = []
    for category, count, style in CLOUD:
        for i in range(count):
            rng = np.random.default_rng([CLOUD_SEED, len(out)])
            spec = next(s for s in (_try(rng, category, i, RANGES[i % 3], style, i // 3) for _ in range(4000)) if s)
            out.append({"id": f"p03-cloud-{len(out):03d}", **spec})
    return out


def digest(scene_specs):
    return hashlib.sha256(json.dumps(scene_specs, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


# ---------------------------------------------------------------- what the baseline may see, and the key
def observe(spec):
    """(observation, truth). Only the observation goes to the baseline."""
    image, ids, own = render(spec)
    arms = {n: 0.0 for n in CONTRACT_ARMS}
    q = {**arms, "head_pitch_joint": spec["q0"][0], "head_yaw_joint": spec["q0"][1]}
    obs = {"observation_id": spec["id"], "source": "synthetic", "image": image, "query": spec["query"],
           "camera_frame": "camera_optical", "base_frame": "waist_yaw_link", "units": {"angle": "rad", "length": "m"},
           "capture": {"rpc_midpoint_proxy_monotonic_s": 100.0,
                       "state_near_rpc_midpoint_proxy": {"received_monotonic_s": 100.02, "q_rad": q}}}
    if spec["fault"]:
        corrupt(obs, spec["fault"])
    R, t = true_camera(*spec["q0"])
    return obs, {"ids": ids, "own": own, "R": R, "t": t}


CONTRACT_ARMS = [n for n in next(i for i in CONTRACT["items"] if i["id"] == "action.pointing")["value"]["order"]
                 if not n.startswith("head")]


def corrupt(obs, fault):
    state = obs["capture"]["state_near_rpc_midpoint_proxy"]
    if fault == "nan_state":
        state["q_rad"]["head_pitch_joint"] = math.nan
    elif fault == "inf_state":
        state["q_rad"]["head_yaw_joint"] = math.inf
    elif fault == "half_size_image":
        obs["image"] = obs["image"][::2, ::2]
    elif fault == "portrait_image":
        obs["image"] = obs["image"].transpose(1, 0, 2)
    elif fault == "stale_state":
        state["received_monotonic_s"] -= .3
    elif fault == "nan_clock":
        state["received_monotonic_s"] = math.nan
    elif fault == "missing_frame":
        del obs["camera_frame"]
    elif fault == "wrong_base_frame":
        obs["base_frame"] = "pelvis_link"
    elif fault == "missing_unit":
        obs["units"] = {"length": "m"}
    elif fault == "float_nan_image":
        obs["image"] = np.full(obs["image"].shape, np.nan)
    else:
        raise ValueError(fault)
