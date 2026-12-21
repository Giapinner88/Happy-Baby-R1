"""P01: contract.json must keep matching the sources it cites. Offline, read-only, no robot, no network."""
import copy
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[4]
LAB = ROOT / "test/ai_lab/vla"
CONTRACT = json.loads((LAB / "contract.json").read_text(encoding="utf-8"))
ITEMS = {i["id"]: i for i in CONTRACT["items"]}
R1 = "assistant/app/assets/R1.urdf"
A5 = "teleop/third_party/xr_teleoperate_r1_a5_845b25b/assets/r1/r1_a5.urdf"
TARGET = ROOT / "assistant/app/experiments/r1_target_control"


def value(item):
    return ITEMS[item]["value"]


def load(path):
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def citations(node):
    """Every {path, line, contains} anywhere in the contract."""
    if isinstance(node, dict):
        if {"path", "line", "contains"} <= set(node):
            yield node
        for child in node.values():
            yield from citations(child)
    elif isinstance(node, list):
        for child in node:
            yield from citations(child)


def drifted(contract):
    bad = [p for p, digest in contract["source_sha256"].items()
           if hashlib.sha256((ROOT / p).read_bytes()).hexdigest() != digest]
    for c in citations(contract):
        lines = (ROOT / c["path"]).read_text(encoding="utf-8").splitlines()
        if c["line"] > len(lines) or c["contains"] not in lines[c["line"] - 1]:
            bad.append(f'{c["path"]}:{c["line"]}')
    return bad


def urdf_joints(path):
    return {j.get("name"): j for j in ET.parse(ROOT / path).getroot().findall("joint")}


def numbers(text):
    return [float(x) for x in text.split()]


def cpp_array(name):
    text = (ROOT / "controller/src/config/RobotSpec.hpp").read_text(encoding="utf-8")
    body = re.search(name + r" = \{(.*?)\};", text, re.S).group(1)
    return [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", re.sub(r"//.*", "", body))]


@pytest.fixture
def geometry(monkeypatch):
    for name in ("control", "vision_geometry"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.syspath_prepend(str(TARGET))
    import control
    import vision_geometry
    yield control, vision_geometry
    for name in ("control", "vision_geometry"):
        sys.modules.pop(name, None)


def test_every_citation_and_hash_still_matches():
    assert len(list(citations(CONTRACT))) > 80
    assert drifted(CONTRACT) == []


def test_drift_check_notices_a_moved_line_and_a_changed_file():
    broken = copy.deepcopy(CONTRACT)
    broken["items"][1]["sources"][0]["line"] += 1
    broken["source_sha256"][R1] = "0" * 64
    assert len(drifted(broken)) == 2


def test_missing_values_stay_null_and_say_how_to_resolve():
    assert len(ITEMS) == len(CONTRACT["items"])
    for i in CONTRACT["items"]:
        assert i["sources"], i["id"]
        assert i["status"] in CONTRACT["status_values"] and i["kind"] in ("existing", "research_goal")
        if i["status"] == "known":
            assert i["value"] is not None, i["id"]
        else:
            assert i["value"] is None and i["resolve"].strip(), i["id"]
        assert (i["status"] == "conflicting") == (len(i.get("candidates", [])) >= 2), i["id"]


def test_arm_joints_equal_the_urdf_and_there_are_five_per_arm():
    joints = urdf_joints(R1)
    for side in ("left", "right"):
        previous = "waist_yaw_link"
        for entry in value(f"arm.{side}.joints"):
            j = joints[entry["name"]]
            assert j.find("parent").get("link") == previous == entry["parent"]
            assert numbers(j.find("axis").get("xyz")) == entry["axis"]
            assert [float(j.find("limit").get(k)) for k in ("lower", "upper")] == [entry["lower"], entry["upper"]]
            previous = j.find("child").get("link")
        for path in (R1, A5):
            found = [n for n in urdf_joints(path) if re.match(side + "_(shoulder|elbow|wrist)", n)]
            assert found == [e["name"] for e in value(f"arm.{side}.joints")]
            assert len(found) == value("arm.dof_in_repo")
    # A 7-DOF description appearing in the repo must reopen the conflict instead of passing silently.
    assert not list((ROOT / A5).parent.glob("*a7*"))


def test_joint_order_limits_and_motor_index_agree_with_controller(geometry):
    control, _ = geometry
    arms = value("arm.left.joints") + value("arm.right.joints")
    index = value("arm.motor_index")
    assert [e["name"] for e in arms] == list(control.ARM_JOINTS)
    assert value("action.pointing")["order"] == list(control.JOINTS)
    assert list(control.IDL) == index["left"] + index["right"] + [index["head_yaw_joint"], index["head_pitch_joint"]]
    sdk = [int(v) for v in cpp_array("kSdkToIdl")]
    assert sdk[14:24] == index["left"] + index["right"]
    assert [e["lower"] for e in arms] == cpp_array("kJointRangeMin")[14:]
    assert [e["upper"] for e in arms] == cpp_array("kJointRangeMax")[14:]
    assert control.PACKET.size == 60


def test_planner_and_sender_head_limits_still_disagree(geometry):
    control, _ = geometry
    planner, sender = (c["value"] for c in ITEMS["head.command_limits"]["candidates"])
    limits = control.limits(ROOT / R1, load("assistant/app/experiments/r1_target_control/config.json"))
    for axis in ("pitch", "yaw"):
        assert limits[f"head_{axis}_joint"] == pytest.approx(planner[axis])
    assert planner["yaw"][1] > sender["yaw"][1] and planner["pitch"][0] < sender["pitch"][0]


def test_intrinsics_equal_the_calibration_file():
    k = value("camera.intrinsics")
    with np.load(ROOT / "assistant/app/data/calibration/r1_camera.npz", allow_pickle=False) as z:
        assert str(z["camera_model"]) == k["model"] and z["image_size_wh"].tolist() == k["image_size_wh"]
        assert z["camera_matrix"].tolist() == k["camera_matrix"] and z["dist_coeffs"].ravel().tolist() == k["dist_coeffs"]


def test_nominal_mount_direction_and_chain(geometry):
    _, vg = geometry
    mount = value("camera.extrinsics_nominal")
    config = load("assistant/app/experiments/r1_target_control/vision_config.json")
    body = load("assistant/config/approach.json")["body"]
    assert mount["rotation"] == config["optical_to_head_rotation"] == body["optical_to_mount_rotation"]
    assert mount["translation_m"] == config["camera_translation_in_head_m"] == body["camera_origin_in_mount_m"]
    assert mount["mount_verified"] is config["camera_mount_verified"] is body["mount_verified"] is False
    R = np.array(mount["rotation"], float)
    assert np.linalg.det(R) == pytest.approx(1)
    assert (R @ np.eye(3)).T.tolist() == [[0, -1, 0], [0, 0, -1], [1, 0, 0]]  # right, down, forward in the body frame
    chain = value("camera.chain")
    assert vg.camera_pose(ROOT / R1, [0, 0], config)[:3, 3] == pytest.approx(chain["nominal_origin_in_waist_yaw_link_at_zero_m"])
    waist = numbers(urdf_joints(R1)["waist_yaw_joint"].find("origin").get("xyz"))
    in_waist = np.array(chain["nominal_origin_in_waist_yaw_link_at_zero_m"])
    assert in_waist + waist == pytest.approx(chain["nominal_origin_in_pelvis_link_at_zero_m"])
    # Positive pitch looks down, positive yaw looks left.
    assert vg.camera_pose(ROOT / R1, [0.3, 0], config)[2, 2] < 0 < vg.camera_pose(ROOT / R1, [0, 0.3], config)[1, 2]


def test_assumed_range_error_table_is_reproducible(geometry):
    control, vg = geometry
    cfg = load("assistant/app/experiments/r1_target_control/config.json")
    vision = load("assistant/app/experiments/r1_target_control/vision_config.json")
    capture = {"rpc_midpoint_proxy_monotonic_s": 0.0, "state_near_rpc_midpoint_proxy": {
        "received_monotonic_s": 0.0, "q_rad": {"head_pitch_joint": 0.0, "head_yaw_joint": 0.0}}}
    plan = vg.combined_target([0, 0, 1], capture, ROOT / R1, cfg, vision)
    arm, T = plan["details"]["arm"], np.array(plan["details"]["camera_pose_at_capture"])
    assert plan["status"] == "planned" and arm["side"] == "right"
    axis, origin = np.array(arm["pointing_axis_xyz"]), np.array(arm["pointing_origin_m"])
    for distance, expected in CONTRACT["range_sensitivity"]["true_range_m_to_angle_error_deg"].items():
        d = T[:3, 3] + T[:3, 2] * float(distance) - origin
        error = math.degrees(math.atan2(np.linalg.norm(np.cross(axis, d)), axis @ d))
        assert error == pytest.approx(expected, abs=0.1)


def test_gesture_files_have_no_image_label_or_target():
    files = sorted((ROOT / "controller/policies/gestures").glob("*.npz"))
    files += sorted((ROOT / "test/controller_lab/motions").rglob("*.npz"))
    files = [f for f in files if f.stat().st_size]  # the repo holds empty capture files; they carry no data either
    assert files and value("dataset.in_repo") == 0
    keys, rates = set(), set()
    for path in files:
        with np.load(path, allow_pickle=False) as z:
            keys |= set(z.files)
            assert z["joint_pos"].shape[1] == 24
            if path.parent.name == "gestures":
                rates.add(float(z["fps"][0]))
    assert keys <= {"joint_pos", "fps", "torso_quat", "head_pos"}
    assert sorted(rates) == value("action.gesture")["file_fps"]


def test_p02_is_fixture_only_and_open_decisions_stay_open():
    p02 = CONTRACT["p02"]
    assert p02["fixtures_only"] is True and p02["real_position_claims_allowed"] is False
    assert p02["approach_distance"] is None and p02["gripper"] is False
    assert all(ITEMS[r]["value"] is None for r in p02["reasons"])
    for group in CONTRACT["evidence_missing"].values():
        assert all(e["item"] in ITEMS or e["item"] in (None, "metrics.threshold") for e in group)


def test_policy_proposal_covers_exactly_the_agreed_fields():
    proposal = CONTRACT["policy_proposal"]
    row = next(c for c in citations(proposal["definition"]))
    line = (ROOT / row["path"]).read_text(encoding="utf-8").splitlines()[row["line"] - 1]
    assert [f.strip() for f in line.split("|")[2].split(",")] == list(proposal["fields"])
    for name, field in proposal["fields"].items():
        assert field["sources"], name
        if field["support"] != "supported":
            assert field["value_in_source"] is None and field["nearest"], name


def test_no_private_details():
    text = "".join((LAB / n).read_text(encoding="utf-8") for n in ("contract.json", "README.md"))
    assert not re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b|/home/|sk-[A-Za-z0-9]|[\w.]+@[\w-]+\.\w", text)


def test_decided_head_envelope_is_inside_both_limits_and_runtime_range_is_still_the_old_one():
    decided = CONTRACT["decisions"]
    boxes = [c["value"] for c in ITEMS["head.command_limits"]["candidates"]]
    for axis in ("pitch", "yaw"):
        assert decided["head_envelope_rad"][axis] == [max(b[axis][0] for b in boxes), min(b[axis][1] for b in boxes)]
    assert decided["arm_joints_per_side"]["value"] == value("arm.dof_target") == value("arm.dof_in_repo")
    runtime = load("assistant/app/experiments/r1_target_control/vision_config.json")["assumed_range_m"]
    assert decided["assumed_range_m"] == {**decided["assumed_range_m"], "value": 1.0, "runtime_value": runtime}
