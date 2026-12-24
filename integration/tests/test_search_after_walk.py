"""A search right after a walk: the body still turns. A picture taken then is thrown away and taken again, and it never ends the order at once. No robot."""
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
P4 = ROOT / "assistant/app/experiments/r1_object_grounding/p4_search"
for folder in (P4, ROOT / "assistant/app"):
    sys.path.insert(0, str(folder))
CONFIG = json.loads((P4 / "config.json").read_text())
FOUND = {"decision": "selected", "identity_key": "x", "bbox": [.4, .4, .6, .6]}
LOOK_S = .35   # the camera and YOLO


def turning(*parts):
    """heading(t) and speed(t) of a body that turns with (until second, degrees per second) and then stands."""
    def at(t):
        heading, last = -374., 0.
        for until, speed in parts:
            if t < until:
                return heading + speed * (t - last), speed
            heading, last = heading + speed * (until - last), until
        return heading, 0.
    return at


# 2026-12-24 15:52: -8 to -9 deg/s when the search began, one short lull in which it seemed to stand, then on.
LULL = turning((.8, -8.5), (.97, 0.), (3., -12.))
RESTLESS = turning(*[(k * .75 + part, speed) for k in range(400) for part, speed in ((.17, 0.), (.75, -20.))])


def search(body, face_only=True, pictures=6):
    from backends import Replay
    from search import Search

    class World(Replay):
        def __init__(self):
            super().__init__({"observations": [dict(FOUND) for _ in range(pictures)]})
            self.used = []

        def state(self):
            heading, speed = body(self.t)
            return dict(super().state(), body_heading_deg=heading, body_speed_deg_s=speed)

        def capture_view(self):
            seen = super().capture_view()
            return dict(seen, image_sha256="%.3f" % self.t, capture_dir="here")

        def process_view(self, query, captured):
            self.t += LOOK_S
            self.used.append(captured["captured_at_s"])
            return dict(super().process_view(query, captured), target_heading_deg=captured["pose"]["body_heading_deg"], target_elevation_deg=-20.)
    world = World()
    engine = Search(world, dict(CONFIG, front_gate=True, face_only=face_only))
    return engine.run("x"), engine, world


def test_a_picture_from_a_turning_body_is_taken_again():
    result, engine, world = search(LULL)
    refused = [e for e in engine.events if e["state"] == "PICTURE_REFUSED"]
    assert result["status"] == "found" and len(refused) == 1 and "robot moved" in refused[0]["reason"]
    assert abs(refused[0]["body_actual_deg"] - refused[0]["body_target_deg"]) > CONFIG["body_tolerance_deg"]
    # what is used comes from the pose where the body stands in the end
    assert result["action"]["target_heading_deg"] == pytest.approx(LULL(99.)[0]) and world.used[-1] > 3.


def test_a_robot_that_stands_needs_one_picture():
    result, engine, _ = search(turning())
    assert result["status"] == "found" and result["captures"] == 1 and not any(e["state"] == "PICTURE_REFUSED" for e in engine.events)


def test_a_body_that_never_rests_ends_after_a_few_pictures():
    result, engine, _ = search(RESTLESS)
    refused = sum(e["state"] == "PICTURE_REFUSED" for e in engine.events)
    assert result["status"] == "failed" and "moved" in result["reason"] and refused == 3


def test_the_tolerances_are_the_same_as_before():
    assert (CONFIG["body_tolerance_deg"], CONFIG["head_tolerance_deg"], CONFIG["waist_tolerance_deg"], CONFIG["speed_tolerance_deg_s"]) == (3, 2, 10, 2)


@pytest.mark.parametrize("faced,said", [
    ({"status": "not_found_in_observed_views", "answer": "a"}, "Mình không tìm lại được nó, bạn chỉ giúp mình nhé."),
    ({"status": "target_lost_after_recenter", "answer": "a"}, "Mình không tìm lại được nó, bạn chỉ giúp mình nhé."),
    ({"status": "failed", "reason": "ValueError: robot moved during perception", "answer": "Mình chưa làm xong được, bạn nói lại lần nữa nhé."},
     "Mình chưa làm xong được, bạn nói lại lần nữa nhé."),
    ({"status": "needs_clarification", "answer": "Cái đỏ hay cái xanh?"}, "Cái đỏ hay cái xanh?")])
def test_not_found_again_is_said_only_when_it_looked_and_did_not_see_it(faced, said, tmp_path):
    import threading
    sys.path.insert(0, str(ROOT / "assistant/runtime"))
    from r1_assistant import backends
    profile = json.loads((ROOT / "assistant/config/approach.json").read_text())
    profile["execute"] = True
    (tmp_path / "approach.json").write_text(json.dumps(profile))
    robot = backends.RobotBackends.__new__(backends.RobotBackends)
    robot.config = {"mode": "execute", "poll_s": .005, "approach_config": str(tmp_path / "approach.json"),
                    "search": {"approach_search": True, "relocate_rounds": 2, "relocate_time_s": 150}}
    answers = [{"status": "found", "action": {"look": {}}}, faced]
    robot._face = lambda *a: answers.pop(0)
    robot._approach_round = lambda *a: ({"state": "STOPPED", "reason": "target_lost: appearance_mismatch", "legs_used": 1}, .5)
    robot._search_blocked = lambda *a: None
    result = robot._approach({"query": "bình cứu hỏa"}, threading.Event(), lambda state: None)
    assert result["status"] == faced["status"] and result["answer"] == said
