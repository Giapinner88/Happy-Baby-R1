"""Target-loss handling in profiles A/B (2026-12-14): contract and control-logic tests, no robot evidence.

Evidence behind it (profile B runs 12:34 and 12:41): the feature tracker latched `appearance_mismatch` while the
robot braked (template score 0.62 / 0.63 against the 0.65 floor, object about 25 px wide and still visible), after
which the round dead-reckoned; at 12:41 it walked a second 0.76 m blind segment and then reported arrival.

Layers: (1) the tracker searches near its last box for a unique template peak, (2) a target still lost while the
robot stands makes the runtime ground the query again in the same round, (3) a loss never starts a blind segment.
A re-acquired or re-grounded point is used only if it agrees with the last look.
"""
import json
import math
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "assistant/app"
for path in (APP, APP / "experiments/r1_object_grounding/p6_robot_local", ROOT / "assistant/runtime"):
    sys.path.insert(0, str(path))
import runtime  # noqa: E402
from ai_modules.navigation.visual_segments import VisualSegments  # noqa: E402
from r1_assistant import backends  # noqa: E402

CONFIG = json.loads((ROOT / "assistant/config/approach.json").read_text())


def profile(name):
    return runtime.apply_profile(dict(CONFIG, approach_profile=name))


# --- Layer 1: tracker re-acquisition on synthetic images (needs OpenCV; the voice venv has none) ------------------

def feature_target():
    pytest.importorskip("cv2")
    from ai_modules.vision.feature_target import FeatureTarget
    return FeatureTarget


def make_object():
    """Smooth texture (4-px blobs): a real object's appearance survives a 5-10 % size change, pixel noise does not."""
    cv2 = pytest.importorskip("cv2")
    coarse = np.random.default_rng(7).integers(0, 255, (25, 10, 3)).astype(np.uint8)
    return cv2.GaussianBlur(cv2.resize(coarse, (40, 100), interpolation=cv2.INTER_CUBIC), (3, 3), 0)


def background():
    ramp = np.tile(np.linspace(60, 120, 640, dtype=np.float32), (360, 1))
    return np.dstack([ramp] * 3).astype(np.uint8)


def scene(placements):
    """placements: list of (x0, y0, scale)."""
    cv2 = pytest.importorskip("cv2")
    image, obj = background(), make_object()
    for x0, y0, scale in placements:
        patch = cv2.resize(obj, (int(round(40 * scale)), int(round(100 * scale))))
        image[y0:y0 + patch.shape[0], x0:x0 + patch.shape[1]] = patch
    return image


def tracker():
    config = dict(profile("B")["tracker"])
    return feature_target()(config, scene([(300, 120, 1.0)]), [300, 120, 340, 220])


def feed(target, frames, start=10.0, step=0.15):
    results = []
    for i, image in enumerate(frames):
        stamp = start + i * step
        results.append(target.observe(image, stamp, stamp + 0.01)[0])
    return results


def test_tracker_reacquires_the_object_after_it_vanished_and_grew():
    target = tracker()
    frames = [scene([(302, 121, 1.0)])] + [background()] * 4 + [scene([(330, 110, 1.1)])]
    results = feed(target, frames)
    assert results[0]["status"] == "tracked" and results[0]["reacquisitions"] == 0
    assert all(r["status"] == "recovering" for r in results[1:5])
    final = results[-1]
    assert final["status"] == "tracked" and final["reacquired"] is True and final["reacquisitions"] == 1
    x0, y0, x1, y1 = final["bbox_xyxy_pixels"]
    assert abs(x0 - 330) <= 4 and abs(y0 - 110) <= 4 and abs((x1 - x0) - 44) <= 5
    # Normal tracking continues from the re-acquired box.
    assert target.observe(scene([(332, 111, 1.1)]), 11.0, 11.01)[0]["status"] == "tracked"


def test_tracker_refuses_two_equal_candidates_and_latches_after_the_budget():
    target = tracker()
    twins = scene([(240, 110, 1.0), (380, 110, 1.0)])
    results = feed(target, [scene([(302, 121, 1.0)])] + [background()] * 4 + [twins] * 20, step=0.2)
    assert not any(r.get("reacquired") for r in results)
    assert any(r["status"] == "lost" and r.get("reacquire_exhausted") for r in results)
    assert results[-1]["status"] == "lost_latched"


def test_reacquisition_is_off_by_default():
    config = dict(CONFIG["tracker"])
    assert config.get("reacquire_max_s", 0) == 0
    target = feature_target()(config, scene([(300, 120, 1.0)]), [300, 120, 340, 220])
    results = feed(target, [scene([(302, 121, 1.0)])] + [background()] * 6 + [scene([(330, 110, 1.1)])])
    assert not any(r.get("reacquired") for r in results) and results[-1]["status"] == "lost_latched"


# --- Layers 2 and 3: VisualSegments -------------------------------------------------------------------------------

def segments(name, **overrides):
    c = profile(name)
    return VisualSegments(dict(c["visual_segments"], **overrides), c["planner"]["controller"], c["gait_approach"])


def event(now, sequence, distance, bearing, status="tracked", generation=0, reacquisitions=0):
    point = [distance * math.cos(bearing), distance * math.sin(bearing), 0.0]
    return {"capture": {"ok": True}, "sequence": sequence, "local_requested_monotonic_s": now,
            "tracker": {"status": status, "target_id": "t", "seed_generation": generation,
                        "reacquisitions": reacquisitions},
            "temporal": {"status": "consistent_window"},
            "body_frame_proposal": {"status": "diagnostic_proposal", "frame": "pelvis_link",
                                    "estimated_point_body_m": point}}


LOST = {"tracker": {"status": "lost_latched", "target_id": "t", "seed_generation": 0}}


class Run:
    """Stand still, look at (3.0 m, 0.05 rad), walk one blind segment, stop in RECHECK."""
    def __init__(self, seg):
        self.seg, self.now, self.seq = seg, 100.0, 0
        for _ in range(3):
            self.tick(self.look(3.0, 0.05))
        assert seg.phase == "ADVANCE"
        for _ in range(400):
            if self.tick(None)["phase"] == "RECHECK":
                break
        assert seg.phase == "RECHECK"

    def look(self, distance, bearing, **kw):
        self.seq += 1
        return event(self.now, self.seq, distance, bearing, **kw)

    def tick(self, value):
        status = self.seg.update(value, self.now)
        self.now += 0.05
        return status


def test_loss_while_standing_regrounds_instead_of_walking_blind():
    run = Run(segments("B"))
    status = run.tick(LOST)
    assert status["phase"] == "REGROUND" and status["reground_request"] == 1
    assert status["proposal"] == {"vx_mps": 0.0, "wz_radps": 0.0} and status["state"] == "WAITING"
    run.seg.reground_result("reseeded", 1)
    run.tick(LOST)                       # stale event from the replaced tracker: ignored
    assert run.seg.phase == "RECHECK" and run.seg.vision_lost is None
    remaining = run.seg.remaining_m()
    for _ in range(3):                   # the new tracker sees the object where it should be
        status = run.tick(run.look(remaining + 0.2, 0.06, generation=1))
    assert status["phase"] == "ADVANCE" and run.seg.vision_lost is None and run.seg.pending_gate is None


def test_regrounded_object_elsewhere_is_never_adopted():
    run = Run(segments("B"))
    run.tick(LOST)
    run.seg.reground_result("reseeded", 1)
    run.tick(None)
    status = run.tick(run.look(run.seg.look_distance + 1.0, 0.05, generation=1))   # farther than the last look
    for _ in range(3):
        status = run.tick(None)
    assert status["state"] == "ABORTED" and status["reason"] == "reground_inconsistent"
    assert status["gate_rejections"] == 1


@pytest.mark.parametrize("outcome", ["not_found", "ambiguous", "failed"])
def test_reground_outcomes_stop_the_round(outcome):
    run = Run(segments("B"))
    run.tick(LOST)
    run.seg.reground_result(outcome)
    status = run.tick(None)
    assert status["state"] == "ABORTED" and status["reason"] == "reground_" + outcome


def test_reground_times_out():
    run = Run(segments("B"))
    run.tick(LOST)
    for _ in range(int(15 / 0.05) + 2):
        status = run.tick(None)
    assert status["reason"] == "reground_failed" and status["proposal"]["vx_mps"] == 0.0


def test_second_loss_after_the_reground_budget_stops():
    run = Run(segments("B"))
    run.tick(LOST)
    run.seg.reground_result("reseeded", 1)
    run.tick(None)
    status = run.tick({"tracker": {"status": "lost_latched", "target_id": "t", "seed_generation": 1}})
    status = run.tick(None)
    assert status["state"] == "ABORTED" and status["reason"] == "target_lost_stopped"


def test_reacquired_point_is_gated():
    ok = Run(segments("B"))
    remaining = ok.seg.remaining_m()
    for _ in range(3):
        status = ok.tick(ok.look(remaining + 0.2, 0.05, reacquisitions=1))
    assert status["phase"] == "ADVANCE"
    wrong = Run(segments("B"))
    status = wrong.tick(wrong.look(remaining + 0.2, 0.05 + 0.6, reacquisitions=1))   # another object to the side
    status = wrong.tick(None)
    assert status["phase"] == "REGROUND" and "reacquire target inconsistent" in wrong.seg.vision_lost


def test_without_reground_a_loss_stops_and_baseline_still_dead_reckons():
    run = Run(segments("B", reground=False))
    run.tick(LOST)
    status = run.tick(None)
    assert status["state"] == "ABORTED" and status["reason"] == "target_lost_stopped"
    base = Run(segments("baseline"))
    status = base.tick(LOST)
    assert status["phase"] == "ADVANCE" and status["blind_advance"] is True


def test_reground_requires_no_blind_walking():
    with pytest.raises(ValueError, match="reground requires"):
        segments("B", blind_after_loss=True)


# --- Runtime helpers ----------------------------------------------------------------------------------------------

def box(x0, y0, x1, y1):
    return {"x_min": x0, "y_min": y0, "x_max": x1, "y_max": y1}


def test_choose_reground_box():
    selected = {"decision": "selected", "bbox": box(500, 500, 520, 600), "candidates": []}
    chosen, why = runtime.choose_reground_box(selected, 1000, 1000, [0, 0, 10, 10])
    assert why == "selected" and chosen == [500.0, 500.0, 520.0, 600.0]
    two = {"decision": "ask", "clarification": "Cái nào?",
           "candidates": [{"label": "trái", "bbox": box(100, 500, 120, 600)},
                          {"label": "phải", "bbox": box(800, 500, 820, 600)}]}
    chosen, why = runtime.choose_reground_box(two, 1000, 1000, [770, 480, 830, 600])
    assert why == "nearest_of_two" and chosen[0] == 800.0
    assert runtime.choose_reground_box(two, 1000, 1000, [440, 480, 480, 600]) == (None, "ambiguous")
    assert runtime.choose_reground_box({"decision": "not_found"}, 1000, 1000, None) == (None, "not_found")


def test_reseed_without_texture_reports_a_latched_loss():
    tracker = runtime.reseeded_tracker(feature_target(), dict(profile("B")["tracker"]), background(), [300, 120, 340, 220], 2)
    result, mask = tracker.observe(background(), 1.0, 1.0)
    assert result["status"] == "lost_latched" and result["seed_generation"] == 2 and mask is None


def test_profiles_validate_reacquire_settings():
    config = profile("B")
    config["tracker"]["reacquire_min_score"] = 0.2
    with pytest.raises(ValueError, match="reacquire_min_score"):
        runtime.validate_config(config)


# --- Round orchestration ------------------------------------------------------------------------------------------

def orchestrator(tmp_path, rounds, standoff=None):
    config = json.loads(json.dumps(dict(CONFIG, approach_profile="B", execute=True)))
    if standoff is not None:
        config["planner"]["controller"]["standoff_m"] = standoff
    path = tmp_path / "approach.json"
    path.write_text(json.dumps(config))
    robot = object.__new__(backends.RobotBackends)
    robot.config = {"mode": "execute", "approach_config": str(path),
                    "search": {"approach_search": True, "relocate_rounds": 2, "relocate_time_s": 150}}
    scripted, faces = iter(rounds), []
    robot._face = lambda task, cancel, progress: faces.append(1) or {"status": "found"}
    robot._approach_round = lambda task, cancel, progress, config: next(scripted)
    result = robot._approach({"query": "bình cứu hỏa"}, SimpleNamespace(is_set=lambda: False), lambda _: None)
    return result, len(faces)


def test_a_stop_after_loss_regrounds_in_the_next_round_without_searching(tmp_path):
    result, faces = orchestrator(tmp_path, [({"state": "STOPPED", "reason": "target_lost_stopped", "remaining_m": 1.3}, 0.8),
                                            ({"state": "STOPPED", "reason": "estimated_visual_goal"}, 0.2)])
    assert result["status"] == "estimated_goal" and result["camera_confirmed"] is True
    assert faces == 1          # only the initial find + face


def test_a_stop_after_loss_never_takes_the_confirm_skip(tmp_path):
    standoff = CONFIG["planner"]["controller"]["standoff_m"]
    result, _ = orchestrator(tmp_path, [({"state": "STOPPED", "reason": "reground_failed", "remaining_m": standoff}, 0.8)] * 3)
    assert result.get("confirm_skipped") is None and result["status"] == "not_found"


def test_inconsistent_reground_refuses_to_switch_target(tmp_path):
    answer = runtime.REGROUND_ANSWERS["reground_inconsistent"]
    result, _ = orchestrator(tmp_path, [({"state": "STOPPED", "reason": "reground_inconsistent", "answer": answer}, 0.8)])
    assert result["status"] == "failed" and result["target_switch_refused"] and result["answer"] == answer


def test_reground_not_found_close_by_counts_as_below_view(tmp_path):
    result, _ = orchestrator(tmp_path, [({"state": "NOT_FOUND", "reason": "reground_not_found", "remaining_m": 0.7}, 0.6)],
                             standoff=0.55)
    assert result["status"] == "estimated_goal" and result["target_below_view_assumed"]


def test_reground_ambiguity_is_asked(tmp_path):
    result, _ = orchestrator(tmp_path, [({"state": "NEEDS_CLARIFICATION", "reason": "reground_ambiguous",
                                          "answer": "Cái bên trái hay bên phải?"}, 0.4)])
    assert result["status"] == "needs_clarification" and result["answer"] == "Cái bên trái hay bên phải?"
