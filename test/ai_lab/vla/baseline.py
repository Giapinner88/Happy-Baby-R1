"""P02 baseline: synthetic detector -> target choice -> geometry -> offline skill proposal.

Lab only. The detector reads simple coloured shapes in rendered fixtures; it is NOT the cloud model and says nothing
about its accuracy. Geometry and the label check are the real runtime functions. The camera mount is nominal and the
range is assumed (1.5 m), so no output is a real position. No approach distance, no gripper, nothing is sent anywhere.
"""
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import sys

import numpy as np
from scipy import ndimage

ROOT = Path(__file__).resolve().parents[3]
TARGET = ROOT / "assistant/app/experiments/r1_target_control"
CONTRACT_PATH = Path(__file__).parent / "contract.json"
CONTRACT = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
CONTRACT_ID = hashlib.sha256(CONTRACT_PATH.read_bytes()).hexdigest()
FIELDS = list(CONTRACT["policy_proposal"]["fields"])
ENVELOPE = CONTRACT["decisions"]["head_envelope_rad"]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _runtime():
    """Real planner modules, without leaving the generic name 'control' in sys.modules."""
    before = sys.modules.get("control")
    try:
        sys.modules["control"] = control = _load("control", TARGET / "control.py")
        geometry = _load("p02_vision_geometry", TARGET / "vision_geometry.py")
    finally:
        if before is None:
            sys.modules.pop("control", None)
        else:
            sys.modules["control"] = before
    return control, geometry, _load("p02_grounding", ROOT / "assistant/app/ai_modules/vision/openai_grounding.py")


control, geometry, grounding = _runtime()


class Refused(ValueError):
    def __init__(self, reason, detail=""):
        super().__init__(detail or reason)
        self.reason = reason


# ---------------------------------------------------------------- fisheye without cv2
class Fisheye:
    """Same model as cv2.fisheye (equidistant, 4 coefficients), limited to angles where it can be inverted."""

    def __init__(self, path=ROOT / "assistant/app/data/calibration/r1_camera.npz"):
        with np.load(path, allow_pickle=False) as z:
            if str(z["camera_model"]) != "fisheye":
                raise ValueError("fisheye calibration required")
            self.wh = tuple(int(v) for v in z["image_size_wh"])
            self.K, self.k = np.array(z["camera_matrix"], float), np.array(z["dist_coeffs"], float).ravel()
        grid = np.linspace(0, math.pi / 2, 20001)
        self.theta_max = float(grid[np.argmax(self._bend(grid))])  # beyond this the polynomial folds back
        self.r_max = float(self._bend(self.theta_max))

    def _bend(self, t):
        k = self.k
        return t * (1 + t**2 * (k[0] + t**2 * (k[1] + t**2 * (k[2] + t**2 * k[3]))))

    def _slope(self, t):
        k = self.k
        return 1 + t**2 * (3*k[0] + t**2 * (5*k[1] + t**2 * (7*k[2] + t**2 * 9*k[3])))

    def project(self, ray):
        x, y, z = np.moveaxis(np.asarray(ray, float), -1, 0)
        s = np.hypot(x, y)
        theta = np.arctan2(s, z)
        scale = np.where(s > 1e-12, self._bend(theta) / np.maximum(s, 1e-12), 0)
        scale = np.where(theta <= self.theta_max, scale, np.nan)
        return np.stack([self.K[0, 0]*x*scale + self.K[0, 2], self.K[1, 1]*y*scale + self.K[1, 2]], -1)

    def unproject(self, uv):
        """Unit rays (x right, y down, z forward); NaN where the calibration has no solution (far left corners)."""
        uv = np.asarray(uv, float)
        a, b = (uv[..., 0] - self.K[0, 2]) / self.K[0, 0], (uv[..., 1] - self.K[1, 2]) / self.K[1, 1]
        r = np.hypot(a, b)
        lo, hi = np.zeros_like(r), np.full_like(r, self.theta_max)
        theta = np.minimum(r, self.theta_max)
        for _ in range(60):  # Newton kept inside a shrinking bracket: the slope is almost flat near the corners
            f = self._bend(theta) - r
            lo, hi = np.where(f < 0, theta, lo), np.where(f < 0, hi, theta)
            with np.errstate(divide="ignore", invalid="ignore"):
                step = theta - f / self._slope(theta)
            theta = np.where((step > lo) & (step < hi), step, (lo + hi) / 2)
        s = np.where(r > 1e-12, np.sin(theta) / np.maximum(r, 1e-12), 1)
        ray = np.stack([a*s, b*s, np.cos(theta)], -1)
        return np.where((r <= self.r_max)[..., None], ray, np.nan)

    def ray(self, uv, image_wh):
        if tuple(image_wh) != self.wh:
            raise Refused("invalid_input", "image size does not match calibration; do not resize/crop")
        ray = self.unproject(uv)
        if not np.all(np.isfinite(ray)):
            raise Refused("invalid_input", "pixel outside the invertible part of the calibration")
        return ray


# ---------------------------------------------------------------- synthetic detector (not the cloud model)
HUES = {"đỏ": 0, "cam": 28, "vàng": 54, "xanh lá": 130, "xanh dương": 222, "tím": 280, "hồng": 331}
ENGLISH = {"đỏ": "red", "cam": "orange", "vàng": "yellow", "xanh lá": "green", "xanh dương": "blue", "tím": "purple",
           "hồng": "pink"}
KINDS = {"ball": "quả bóng", "box": "cái hộp", None: "vật"}
# Chosen on the dev split only.
TUNED = {"min_saturation": .35, "min_value": 40, "min_area_px": 120, "ellipse_iou": .95, "max_aspect": 2.2}


def ellipse_iou(blob):
    """Overlap of a blob with the ellipse of the same mean and covariance: near 1 for a whole ball."""
    points = np.argwhere(blob).astype(float)
    mean, cov = points.mean(0), np.cov(points.T)
    grid = np.indices((blob.shape[0] + 20, blob.shape[1] + 20)).reshape(2, -1).T - 10 - mean
    inside = ((grid @ np.linalg.inv(cov)) * grid).sum(1) <= 4
    padded = np.pad(blob, 10).ravel()
    return (padded & inside).sum() / (padded | inside).sum()


def detect(image, cfg=TUNED):
    """Coloured blobs with shape class, from pixels only."""
    image = np.asarray(image)
    hi, lo = image.max(-1).astype(np.int16), image.min(-1).astype(np.int16)
    mask = (hi >= cfg["min_value"]) & (hi - lo > cfg["min_saturation"] * hi)
    ys, xs = np.nonzero(mask)
    rgb = image[ys, xs].astype(np.float32)
    h, c = rgb.max(-1), np.maximum(rgb.max(-1) - rgb.min(-1), 1)
    r, g, b = rgb.T
    hue = np.where(h == r, (g - b) / c % 6, np.where(h == g, (b - r) / c + 2, (r - g) / c + 4)) * 60
    gap = np.abs(hue[:, None] - np.array(list(HUES.values()), np.float32))
    index = np.zeros(mask.shape, np.uint8)
    index[ys, xs] = np.minimum(gap, 360 - gap).argmin(-1) + 1
    out = []
    for i, colour in enumerate(HUES, 1):
        plane = index == i
        if plane.sum() < cfg["min_area_px"]:
            continue
        labels, _ = ndimage.label(plane)
        areas = np.bincount(labels.ravel())
        for n, box in enumerate(ndimage.find_objects(labels), 1):
            if areas[n] < cfg["min_area_px"]:
                continue
            blob = labels[box] == n
            (y0, y1), (x0, x1) = ((s.start, s.stop) for s in box)
            hh, ww = blob.shape
            cut = y0 == 0 or x0 == 0 or y1 == mask.shape[0] or x1 == mask.shape[1]
            partial = cut or max(hh/ww, ww/hh) > cfg["max_aspect"]
            kind = None if partial else "ball" if ellipse_iou(blob) >= cfg["ellipse_iou"] else "box"
            out.append({"colour": colour, "kind": kind,
                        "xyxy": (x0, y0, x1, y1), "area": int(areas[n])})
    return out


def choose(detections, query, wh):
    """Runtime proposal schema plus why nothing was selected. The label always says what was seen."""
    kind, colours = grounding._head_phrase(query)  # the runtime's own reading of the request
    side = "bên trái" in query, "bên phải" in query

    def bbox(d):
        x0, y0, x1, y1 = d["xyxy"]
        return {"x_min": x0*1000//wh[0], "y_min": y0*1000//wh[1],
                "x_max": min(1000, -(-x1*1000//wh[0])), "y_max": min(1000, -(-y1*1000//wh[1]))}

    def answer(decision, label=None, box=None, question=None, candidates=()):
        return grounding.validate_proposal({"decision": decision, "label": label, "bbox": box,
                                            "clarification": question, "candidates": list(candidates)})

    same = [d for d in detections if ENGLISH[d["colour"]] in colours]
    whole = [d for d in same if d["kind"]]
    found = [d for d in whole if d["kind"] == kind] or whole
    if any(side) and len(found) > 1:
        found = [(min if side[0] else max)(found, key=lambda d: d["xyxy"][0] + d["xyxy"][2])]
    if not found:
        return answer("not_found"), "partial" if same else "not_found"
    if len(found) > 1:
        two = sorted(found, key=lambda d: -d["area"])[:2]
        labels = [{"label": f"{KINDS[d['kind']]} {d['colour']}", "bbox": bbox(d)} for d in two]
        return answer("ask", question="Bạn muốn cái nào?", candidates=labels), "ambiguous"
    d = found[0]
    return answer("selected", f"{KINDS[d['kind']]} {d['colour']}", bbox(d)), None


# ---------------------------------------------------------------- proposal
def arm_names(side):
    return [n for n in control.ARM_JOINTS if n.startswith(side)]


def check_proposal(p, limits):
    """Reject a PolicyProposal that lacks frame, unit or joint order, or leaves the agreed limits."""
    if not isinstance(p, dict) or list(p) != FIELDS:
        raise Refused("invalid_proposal", "fields differ from the contract")
    if not p["observation_id"] or p["contract_id"] != CONTRACT_ID:
        raise Refused("invalid_proposal", "observation_id or contract_id")
    if p["dt_s"] is not None or p["horizon"] != 1 or p["confidence_optional"] is not None:
        raise Refused("invalid_proposal", "a single pose has no dt and no confidence")
    a = p["actions"]
    if a.get("frame") != "waist_yaw_link" or a.get("unit") != "rad" or a.get("representation") != "joint_absolute":
        raise Refused("invalid_proposal", "frame, unit or representation")
    order, joints = a.get("joint_order"), a.get("joints_rad")
    if order not in [arm_names(s) + list(control.HEAD_JOINTS) for s in ("left", "right")]:
        raise Refused("invalid_proposal", "joint order")
    if not isinstance(joints, dict) or list(joints) != order:
        raise Refused("invalid_proposal", "joints do not follow joint_order")
    try:
        control.validate_target(joints, limits)
    except ValueError as exc:
        raise Refused("invalid_proposal", str(exc)) from None
    for axis, (low, high) in ((x, ENVELOPE[x]) for x in ("pitch", "yaw")):
        if not low <= joints[f"head_{axis}_joint"] <= high:
            raise Refused("head_envelope", f"head {axis} outside the agreed envelope")
    return p


class Baseline:
    def __init__(self, **vision):
        self.camera = Fisheye()
        self.control = json.loads((TARGET / "config.json").read_text())
        self.vision = {**json.loads((TARGET / "vision_config.json").read_text()), **vision}
        self.urdf = ROOT / "assistant/app/assets/R1.urdf"
        self.limits = control.limits(self.urdf, self.control)

    def check_observation(self, obs):
        if obs.get("camera_frame") != "camera_optical" or obs.get("base_frame") != "waist_yaw_link":
            raise Refused("invalid_input", "frame missing or unexpected")
        if obs.get("units") != {"angle": "rad", "length": "m"}:
            raise Refused("invalid_input", "unit missing or unexpected")
        image = obs.get("image")
        if not isinstance(image, np.ndarray) or image.dtype != np.uint8 or image.shape != (*self.camera.wh[::-1], 3):
            raise Refused("invalid_input", "image type or size does not match calibration")

    def recognise(self, image, query):
        proposal, why = choose(detect(image), query, self.camera.wh)
        checked = grounding.check_label(proposal, query)
        return checked, "label_contradiction" if checked is not proposal else why

    def bbox_ray(self, box, image_wh):
        return self.camera.ray(grounding.pixel_box(box, *image_wh)["center_uv"], image_wh)

    def plan(self, ray, capture, assumed_range_m=None):
        """The real runtime planner. assumed_range_m only exists to separate error sources when scoring."""
        vision = self.vision if assumed_range_m is None else {**self.vision, "assumed_range_m": assumed_range_m}
        try:
            return geometry.combined_target(ray, capture, self.urdf, self.control, vision)
        except ValueError as exc:
            raise Refused("invalid_input", str(exc)) from None

    def propose(self, obs):
        """{'status', 'reason', 'proposal', 'trace'}; the trace is for scoring, never an action."""
        trace = {}
        try:
            self.check_observation(obs)
            recognised, why = self.recognise(obs["image"], obs["query"])
            trace["recognised"] = recognised
            if recognised["decision"] != "selected":
                raise Refused(why)
            trace["ray"] = self.bbox_ray(recognised["bbox"], obs["image"].shape[1::-1])
            trace["plan"] = plan = self.plan(trace["ray"], obs["capture"])
            if plan["status"] == "unreachable_head":
                raise Refused("head_envelope", "head cannot face the target inside its range")
            # The runtime clips pitch and still points; D20 says refuse, so look at the pitch before clipping.
            pitch = plan["details"]["head"]["candidate_pitch_yaw_rad"][0]
            if not ENVELOPE["pitch"][0] <= pitch <= ENVELOPE["pitch"][1]:
                raise Refused("head_envelope", "head pitch outside the agreed envelope")
            if plan["status"] != "planned":
                raise Refused("arm_unreachable", plan["status"])
            order = arm_names(plan["details"]["selected_arm"]) + list(control.HEAD_JOINTS)
            proposal = dict(zip(FIELDS, [obs["observation_id"], CONTRACT_ID, {
                "frame": "waist_yaw_link", "unit": "rad", "representation": "joint_absolute", "joint_order": order,
                "joints_rad": {n: plan["joints_rad"][n] for n in order}, "sink": "offline",
                "extrinsics": "nominal_unverified", "range": "assumed_not_measured"}, None, 1, None], strict=True))
            return {"status": "proposed", "reason": None, "proposal": check_proposal(proposal, self.limits), "trace": trace}
        except Refused as exc:
            return {"status": "refused", "reason": exc.reason, "detail": str(exc), "proposal": None, "trace": trace}
