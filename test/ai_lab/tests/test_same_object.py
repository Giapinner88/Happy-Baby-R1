"""One object from the search to the walk: three-view scan, confirm look, hand-over and match in the walk's first picture."""
import hashlib
import json
import math
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "assistant/app"
P4 = APP / "experiments/r1_object_grounding/p4_search"
sys.path[:0] = [str(P4), str(APP), str(APP / "experiments/r1_target_control"), str(ROOT / "assistant/runtime")]
import backends as p4  # noqa: E402
import front_gate as fg  # noqa: E402
import search as search_mod  # noqa: E402
import vision_geometry as vg  # noqa: E402
from ai_modules.vision import seed_match  # noqa: E402

URDF = APP / "assets/R1.urdf"


def wrap(a):
    return (a + 180) % 360 - 180


class World(p4.FeedbackReplay):
    """Objects at headings; a camera view of +-62 deg. The search sees what is there, `prefer` decides between twins."""

    def __init__(self, objects, prefer=lambda seen: seen[0], vanish_after=None):
        super().__init__({"synthetic": True})
        self.objects, self.prefer, self.vanish_after = list(objects), prefer, vanish_after
        self.expected, self.views, self.released = None, [], 0

    def stop(self):
        super().stop()
        self.head_goal = 0.   # the agent's stop gives the head back

    def capture_view(self):
        return {"pose": self.state(), "captured_at_s": self.now(), "image_sha256": "s%d" % len(self.views), "capture_dir": "/c%d" % len(self.views)}

    def process_view(self, query, captured):
        pose = captured["pose"]
        self.views.append((round(pose["body_heading_deg"]), round(pose["waist_yaw_deg"]), round(pose["head_yaw_deg"])))
        camera = pose["body_heading_deg"] + pose["waist_yaw_deg"] + pose["head_yaw_deg"]
        there = [] if self.vanish_after is not None and len(self.views) > self.vanish_after else self.objects
        seen = [o for o in there if abs(wrap(o - camera)) <= 62]
        if self.expected and seen:
            near = [o for o in seen if abs(wrap(o - self.expected["heading_deg"])) <= self.expected["tolerance_deg"]]
            seen = near if self.expected["required"] else near or seen
        base = {"observation_id": "o%d" % len(self.views), "image_sha256": captured["image_sha256"], "pose": pose, "captured_at_s": captured["captured_at_s"]}
        if not seen:
            return dict(base, decision="not_found", target_heading_deg=camera)
        return dict(base, decision="selected", target_heading_deg=self.prefer(seen), bbox=[.4, .4, .5, .5], identity_key="laptop")


def config(**changes):
    return {**json.loads((P4 / "config.json").read_text()), "front_gate": True, "face_only": True, "settle_samples": 1, **changes}


# The installed scan turns the waist and leaves the feet where they are; "body_steps" steps around as before.
MOST_VIEWS = {"waist": 5, "body_steps": 3}


def test_the_installed_scan_turns_the_waist():
    assert config()["scan_mode"] == "waist"


@pytest.mark.parametrize("mode", MOST_VIEWS)
@pytest.mark.parametrize("heading", range(-180, 180, 15))
def test_the_scan_covers_every_direction(heading, mode):
    world = World([heading])
    result = search_mod.Search(world, config(scan_mode=mode)).run("cái laptop")
    assert result["status"] == "found", result["reason"]
    assert abs(wrap(world.body - heading)) <= 5.5
    assert len(world.views) <= MOST_VIEWS[mode] + 1   # all views to find it and one to confirm it
    assert result["action"]["look"]["target_heading_deg"] == heading


def test_an_empty_room_costs_five_pictures_without_a_step():
    world = World([])
    result = search_mod.Search(world, config()).run("cái laptop")
    assert result["status"] == "not_found_in_observed_views"
    assert world.views == [(0, 0, 0), (0, 60, 0), (0, 95, 25), (0, -60, 0), (0, -85, -35)]   # body, waist, head
    assert world.body == world.waist == 0   # the feet never turned and the waist is back in the middle
    assert sum(high - low for low, high in result["angular_coverage"]["unobserved_intervals_deg"]) < 1   # and it knows that it saw everything


def test_an_empty_room_costs_three_pictures_front_left_right_when_the_body_steps():
    world = World([])
    result = search_mod.Search(world, config(scan_mode="body_steps")).run("cái laptop")
    assert result["status"] == "not_found_in_observed_views" and len(world.views) == 3
    assert [waist for _, waist, _ in world.views] == [0, 0, 0]
    (body0, _, head0), (body1, _, head1), (body2, _, head2) = world.views
    assert (body0, head0) == (0, 0) and head1 == pytest.approx(25, abs=2) and head2 == pytest.approx(-35, abs=2)
    assert body1 == pytest.approx(93, abs=4) and body2 == pytest.approx(-86, abs=5)


def test_the_assistant_sees_the_turn_to_an_object_behind_before_the_body_moves(tmp_path):
    """The real search writes the event that the assistant announces the find with, and only for an object that needs the turn."""
    from r1_assistant import backends

    def run(heading):
        world, seen = World([heading]), []
        robot = object.__new__(backends.RobotBackends)
        robot.search = SimpleNamespace(ACTIVE={"output": tmp_path})
        looks, moves = world.process_view, world.move_body
        world.process_view = lambda *a: (seen.append(("look", robot._search_wrote("TARGET_TURN"))), looks(*a))[1]
        world.move_body = lambda to: (seen.append(("turn", robot._search_wrote("TARGET_TURN"))), moves(to))[1]

        def act(observation, limit):
            if abs(wrap(observation["target_heading_deg"] - world.body)) > 120:
                raise ValueError("unreachable_without_steps")
            return {"status": "command_completed"}
        world.act_with_waist = act
        with (tmp_path / "events.jsonl").open("w") as log:
            emit = lambda event: (log.write(json.dumps(dict(event, round=1), ensure_ascii=False) + "\n"), log.flush())
            assert search_mod.Search(world, config(face_only=False), emit).run("cái laptop")["status"] == "found"
        return seen
    behind, in_front = run(180), run(20)
    assert behind[-2:] == [("turn", True), ("look", True)] and {told for _, told in behind[:-2]} == {False}
    assert in_front == [("look", False)]


@pytest.mark.parametrize("vanish_after,settles", [(None, 2), (0, 3)])
def test_the_picture_after_a_turn_waits_only_once_for_the_robot_to_stand_still(vanish_after, settles):
    world, calls = World([60], vanish_after=vanish_after), []
    search = search_mod.Search(world, config(known_target={"heading_deg": 60., "elevation_deg": 0.}))
    settle = search.settle
    search.settle = lambda *a, **k: (calls.append(len(world.views)), settle(*a, **k))[1]
    action = search.face_target({"observation_id": "known", "target_heading_deg": 60., "target_elevation_deg": 0.})
    if vanish_after is None:
        assert search.confirm_faced("laptop", action)["target_heading_deg"] == 60
    else:
        with pytest.raises(search_mod.Finished):
            search.confirm_faced("laptop", action)
    assert len(calls) == settles   # before the turn, after it, and once more only before a second try


def test_a_turned_waist_or_an_older_stop_is_checked_again_before_the_picture():
    for change in (lambda s: setattr(s, "still", (s.b.now(), 0, 45)), lambda s: setattr(s, "still", (s.b.now() - 1., 0, 0))):
        world = World([0])
        search, calls = search_mod.Search(world, config()), []
        settle = search.settle
        search.settle = lambda *a, **k: (calls.append(1), settle(*a, **k))[1]
        change(search)
        search.look_again("laptop", (0., None))
        assert calls == [1]


@pytest.mark.parametrize("status", ["timeout", "unavailable", "error"])
def test_a_view_the_verifier_could_not_judge_is_not_an_empty_room(status):
    class Broken(World):
        def process_view(self, query, captured):
            return dict(super().process_view(query, captured), verifier_status=status)
    result = search_mod.Search(Broken([]), config()).run("cái laptop")
    assert result["status"] == "failed" and result["reason"].endswith("verifier " + status)
    # The same broken verifier does not hide an object that another view confirms.
    assert search_mod.Search(World([0.]), config()).run("cái laptop")["status"] == "found"


def test_without_body_turns_only_the_head_looks_around():
    world = World([])
    search_mod.Search(world, config(enable_body=False)).run("cái laptop")
    assert [v[0] for v in world.views] == [0, 0, 0] and [v[2] for v in world.views] == pytest.approx([0, 25, -25], abs=2)


def test_the_twin_is_never_confirmed():
    """After the turn the detector would rather take the other laptop; only the chosen one may be handed over."""
    first = []

    def prefer(seen):
        first.append(1)
        return max(seen) if len(first) == 1 else min(seen)
    result = search_mod.Search(World([40, -12], prefer), config()).run("cái laptop")
    assert result["status"] == "found" and result["action"]["look"]["target_heading_deg"] == 40


def test_an_object_gone_after_the_turn_starts_no_walk():
    world = World([40], vanish_after=1)
    result = search_mod.Search(world, config()).run("cái laptop")
    assert result["status"] == "target_lost_after_recenter" and len(world.views) == 3


def test_a_provider_that_jumps_between_twins_is_refused():
    """The robot follows an object that moved once, not for ever."""
    world = World([40, -12], prefer=lambda seen: seen[0])
    world.process_view_plain = world.process_view

    def process(query, captured):
        world.expected = None
        o = world.process_view_plain(query, captured)
        return dict(o, target_heading_deg=[40, -12][(len(world.views) - 1) % 2] if len(world.views) < 4 else 40 if o["pose"]["body_heading_deg"] < 0 else -12)
    world.process_view = process
    assert search_mod.Search(world, config()).run("cái laptop")["status"] == "target_lost_after_recenter"


# ---------------------------------------------------------------- geometry and candidate filter
def test_the_waist_counts_in_the_heading():
    q = {"waist_roll_joint": .02, "waist_yaw_joint": math.radians(4.5)}
    point = [2., .3, -.4]
    body = vg.waist_to_body(vg.body_to_waist(point, q, URDF), q, URDF)
    assert body == pytest.approx(point, abs=1e-9)
    straight = vg.waist_to_body([2., 0., 0.], q, URDF)
    assert math.degrees(math.atan2(straight[1], straight[0])) == pytest.approx(4.5, abs=.3)


def gate_backend(tmp_path, q, tilt):
    """`tilt`: how far the camera looks down (deg). The robot's own file says 22 and the repository's says 0."""
    s, c = math.sin(math.radians(tilt)), math.cos(math.radians(tilt))
    vision = dict(json.loads((APP / "experiments/r1_target_control/vision_config.json").read_text()),
                  optical_to_head_rotation=[[0, -s, c], [-1, 0, 0], [0, -c, -s]])
    b = object.__new__(p4.FrontGatePipelineBackend)
    b.transport, b.args = SimpleNamespace(), []
    b.setup = (APP / "experiments/r1_target_control", vision, APP / "data/calibration/r1_camera.npz", URDF)
    (tmp_path / "capture.json").write_text(json.dumps({"state_near_rpc_midpoint_proxy": {"q_rad": q}}))
    return b


@pytest.mark.parametrize("tilt", [0, 22])
def test_the_filter_keeps_the_object_in_the_expected_direction(tmp_path, tilt):
    q = {"head_pitch_joint": 0., "head_yaw_joint": 0., "waist_roll_joint": 0., "waist_yaw_joint": 0.}
    b, captured = gate_backend(tmp_path, q, tilt), {"pose": {"body_heading_deg": 350.}}
    left, right = {"bbox_px": [300, 340, 360, 400]}, {"bbox_px": [950, 340, 1010, 400]}
    see = lambda heading, required: (setattr(b, "expected", {"heading_deg": heading, "elevation_deg": None, "tolerance_deg": 10, "required": required}),
                                     b.near_expected(tmp_path, captured, (720, 1280, 3), [right, left]))[1]
    assert see(350 + 39 - 360, True) == [left] and see(350 - 38, True) == [right]
    assert see(-100, True) == [] and see(-100, False) == [right, left] and see(29, False) == [left]
    b.expected = None
    assert b.near_expected(tmp_path, captured, (720, 1280, 3), [right, left]) == [right, left]


@pytest.mark.parametrize("tilt", [0, 22])
def test_two_objects_one_above_the_other_are_told_apart(tmp_path, tilt):
    q = {"head_pitch_joint": 0., "head_yaw_joint": 0., "waist_roll_joint": 0., "waist_yaw_joint": 0.}
    b, captured = gate_backend(tmp_path, q, tilt), {"pose": {"body_heading_deg": 0.}}
    upper, lower = {"bbox_px": [600, 380, 660, 420]}, {"bbox_px": [600, 455, 660, 495]}
    (heading, high), (_, low) = b.directions(tmp_path, captured, (720, 1280, 3), [upper["bbox_px"], lower["bbox_px"]])
    assert high > low + 6 and low < 0
    b.expected = {"heading_deg": heading, "elevation_deg": low, "tolerance_deg": 6, "required": True}
    assert b.near_expected(tmp_path, captured, (720, 1280, 3), [upper, lower]) == [lower]
    assert b.near_expected(tmp_path, captured, (720, 1280, 3), [upper]) == []


@pytest.mark.parametrize("face_only", [True, False])
def test_a_search_before_a_walk_takes_the_direction_and_plans_no_arm(tmp_path, monkeypatch, face_only):
    """2026-12-24: after YOLO had the object, the arm plan and its pictures cost about 0.9 s of every look, for a robot that only had to turn."""
    import hashlib
    q = {"head_pitch_joint": 0., "head_yaw_joint": 0., "waist_roll_joint": 0., "waist_yaw_joint": 0.}
    b, box = gate_backend(tmp_path, q, 22), {"x_min": 700, "y_min": 500, "x_max": 740, "y_max": 600}
    picture = (np.random.default_rng(1).integers(0, 255, (720, 1280, 3))).astype("uint8")
    import cv2
    cv2.imwrite(str(tmp_path / "frame.jpg"), picture)
    sha = hashlib.sha256((tmp_path / "frame.jpg").read_bytes()).hexdigest()
    (tmp_path / "capture.json").write_text(json.dumps({"image_sha256": sha, "state_near_rpc_midpoint_proxy": {"q_rad": q}}))
    b.out, b.index, b.looked, b.seen, b.expected, b.cancel_event, b.turn_id, b.scope = tmp_path / "out", 0, [], [], None, None, "t", "search"
    b.perception_lock = threading.Lock()
    b.pipeline = SimpleNamespace(config={"verifier_backend": "qwen", "max_candidates": 5}, evaluate_view=lambda *a, **k: {
        "decision": "selected", "bbox_norm_1000": box, "bbox": [.7, .5, .74, .6], "label": "chair"})
    monkeypatch.setattr(b, "_plan_local_selected", lambda *a: {"planned": True})
    if face_only:
        b.face_only = True
    captured = {"capture_dir": str(tmp_path), "image_sha256": sha, "captured_at_s": 1., "pose": {"body_heading_deg": 100., "head_yaw_deg": 0.}}
    seen = b.process_view("chair", captured)
    if not face_only:
        assert seen == {"planned": True}
        return
    heading, elevation = b.directions(tmp_path, captured, picture.shape, [[896, 360, 947.2, 432]])[0]
    assert (seen["target_heading_deg"], seen["target_elevation_deg"]) == pytest.approx((heading, elevation)) and heading < 95
    assert seen["decision"] == "selected" and seen["bbox"] == [.7, .5, .74, .6] and seen["image_sha256"] == sha
    assert sorted(p.name for p in (tmp_path / "out/view_001").rglob("*") if p.is_file()) == ["capture.json", "frame.jpg", "front_gate.json"]
    (tmp_path / "frame.jpg").write_bytes(b"another picture")
    with pytest.raises(Exception):
        b._direction_only(2, captured, tmp_path, tmp_path / "out/view_001", seen, picture.shape)


def test_the_filter_runs_before_the_verifier():
    seen = []
    det = SimpleNamespace(detect=lambda image, cls, *, image_id, turn_id, score_threshold, max_candidates: [
        {"candidate_id": fg.make_candidate_id(image_id, turn_id, n), "tag": "R%d" % n, "image_id": image_id, "turn_id": turn_id, "class_name": cls,
         "score": .9, "bbox_px": box, "bbox_norm_1000": {"x_min": 1, "y_min": 1, "x_max": 9, "y_max": 9}} for n, box in ((1, [10, 10, 90, 90]), (2, [200, 10, 290, 90]))])

    def verifier(**kw):
        seen.append([c["tag"] for c in kw["candidates"]])
        return {"verdict": "selected", "selected_id": kw["candidates"][0]["candidate_id"], "image_id": kw["image_id"], "turn_id": kw["turn_id"]}
    pipe = fg.FrontGatePipeline({"enabled": True, "verifier_backend": "none"}, detector=det, verifier=verifier)
    image = np.random.default_rng(1).integers(0, 255, (480, 640, 3), np.uint8)
    out = pipe.evaluate_view(image, "Tìm laptop", image_id="i", turn_id="t", candidate_filter=lambda c: c[1:])
    assert seen == [["R2"]] and out["selected_candidate"]["tag"] == "R2"
    assert pipe.evaluate_view(image, "Tìm laptop", image_id="i", turn_id="t", candidate_filter=lambda c: [])["gate_status"] == "no_candidate"


def test_tiles_find_small_objects_once_and_drop_cut_ones(monkeypatch):
    d = fg.Yolo26Detector("/none")
    truth = (500., 300., 560., 350.)   # lies in the first (0-560) and the second (360-920) tile
    offsets = iter([0, 0, 360, 720])

    def boxes(image, cls, threshold):
        x0 = next(offsets)
        if image.shape[1] == 1280:
            return []
        a, b = max(truth[0], x0) - x0, min(truth[2], x0 + image.shape[1]) - x0
        return [(.95 if x0 == 0 else .6, (a, truth[1], b, truth[3]), cls, None, None, (0., ""))] if b > a else []
    monkeypatch.setattr(d, "_boxes", boxes)
    found = d.detect(np.zeros((720, 1280, 3), np.uint8), "laptop", image_id="i", turn_id="t")
    assert [c["bbox_px"] for c in found] == [[500, 300, 560, 350]] and found[0]["score"] == .6   # 0.95 came from the box at the cut


# ---------------------------------------------------------------- match in the first picture of the walk
def scene(shift=(0, 0), twin=None, thing=True):
    rng = np.random.default_rng(3)
    image = cv2.GaussianBlur(rng.integers(60, 200, (720, 1280, 3), np.uint8), (0, 0), 9)
    patch = np.random.default_rng(5).integers(0, 255, (60, 90, 3), np.uint8)
    for at in ([(600 + shift[0], 400 + shift[1])] if thing else []) + ([twin] if twin else []):
        image[at[1]:at[1] + 60, at[0]:at[0] + 90] = patch
    return image


def look(tmp_path, image, stamp=100.):
    data = cv2.imencode(".jpg", image)[1].tobytes()
    (tmp_path / "frame.jpg").write_bytes(data)
    return {"image": str(tmp_path / "frame.jpg"), "image_sha256": hashlib.sha256(data).hexdigest(), "captured_at_s": stamp,
            "bbox": [600 / 1280, 400 / 720, 690 / 1280, 460 / 720]}


def test_the_same_object_is_found_after_a_small_sway(tmp_path):
    out = seed_match.match_seed(look(tmp_path, scene()), scene((23, -11)), 104.)
    assert out["decision"] == "selected" and out["shift_px"] == [23, -11]
    assert out["xyxy"] == pytest.approx([623, 389, 713, 449], abs=1)


@pytest.mark.parametrize("now, image, reason", [
    (104., dict(thing=False), "object_not_there_any_more"),
    (104., dict(thing=False, twin=(200, 400)), "object_not_there_any_more"),   # only the twin is left, outside the window
    (104., dict(twin=(600, 480)), "two_places_fit"),
    (131., dict(), "look_too_old"), (99., dict(), "look_too_old")])
def test_doubt_never_selects(tmp_path, now, image, reason):
    out = seed_match.match_seed(look(tmp_path, scene()), scene(**image), now)
    assert (out["decision"], out["reason"], out["xyxy"]) == ("not_found", reason, None)


def test_a_replaced_picture_is_an_error(tmp_path):
    target = look(tmp_path, scene())
    (tmp_path / "frame.jpg").write_bytes(b"x")
    with pytest.raises(ValueError):
        seed_match.match_seed(target, scene(), 101.)


# ---------------------------------------------------------------- the assistant hands it over
def test_the_walk_gets_the_look_and_the_next_search_the_last_direction(tmp_path, monkeypatch):
    from r1_assistant import backends
    profile = tmp_path / "approach.json"
    profile.write_text(json.dumps(dict(json.loads((ROOT / "assistant/config/approach.json").read_text()), execute=True)))
    robot = object.__new__(backends.RobotBackends)
    robot.config = {"mode": "execute", "approach_config": str(profile), "poll_s": .01, "search": {"approach_search": True, "relocate_rounds": 2}}
    faces, walks = [], []

    def face(task, cancel, progress):
        faces.append(task.get("prefer_heading_deg"))
        return {"status": "found", "action": {"look": {"n": len(faces)}}}

    def walk(task, cancel, progress, config, admit=None):
        walks.append(task["target"])
        if len(walks) == 1:
            return {"state": "STOPPED", "reason": "target_lost: x", "last_look": {"stamp": 5., "point": [1., 1., 0.]}}, .5
        return {"state": "STOPPED", "reason": "estimated_visual_goal"}, .5
    monkeypatch.setattr(robot, "_face", face)
    monkeypatch.setattr(robot, "_approach_round", walk)
    monkeypatch.setattr(robot, "_search_blocked", lambda *a: None)
    monkeypatch.setattr(robot, "_point", lambda *a: {"status": "pointed"})
    monkeypatch.setattr(robot, "_agent", lambda method, **k: {"body_heading_deg": 100., "moved_since": {"turned_deg": 10.}})
    assert robot._approach({"action": "approach", "query": "laptop"}, threading.Event(), lambda s: None)["status"] == "estimated_goal"
    assert walks == [{"n": 1}, {"n": 2}] and faces[0] is None and faces[1] == pytest.approx(135.)
