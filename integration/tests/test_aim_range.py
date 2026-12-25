"""The range of things that do not stand on the floor: for the arm, and the same one for the walk (keyboard and TV of the simulation, 2026-12-24)."""
import json
import math
import sys

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")
from test_pointing_range import APP, CALIBRATION, FLOOR, ROOT, URDF, WH, aim_off_deg, body_camera, code, pixel  # noqa: E402,F401

SEARCH = APP / "experiments/r1_object_grounding/p4_search"


def joints(code, waist=0.0):
    q = {name: 0.0 for name in code.geometry.limits(URDF, code.control)}
    q.update(waist_roll_joint=0.0, waist_yaw_joint=math.radians(waist), head_pitch_joint=0.0, head_yaw_joint=0.0)
    return q


def box_of(code, q, x, y, base, size):
    """The picture box of a block (depth, width, height) whose middle is over (x, y) of the pelvis."""
    d, w, h = size
    corners = [pixel(code, q, [x + a * d / 2, y + b * w / 2, FLOOR + base + c * h]) for a in (-1, 1) for b in (-1, 1) for c in (0, 1)]
    (u0, v0), (u1, v1) = np.min(corners, axis=0), np.max(corners, axis=0)
    return [max(0., u0), max(0., v0), min(float(WH[0]), u1), min(float(WH[1]), v1)]


def capture_of(q):
    return {"image_sha256": "p", "rpc_midpoint_proxy_monotonic_s": 5.0, "state_near_rpc_midpoint_proxy": {
        "received_monotonic_s": 5.0, "q_rad": q, "imu_quaternion_wxyz": [1.0, 0.0, 0.0, 0.0]}}


def aim(code, q, box, sample, target):
    from ai_modules.vision.openai_grounding import optical_ray
    ray = optical_ray([(box[0] + box[2]) / 2, (box[1] + box[3]) / 2], WH, CALIBRATION)["unit_xyz"]
    planned = code.geometry.combined_target(ray, capture_of(q), URDF, code.control, code.vision, range_sample=sample)
    assert planned["status"] == "planned"
    return aim_off_deg(planned["details"], code.geometry.body_to_waist(target, q, URDF))


SIZES = {"bottle": (.08, .08, .25), "keyboard": (.15, .43, .03), "laptop": (.25, .34, .23), "tv": (.1, .9, .55), "cup": (.1, .1, .1)}


def on_desk(code, word, x, height, y=0.0):
    q, size = joints(code), SIZES[word]
    box = box_of(code, q, x, y, height, size)
    near = max(.3, x - .35)
    foot = max(near, .45)       # what is nearer is below the picture
    desk = [*box_of(code, q, foot + .35, 0., 0., (.7, 1.4, height))[:3], 0.]
    desk[3] = float(WH[1]) if near < .62 else box_of(code, q, near + .35, 0., 0., (.7, 1.4, height))[3]
    found = code.depth.thing_range(box, WH, capture_of(q), URDF, code.vision, CALIBRATION, word, [(.8, desk, "desk"), (.9, box, word)])
    return q, box, found, [x, y, FLOOR + height + size[2] / 2]


@pytest.mark.parametrize("word", ["bottle", "keyboard", "laptop", "cup"])
@pytest.mark.parametrize("height", [.68, .74, .80])
@pytest.mark.parametrize("x", [1.0, 1.5, 2.0, 3.0])
def test_the_arm_aims_at_a_thing_on_a_desk_of_any_usual_height(code, word, height, x):
    q, box, found, target = on_desk(code, word, x, height)
    new = aim(code, q, box, code.depth.range_of_thing(found, capture_of(q), code.vision), target)
    assert found["furniture"] == "desk" and found["on"] != "floor" and abs(found["base_height_m"] - height) < .2
    assert new < (9. if x == 1. else 5.)
    old = aim(code, q, box, code.depth.floor_range(box, WH, capture_of(q), URDF, code.vision, CALIBRATION), target)
    if x == 1.:
        assert new < old / 2


@pytest.mark.parametrize("word", ["keyboard", "bottle"])
def test_right_in_front_of_the_desk_the_range_is_that_of_the_desk_and_not_of_the_floor(code, word):
    q, box, found, target = on_desk(code, word, .6, .76)
    truth = float(np.linalg.norm(np.array(target) - body_camera(code, q)[:3, 3]))
    old = code.depth.floor_range(box, WH, capture_of(q), URDF, code.vision, CALIBRATION)["value_m"]
    assert old > 1.7 * truth and abs(found["range_m"] - truth) < .25 * truth


def test_a_thing_on_the_floor_keeps_the_measured_floor_range(code):
    q = joints(code)
    for x in (1.2, 2.0, 3.0):
        box = box_of(code, q, x, 0., 0., (.02, .18, .5))
        found = code.depth.thing_range(box, WH, capture_of(q), URDF, code.vision, CALIBRATION, "fire extinguisher")
        sample = code.depth.range_of_thing(found, capture_of(q), code.vision)
        old = code.depth.floor_range(box, WH, capture_of(q), URDF, code.vision, CALIBRATION)
        assert sample["source"] == "ground_plane" and found["on"] == "floor" and found["base_height_m"] == 0.
        assert found["front_m"] == pytest.approx(old["value_m"], rel=.01) and 0 < sample["value_m"] - old["value_m"] < .12   # to its middle


@pytest.mark.parametrize("x", [2.0, 3.5])
def test_a_plant_on_the_floor_behind_a_near_desk_keeps_its_distance(code, x):
    """A desk box over the whole width, cut off below: it got 0.88 m for 2.10 m, and a walk would have said that it had arrived."""
    q = joints(code)
    box = box_of(code, q, x, 0., 0., (.45, .5, .9))
    truth = x - .225 - body_camera(code, q)[0, 3]
    for others in ([(.81, [0., box[3] - 125., 1277., 718.], "desk")], [(.56, [0., box[3] - 54., 1255., 718.], "desk")]):
        found = code.depth.thing_range(box, WH, capture_of(q), URDF, code.vision, CALIBRATION, "potted plant", others)
        assert found["on"] == "floor" and abs(found["planar_m"] - truth) < .15 * truth


def test_an_unknown_word_and_a_bad_pose_say_nothing(code):
    q = joints(code)
    box = box_of(code, q, 2., 0., .7, SIZES["bottle"])
    assert code.depth.thing_range(box, WH, capture_of(q), URDF, code.vision, CALIBRATION, None) is None
    assert code.depth.thing_range(box, WH, capture_of(q), URDF, code.vision, CALIBRATION, "gizmo") is None
    bad = capture_of(q)
    bad["state_near_rpc_midpoint_proxy"]["imu_quaternion_wxyz"] = [0.0] * 4
    assert code.depth.thing_range(box, WH, bad, URDF, code.vision, CALIBRATION, "bottle") is None


def test_every_word_of_the_detector_has_a_size(monkeypatch):
    monkeypatch.syspath_prepend(str(SEARCH))
    monkeypatch.syspath_prepend(str(APP))
    import front_gate
    from ai_modules.vision.object_range import PLACES, SUPPORTS, THINGS
    assert not set(front_gate.VOCABULARY) - set(THINGS)
    assert all(len(row) == len(SUPPORTS) and sum(row) == pytest.approx(1.) for row in PLACES.values())


def test_the_detector_names_the_furniture_without_a_second_look(monkeypatch):
    monkeypatch.syspath_prepend(str(SEARCH))
    import front_gate
    detector = front_gate.Yolo26Detector("/none")
    detector.open_vocabulary, detector.names = True, ("bottle", "desk", "chair")
    runs = []

    class Session:
        def run(self, _, inputs):
            runs.append(1)
            whole = len(runs) == 1
            raw = np.full((1, 3, 3), -9., np.float32)
            raw[0, 0, 0], raw[0, 1, 1], raw[0, 2, 2] = (3., 2., 1.) if whole else (-9., -9., -9.)
            centre = lambda x0, y0, x1, y1: [(x0 + x1) / 4 / 640, ((y0 + y1) / 4 + 140) / 640, (x1 - x0) / 2 / 640, (y1 - y0) / 2 / 640]
            return raw, np.array([[centre(600, 300, 640, 400), centre(300, 360, 1000, 700), centre(20, 300, 200, 700)]], np.float32)
    monkeypatch.setattr(detector, "_get_session", Session)
    found = detector.detect(np.zeros((720, 1280, 3), np.uint8), "bottle", image_id="i", turn_id="t")
    assert len(runs) == 4       # the whole picture and three tiles, as before
    assert [f[2] for f in found[0]["furniture"]] == ["desk"]


# ---- the same range for the walk ----

def carried(code, support):
    from ai_modules.vision.object_range import Carried
    from ai_modules.vision.range_calibration import validate_config
    config = validate_config({"enabled": True, "ground_plane_enabled": True, "object_on_floor": True, "require_mount_verified": False})
    with np.load(CALIBRATION) as cal:
        return Carried(support, config, cal["camera_matrix"], cal["dist_coeffs"]), config


def walk(code, held, base, size, way):
    q = joints(code)
    pose = {"status": "diagnostic_pose", "T_body_camera": body_camera(code, q).tolist(), "imu_quaternion_wxyz": [1.0, 0.0, 0.0, 0.0]}
    out = []
    for x in way:
        track = {"bbox_xyxy_pixels": box_of(code, q, x, 0., base, size)}
        estimate, point, meta = held.measure({"status": "floor_only", "range_m": None}, None, pose, track, object_on_floor=True, image_size_hw=(720, 1280))
        body = np.array(pose["T_body_camera"]) @ [*point, 1.]
        out.append((estimate["planar_range_m"], meta["selected_source"], body[:3]))
    return out


def test_the_walk_to_a_tv_on_a_cabinet_gets_nearer_as_fast_as_the_robot_walks(code):
    """10.6 m was read for 4.6 m, and it shrank 2.4 times as fast as the robot walked: every leg ended with stale_metric."""
    q, base, size, way = joints(code), .68, SIZES["tv"], (4.5, 3.5, 2.5, 1.5)
    box = box_of(code, q, way[0], 0., base, size)
    cabinet = box_of(code, q, way[0], 0., 0., (.5, 1.6, base))
    found = code.depth.thing_range(box, WH, capture_of(q), URDF, code.vision, CALIBRATION, "tv", [(.5, cabinet, "cabinet")])
    held, _ = carried(code, found["support"])
    new = [d for d, _, _ in walk(code, held, base, size, way)]
    floor, _ = carried(code, {"on": "floor", "p_floor": 1.})
    old = [d for d, _, _ in walk(code, floor, base, size, way)]
    assert old[0] > 1.8 * way[0] and old[0] - old[-1] > 1.8 * 3.
    assert abs(new[0] - 4.5) < .7 and abs(new[0] - new[-1] - 3.) < .6 and abs(new[-1] - 1.5) < .35
    assert .1 <= held.spread <= .5
    json.dumps(found["support"], allow_nan=False)   # it goes to the walk as JSON


@pytest.mark.parametrize("x", [.75, .9, 1.2])
def test_right_before_a_tv_the_arm_gets_its_true_height(code, x):
    """0.74 m before a TV on a cabinet the walk handed over a point 0.06 m above the pelvis at 0.94 m, as if it stood on the floor, and the arm
    pointed 37.5 deg off (simulation, 2026-12-24 17:21)."""
    from ai_modules.vision.range_calibration import aim_at_object_center
    q, base, size = joints(code), .68, SIZES["tv"]
    box = box_of(code, q, x, 0., base, size)
    desk = [10., box[3] - 100., 1000., 718.]
    found = code.depth.thing_range(box, WH, capture_of(q), URDF, code.vision, CALIBRATION, "tv", [(.76, desk, "desk")])
    target, off = [x, 0., FLOOR + base + size[2] / 2], []
    for support in (found["support"], {"on": "floor", "p_floor": 1.}):
        held, _ = carried(code, support)
        low = walk(code, held, base, size, (x,))[0][2]        # its lower edge; the walk then aims at the middle of the box
        proposal = {"T_body_camera": body_camera(code, q).tolist(), "imu_quaternion_wxyz": [1.0, 0.0, 0.0, 0.0], "estimated_point_body_m": low.tolist()}
        point = aim_at_object_center(proposal, box, *held.lens)["estimated_point_body_m"]
        plan = code.geometry.plan_point(code.geometry.body_to_waist(point, q, URDF), q, URDF, code.control, code.vision, head_required=False)
        off.append((aim_off_deg(plan["details"], code.geometry.body_to_waist(target, q, URDF)), abs(point[2] - target[2])))
    assert off[0][0] < 12. and off[0][1] < .12 and off[0][0] < off[1][0] / 2


def test_a_clock_at_the_height_of_the_camera_is_measured_by_its_size(code):
    q, base, size = joints(code), 1.05, (.05, .3, .3)
    box = box_of(code, q, 3., 0., base, size)
    found = code.depth.thing_range(box, WH, capture_of(q), URDF, code.vision, CALIBRATION, "clock")
    held, _ = carried(code, dict(found["support"], on="wall", base_height_m=1.05))
    rows = walk(code, held, base, size, (3., 2., 1.2))
    assert {source for _, source, _ in rows} == {"size"}
    assert rows[0][0] / rows[-1][0] == pytest.approx(3. / 1.2, rel=.1)
    assert all(point[2] > FLOOR + .9 for _, _, point in rows)      # and the arm that follows points up there


def test_a_target_on_the_floor_is_measured_as_before_and_one_of_unknown_height_is_not_certain(code):
    from ai_modules.vision.range_calibration import apply_range_calibration
    q = joints(code)
    pose = {"status": "diagnostic_pose", "T_body_camera": body_camera(code, q).tolist(), "imu_quaternion_wxyz": [1.0, 0.0, 0.0, 0.0]}
    track = {"bbox_xyxy_pixels": box_of(code, q, 2., 0., 0., (.2, .2, .5))}
    options = dict(object_on_floor=True, image_size_hw=(720, 1280))
    for support, spread in (({"on": "floor", "p_floor": .95}, 0.), (None, .35), ({"on": "table", "base_height_m": float("nan")}, .35)):
        held, config = carried(code, support)
        assert held.measure({"range_m": None}, None, pose, track, **options) == \
            apply_range_calibration({"range_m": None}, None, pose, track, *held.lens, config, **options)
        assert held.spread == spread and not held.raised


@pytest.mark.parametrize("p_floor,spread", [(.46, .5), (.13, .5)])
def test_a_walk_keeps_the_floor_range_while_the_thing_may_stand_there(code, p_floor, spread):
    """A tall plant 5.1 m away looks like a small one on a table at 2.3 m. The robot walked 2.93 m and the floor range shrank by 2.96 m (simulation,
    2026-12-24 15:28): it stood on the floor, and the range of the table would have said "arrived" 2.2 m before it."""
    support = {"on": "table", "p_floor": p_floor, "base_height_m": .64, "range_front_m": 2.29, "near_m": 1.49, "far_m": 5.34, "angle_rad": .3}
    size, way = (.6, .9, 1.7), (5., 3., 2.)
    unsure, sure = carried(code, support)[0], carried(code, {"on": "floor", "p_floor": 1.})[0]
    assert not unsure.raised and unsure.spread == spread
    assert [d for d, _, _ in walk(code, unsure, 0., size, way)] == [d for d, _, _ in walk(code, sure, 0., size, way)]
    assert carried(code, dict(support, p_floor=.02))[0].raised


@pytest.mark.parametrize("size", [(.45, .5, .9), (.8, .9, 1.7)])
@pytest.mark.parametrize("x", [2.5, 4., 5.4])
def test_a_plant_on_the_bare_floor_is_not_taken_for_a_small_one_on_a_table(code, size, x):
    q = joints(code)
    found = code.depth.thing_range(box_of(code, q, x, 0., 0., size), WH, capture_of(q), URDF, code.vision, CALIBRATION, "potted plant")
    assert found["on"] == "floor" and not carried(code, found["support"])[0].raised
    assert abs(found["planar_m"] - (x - size[0] / 2 - body_camera(code, q)[0, 3])) < .15 * x


def test_the_search_hands_the_height_to_the_walk(monkeypatch):
    monkeypatch.syspath_prepend(str(SEARCH))
    from search import Search
    look = {"image_sha256": "a", "bbox": [0, 0, 1, 1], "captured_at_s": 1., "target_heading_deg": 0., "support": {"on": "table"}}
    assert Search.look_of(look, {})["support"] == {"on": "table"}
    assert Search.look_of({k: v for k, v in look.items() if k != "support"}, {})["support"] is None


# ---- together with the obstacle stop ----
def test_furniture_means_the_same_for_the_range_and_for_the_obstacle_stop(code):
    from ai_modules.navigation import obstacle_stop
    from ai_modules.vision import object_range
    assert obstacle_stop.SURFACES <= set(object_range.CARRIERS)
    assert set(obstacle_stop.FLOOR_NAMES) <= obstacle_stop.SURFACES
    assert object_range.bare_floor is obstacle_stop.bare_floor


def test_the_bare_floor_called_a_desk_carries_nothing(code):
    from ai_modules.vision.object_range import object_range
    q = joints(code)
    box = box_of(code, q, 2., 0., .75, SIZES["laptop"])
    with np.load(CALIBRATION) as cal:
        lens = cal["camera_matrix"], cal["dist_coeffs"]
    alone, floor, cut, desk = (object_range("laptop", box, WH, *lens, body_camera(code, q), furniture=f) for f in (
        (), [(.86, (5., box[3] - 40, 1275., 720.), "desk")], [(.86, (90., box[3] - 40, 1275., 720.), "desk")], [(.86, (90., box[3] - 40, 1275., 700.), "desk")]))
    assert alone == floor == cut and floor["furniture"] is None and desk["furniture"] == "desk"   # `cut`: for now a desk without its foot carries nothing


def test_a_nearer_target_never_takes_anything_out_of_the_way_of_the_obstacle_stop():
    """The stop with the corrected range stops wherever the one with the plain floor range does."""
    import random
    from ai_modules.navigation.obstacle_stop import Corridor
    dice, stopped, needed = random.Random(4), 0, 0
    for _ in range(4000):
        floor_m = dice.uniform(.8, 9.)
        believed, bearing = floor_m * dice.uniform(.25, 1.), dice.uniform(-.4, .4)
        near, side = dice.uniform(.2, 1.5), dice.uniform(-.5, .5)
        row = {'word': dice.choice(['desk', 'cabinet', 'chair', 'box', 'person']), 'score': .8, 'near': near, 'left': side + .3, 'right': side - .3, 'cut': dice.random() < .3}
        speed, ends = dice.choice([0., .2, .4]), []
        for distance, up, far in ((floor_m, -.7, None), (believed, dice.uniform(-.3, .6), floor_m), (believed, .2, None)):
            way = Corridor()
            for i in range(3):
                way.move(i * .1, 0., 0.)
                way.see(i * .1, [row], i * .1)
            way.aim(.2, [distance * math.cos(bearing), distance * math.sin(bearing), up], far)
            ends.append(any(way.near(speed)))
        assert ends[1] or not ends[0], (floor_m, believed, row)
        stopped, needed = stopped + ends[0], needed + (ends[0] and not ends[2])
    assert stopped > 300 and needed > 5     # and without the floor range some of these stops would be missing


def test_the_walk_tells_the_stop_how_far_a_raised_thing_is_if_it_stands_on_the_floor(code):
    support = {"on": "table", "p_floor": .01, "base_height_m": .75, "range_front_m": 1.5, "planar_m": 1.4, "near_m": 1.3, "far_m": 1.8, "angle_rad": .3, "furniture": "desk"}
    q = joints(code)
    pose = {"status": "diagnostic_pose", "T_body_camera": body_camera(code, q).tolist(), "imu_quaternion_wxyz": [1.0, 0.0, 0.0, 0.0]}
    track = {"bbox_xyxy_pixels": box_of(code, q, 1.5, 0., .5, (.25, .34, .23))}
    def look(what):
        return carried(code, what)[0].measure({"status": "floor_only", "range_m": None}, None, pose, track, object_on_floor=True, image_size_hw=(720, 1280))
    old, point, plain = look({"on": "floor", "p_floor": 1.})
    assert point is not None and "floor_more_m" not in plain
    for height in (.4, .75, 1.1):       # 1.1 m: by the size in the picture
        new, _, meta = look(dict(support, base_height_m=height))
        assert new["planar_range_m"] + meta["floor_more_m"] >= old["planar_range_m"] - 1e-6


def unsure_walk(more=1.5, **kw):
    from test_obstacle_stop import Walk
    w = Walk(**{"blocks": lambda w: None, **kw})
    update = w.p.update

    def with_spread(event, *a, **k):
        if event:
            event["body_frame_proposal"].update(range_spread=.4, floor_more_m=more)
        return update(event, *a, **k)
    w.p.update = with_spread
    return w


def test_with_a_range_of_unsure_height_the_obstacle_stop_still_wins():
    from test_obstacle_stop import BOX, DESK
    w = unsure_walk(blocks=lambda w: BOX if w.x > .3 else None)
    assert w.end()["reason"] == "obstacle_ahead" and w.x < .5
    w = unsure_walk(desk=lambda w: DESK if w.x > .9 else None)      # the furniture of the target: arrived, and not range_unsure
    assert w.end()["reason"] == "estimated_visual_goal" and w.p.at_furniture and w.x < 1.1
    w = unsure_walk(blocks=lambda w: BOX)
    assert w.end()["reason"] == "obstacle_ahead" and w.x == 0
    w = unsure_walk(unseen_s=math.inf)
    assert w.end()["reason"] == "watch_off" and w.x == 0


def test_the_planner_hands_the_floor_range_to_the_stop():
    w = unsure_walk(more=1.5)
    for _ in range(12):
        w.step()
    assert w.p.measurement["far_m"] == pytest.approx(2.5 + 1.5, abs=.01)
    from test_obstacle_stop import Walk
    w = Walk(lambda w: None)
    for _ in range(12):
        w.step()
    assert "far_m" not in w.p.measurement
