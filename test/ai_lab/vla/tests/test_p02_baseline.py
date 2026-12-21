"""P02: the lab baseline, its answer key, and proof that the metrics notice broken geometry. Offline, CPU, synthetic."""
import copy
import json
import math
from pathlib import Path
import re
import sys

import numpy as np
import pytest

LAB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LAB))
import baseline as bl
import measure_p02 as m
import scenes3d as sc

DEV = sc.specs("dev")
CLEAR = [s for s in DEV if s["category"] == "plain" and s["key"]["true_range_m"] == 1.5]
ABSENT = [s for s in DEV if s["category"] == "absent"][1:6:2]  # each holds the right colour on the wrong kind
# From cv2.fisheye.undistortPoints 4.13 on the same calibration: pixel -> x/z, y/z.
CV2 = {(640, 360): (-0.03447616569028149, 0.024451720507323138), (0, 360): (-3.5361838555049205, 0.0651084221161682),
       (1280, 360): (2.7941202456104177, 0.05426287919424827), (640, 0): (-0.04106275425710269, -0.8294711533512455),
       (640, 720): (-0.04226656800197136, 0.9137421948390608), (1280, 0): (6.118356074821829, -3.3841938919487338),
       (1280, 720): (9.121593519918976, 5.399638536700479), (60, 60): (-3.309417845399455, -1.5803825997500098)}


@pytest.fixture
def base():
    return bl.Baseline()


@pytest.fixture(scope="module")
def good():
    """A valid observation and its result."""
    obs, _ = sc.observe(CLEAR[0])
    return obs, bl.Baseline().propose(obs)


def problems(records):
    """The checks a healthy baseline passes on easy scenes at the assumed range."""
    s, bad = m.summarise(records), []
    if (s["rotation_error_deg_max"] or 0) > .01 or (s["translation_error_m_max"] or 0) > 1e-4:
        bad.append("transform")
    if s["ray_error_deg"]["all"].get("max", 0) > 1.5:
        bad.append("ray")
    if s["angle_error_deg"]["all"].get("max", 0) > 2.5:
        bad.append("arm")
    if s["head_error_deg"].get("max", 0) > 2.5:
        bad.append("head")
    if s["wrong_target_rate"]["k"]:
        bad.append("wrong_target")
    if s["false_refusal_rate"]["k"]:
        bad.append("false_refusal")
    return bad


# ---------------------------------------------------------------- camera
def test_fisheye_round_trip_at_centre_edges_and_corners():
    r = m.roundtrip()
    assert r["roundtrip_px_max"] < 1e-6
    for name in ("centre", "left", "right", "top", "bottom", "top_right", "bottom_right"):
        assert r["named"][name] < 1e-6, name
    # The saved polynomial cannot be inverted in the two left corners. That must be visible, never a made-up ray.
    assert [k for k, v in r["named"].items() if v is None] == ["top_left", "bottom_left"]
    assert 0 < r["points_without_solution"] < .01 * r["grid_points"]


def test_fisheye_equals_cv2_reference_and_the_answer_key_camera():
    cam = bl.Fisheye()
    for uv, (x, y) in CV2.items():
        ray = cam.unproject(uv)
        assert m.angle_deg(ray, [x, y, 1]) < 1e-5, uv
        assert np.linalg.norm(sc.project(ray) - uv) < .01


def test_pixel_without_solution_or_wrong_size_is_refused():
    cam = bl.Fisheye()
    for uv, wh in (((0, 0), (1280, 720)), ((math.nan, 5), (1280, 720)), ((640, 360), (640, 360)), ((9, 9), (720, 1280))):
        with pytest.raises(bl.Refused) as e:
            cam.ray(uv, wh)
        assert e.value.reason == "invalid_input"


# ---------------------------------------------------------------- scenes
def test_splits_are_the_frozen_ones_and_do_not_overlap():
    frozen = json.loads((LAB / "p02_split.json").read_text())["splits"]
    seen = []
    for name in sc.SPLITS:
        specs = sc.specs(name)
        assert sc.digest(specs) == frozen[name]["spec_sha256"] and len(specs) == frozen[name]["n"]
        seen += [json.dumps(s["objects"]) for s in specs]
    assert len(set(seen)) == len(seen) and len({f["seed"] for f in frozen.values()}) == 3


def test_observation_does_not_carry_the_answer(good):
    obs, _ = good
    assert set(obs) == {"observation_id", "source", "image", "query", "camera_frame", "base_frame", "units", "capture"}
    assert obs["source"] == "synthetic"


def test_detector_reads_pixels_so_hiding_the_target_changes_the_answer(base):
    spec = copy.deepcopy(CLEAR[0])
    spec["boards"] = [sc._board(np.random.default_rng(1), spec["q0"], spec["objects"][0], 1.2)]
    assert m.score(CLEAR[0], base)["selected"] and not m.score(spec, base)["selected"]


# ---------------------------------------------------------------- healthy run, then broken ones
def test_healthy_baseline_has_no_problem(base):
    assert problems([m.score(s, base) for s in CLEAR + ABSENT]) == []


def test_angle_error_grows_with_the_assumed_range_and_not_with_the_ray(base):
    spec = next(s for s in DEV if s["category"] == "plain" and s["key"]["true_range_m"] == 1.0)
    r = m.score(spec, base, separate=True)
    assert r["angle_error_deg"] > 8 and r["angle_true_range"] < 2 and r["angle_true_both"] < .1


def _ray(change):
    def patch(mp):
        real = bl.Baseline.bbox_ray
        mp.setattr(bl.Baseline, "bbox_ray", lambda self, box, wh: change(real(self, box, wh)))
    return patch


def _state(change):
    def patch(mp):
        real = bl.Baseline.plan

        def plan(self, ray, capture, assumed_range_m=None):
            capture = copy.deepcopy(capture)
            q = capture["state_near_rpc_midpoint_proxy"]["q_rad"]
            q["head_pitch_joint"], q["head_yaw_joint"] = change(q["head_pitch_joint"], q["head_yaw_joint"])
            return real(self, ray, capture, assumed_range_m)
        mp.setattr(bl.Baseline, "plan", plan)
    return patch


def _mount(rotation):
    def patch(mp):
        real = bl.Baseline.__init__
        mp.setattr(bl.Baseline, "__init__", lambda self: real(self, optical_to_head_rotation=rotation))
    return patch


def _swap_arm_sides(mp):
    real = bl.geometry.combined_target

    def swapped(*a):
        plan = real(*a)
        if plan["status"] == "planned":
            other = {"left": "right", "right": "left"}[plan["details"]["selected_arm"]]
            plan["joints_rad"] = {n if n.startswith("head") else other + n[n.index("_"):]: v * (-1 if "roll" in n or "yaw" in n else 1)
                                  if not n.startswith("head") else v for n, v in plan["joints_rad"].items()}
            plan["details"]["selected_arm"] = other
        return plan
    mp.setattr(bl.geometry, "combined_target", swapped)


def _no_label_check(mp):
    mp.setattr(bl.grounding, "check_label", lambda proposal, query: proposal)


def _mirror_image(mp):
    real = bl.detect
    mp.setattr(bl, "detect", lambda image: real(image[:, ::-1]))


BROKEN = {
    "ray x and y swapped": (_ray(lambda r: r[[1, 0, 2]]), "ray"),
    "ray mirrored left-right": (_ray(lambda r: r * [-1, 1, 1]), "ray"),
    "image mirrored": (_mirror_image, "wrong_target"),
    "camera mount rolled 180 degrees": (_mount([[0, 0, 1], [1, 0, 0], [0, 1, 0]]), "transform"),
    "camera mount pitched 5 degrees": (_mount((sc.Rotation.from_euler("y", 5, degrees=True).as_matrix()
                                               @ [[0, 0, 1], [-1, 0, 0], [0, -1, 0]]).tolist()), "transform"),
    "head pitch sign": (_state(lambda p, y: (-p, y)), "transform"),
    "head pitch and yaw swapped": (_state(lambda p, y: (y, p)), "transform"),
    "arm sides swapped": (_swap_arm_sides, "arm"),
    "label check removed": (_no_label_check, "wrong_target"),
}


@pytest.mark.parametrize("name", BROKEN)
def test_metrics_notice(name, monkeypatch):
    patch, expected = BROKEN[name]
    patch(monkeypatch)
    base = bl.Baseline()
    assert expected in problems([m.score(s, base) for s in (ABSENT if name == "label check removed" else CLEAR)])


# ---------------------------------------------------------------- invalid input
@pytest.mark.parametrize("fault", sc.BAD_DATA)
def test_bad_data_is_refused(fault, good, base):
    obs = {**good[0], "capture": copy.deepcopy(good[0]["capture"])}
    sc.corrupt(obs, fault)
    result = base.propose(obs)
    assert good[1]["status"] == "proposed"
    assert (result["status"], result["reason"], result["proposal"]) == ("refused", "invalid_input", None)


def test_reject_rate_notices_a_missing_stale_state_check():
    spec = next(s for s in DEV if s["fault"] == "stale_state")
    rates = [m.summarise([m.score(spec, b)])["invalid_input_reject_rate"]["rate"]
             for b in (bl.Baseline(), bl.Baseline(max_state_rpc_gap_s=10.0))]
    assert rates == [1.0, 0.0]


@pytest.mark.parametrize("ray", [[math.nan, 0, 1], [math.inf, 0, 1], [0, 0, -1], [0, 0, 0], [0, 1]])
def test_bad_ray_is_refused(ray, good, base):
    with pytest.raises(bl.Refused):
        base.plan(np.array(ray, float), good[0]["capture"])


# ---------------------------------------------------------------- proposal and head envelope
def test_proposal_has_exactly_the_contract_fields_and_no_position_claim(good, base):
    p = good[1]["proposal"]
    assert list(p) == bl.FIELDS and p["contract_id"] == bl.CONTRACT_ID and p["observation_id"] == good[0]["observation_id"]
    a = p["actions"]
    assert len(a["joint_order"]) == 7 and sum("head" not in n for n in a["joint_order"]) == 5
    assert (a["sink"], a["extrinsics"], a["range"]) == ("offline", "nominal_unverified", "assumed_not_measured")
    assert base.vision["assumed_range_m"] == bl.CONTRACT["decisions"]["assumed_range_m"]["value"] == 1.5
    assert not re.search("grip|approach|distance|xyz", json.dumps(p))
    assert bl.check_proposal(json.loads(json.dumps(p)), base.limits)


def _swap_order(p):
    o = p["actions"]["joint_order"]
    o[-1], o[-2] = o[-2], o[-1]


def _sort_joints(p):
    p["actions"]["joints_rad"] = dict(sorted(p["actions"]["joints_rad"].items()))


@pytest.mark.parametrize("damage", [
    lambda p: p["actions"].pop("frame"), lambda p: p["actions"].pop("unit"), lambda p: p["actions"].pop("joint_order"),
    lambda p: p["actions"].update(frame="camera_optical"), lambda p: p["actions"].update(unit="deg"),
    _swap_order, _sort_joints, lambda p: p["actions"]["joints_rad"].update(head_yaw_joint=math.nan),
    lambda p: p["actions"]["joints_rad"].update(gripper_joint=0.0), lambda p: p["actions"]["joints_rad"].popitem(),
    lambda p: p["actions"]["joints_rad"].update(head_pitch_joint=-.2), lambda p: p.pop("contract_id"),
    lambda p: p.update(contract_id="0"), lambda p: p.update(gripper=1), lambda p: p.update(dt_s=.02)])
def test_damaged_proposal_is_rejected(damage, good, base):
    p = copy.deepcopy(good[1]["proposal"])
    damage(p)
    with pytest.raises(bl.Refused):
        bl.check_proposal(p, base.limits)


def test_head_envelope_refuses_where_the_runtime_only_clips_pitch(base):
    for category, runtime_plans in (("beyond_pitch", True), ("beyond_yaw", False)):
        spec = next(s for s in DEV if s["category"] == category)
        r = m.score(spec, base)
        assert not r["selected"] and r["reason"] == "head_envelope"
        assert r["runtime_plans"] is runtime_plans, category
        assert not runtime_plans or r["runtime_pitch_limited"]


def test_metric_formulas():
    assert m.wilson(0, 10) == [0, .2775] and m.wilson(10, 10) == [.7225, 1] and m.rate(0, 0)["rate"] is None
    assert m.angle_deg([1, 0, 0], [0, 2, 0]) == pytest.approx(90) and m.angle_deg([1, 0, 0], [-1, 0, 0]) == pytest.approx(180)


def test_no_private_details_in_p02_files():
    for path in [*LAB.glob("*.py"), *LAB.glob("*.json"), Path(__file__)]:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"/ho" + r"me/\w|\b\d{1,3}(\.\d{1,3}){3}\b|sk-[A-Za-z0-9]{8}|[\w.]+@[\w-]+\.(com|vn|org)", text), path.name
