"""W2b tracker: the evidence the rolling planner relies on. Five groups: reason mapping, evidence thresholds, ambiguity,
reseed identity, and the capture-based limits through the planner.

RollingTracker is driven here around a scripted FeatureTarget, so the groups run without OpenCV. The matcher itself
(match_template) needs cv2: those tests are skipped in the lab environment and run with the system python3.
"""
from pathlib import Path
import re
import sys

import numpy as np
import pytest

LAB = Path(__file__).resolve().parents[1]
ROOT = LAB.parents[1]
sys.path[:0] = [str(ROOT / "assistant/app"), str(Path(__file__).resolve().parent)]
from ai_modules.navigation import rolling_approach as ra  # noqa: E402
from ai_modules.navigation.rolling_approach import GONE_REASONS, WEAK_REASONS, classify_track  # noqa: E402
from ai_modules.vision import rolling_tracker as rt  # noqa: E402
from ai_modules.vision.rolling_tracker import RollingTracker, judge, iou  # noqa: E402
from test_w2_planner import Rig, start  # noqa: E402,F401

CONFIG = {"target_id": "t"}
BOX = (20, 20, 40, 40)


def tracked(box=BOX):
    return {"status": "tracked", "target_id": "t", "bbox_xyxy_pixels": list(box), "navigation_ready": False}


def lost(reason):
    return {"status": "lost", "reason": reason, "target_id": "t", "navigation_ready": False}


def recovering(reason):
    return dict(lost(reason), status="recovering")


LATCHED = {"status": "lost_latched", "target_id": "t", "navigation_ready": False}


class Scripted:
    """FeatureTarget's observe(), with the results a test wants; a latch once they run out."""

    def __init__(self, config, reference, box, results=()):
        self.config, self.box, self.results, self.seen = config, box, list(results), []

    def observe(self, image, stamp, now, quality_ok=True):
        self.seen.append(stamp)
        track = self.results.pop(0) if self.results else LATCHED
        return dict(track), (np.ones((4, 4), bool) if track["status"] == "tracked" else None)


class Factory:
    """make(): the first tracker plays `first`, each later one (a reseed) the next script; ValueError where told."""

    def __init__(self, *scripts, fail_at=()):
        self.scripts, self.made, self.fail_at = list(scripts), [], fail_at

    def __call__(self, config, reference, box):
        if len(self.made) in self.fail_at:
            self.made.append(None)
            raise ValueError("reference object lacks texture")
        made = Scripted(config, reference, box, self.scripts[len(self.made)] if len(self.made) < len(self.scripts) else ())
        self.made.append(made)
        return made


IMAGE = (np.arange(60 * 80).reshape(60, 80) % 251).astype(np.uint8)


def wrapper(monkeypatch, factory, allow=None, found=None):
    monkeypatch.setattr(RollingTracker, "gray", staticmethod(lambda image: image))
    monkeypatch.setattr(rt, "match_template", lambda gray, template, box, seed: found)
    return RollingTracker(CONFIG, IMAGE, BOX, allow, factory)


def good(score=.9, **kw):
    return dict({"score": score, "box": (22, 22, 42, 42), "second": .2, "seed_score": .6, "std": 30.}, **kw)


# ---------------------------------------------------------------- 1. reason mapping
def feature_target_reasons():
    source = (ROOT / "assistant/app/ai_modules/vision/feature_target.py").read_text()
    return set(re.findall(r"fail\('([a-z_]+)'", source))


def test_every_reason_feature_target_can_give_has_a_mapping_and_unknown_ones_fail_closed():
    reasons = feature_target_reasons()
    assert {"forward_flow_failed", "geometry_gate", "appearance_mismatch", "out_of_order_or_gap", "input_quality"} <= reasons
    mapped = {r: classify_track({"status": "lost", "reason": r, "order_valid": True})[0] for r in reasons}
    assert {r for r, v in mapped.items() if v == "weak"} == (WEAK_REASONS | {"out_of_order_or_gap"}) & reasons
    assert {r for r, v in mapped.items() if v == "gone"} == GONE_REASONS & reasons
    assert {r for r, v in mapped.items() if v == "fault"} == {"input_quality", "stale_or_future", "out_of_order_input", "image_size_changed"}
    assert classify_track({"status": "lost", "reason": "a_reason_nobody_wrote"})[0] == "fault"


def test_first_loss_reason_survives_recovery_and_the_latch_and_clears_on_tracking(monkeypatch):
    script = [tracked(), recovering("forward_flow_failed"), recovering("geometry_gate"), lost("backward_flow_failed"), LATCHED, LATCHED]
    tracker = wrapper(monkeypatch, Factory(script), found=good())
    results = [tracker.observe(IMAGE, 1. + i * .2, 1.1 + i * .2)[0] for i in range(6)]
    assert [r["status"] for r in results] == ["tracked", "recovering", "recovering", "lost", "lost_latched", "lost_latched"]
    assert [r.get("first_loss_reason") for r in results[1:]] == ["forward_flow_failed"] * 5
    assert classify_track(results[4], results[4]["first_loss_reason"]) == ("weak", "forward_flow_failed")
    tracker.tracker.results = [tracked()]
    assert "first_loss_reason" not in tracker.observe(IMAGE, 3., 3.1)[0] and tracker.first_loss is None


def test_gap_and_order_are_reported_so_that_a_gap_is_not_a_reversal(monkeypatch):
    script = [tracked(), lost("out_of_order_or_gap"), lost("out_of_order_or_gap"), lost("out_of_order_or_gap")]
    tracker = wrapper(monkeypatch, Factory(script), found=good())
    first = tracker.observe(IMAGE, 1., 1.1)[0]
    gap, repeat, back = (tracker.observe(IMAGE, stamp, 2.)[0] for stamp in (2.05, 2.05, 2.))
    assert first["status"] == "tracked"
    assert (gap["order_valid"], round(gap["gap_s"], 2)) == (True, 1.05) and classify_track(gap)[0] == "weak"
    assert (repeat["order_valid"], repeat["gap_s"]) == (False, 0.) and classify_track(repeat)[0] == "fault"
    assert back["order_valid"] is False and classify_track(back)[0] == "fault"


def test_a_latch_without_any_first_reason_is_a_fault():
    assert classify_track(LATCHED)[0] == "fault"
    assert classify_track(LATCHED, "object_outside_image")[0] == "gone"


# ---------------------------------------------------------------- 2. evidence thresholds
@pytest.mark.parametrize("field,value,ok", [
    ("score", .65, True), ("score", .6499, False), ("seed_score", .30, True), ("seed_score", .2999, False),
    ("seed_score", None, False), ("std", 2., True), ("std", 1.99, False), ("second", .80, True), ("second", .8001, False),
    ("second", None, True)])
def test_evidence_needs_all_four_thresholds(field, value, ok):
    match = dict(good(.90), **{field: value})
    assert judge(match)[0] is ok


@pytest.mark.parametrize("score,ok", [(.75, True), (.7499, False), (.9, True)])
def test_reseed_needs_075(score, ok):
    match = good(score, second=.1)
    assert judge(match, reseed=True)[0] is ok
    assert judge(match)[0] is True


def test_no_match_is_no_evidence():
    assert judge(None) == (False, False)


def test_margin_is_exactly_one_tenth():
    assert judge(good(.80, second=.70))[0] is True
    assert judge(good(.80, second=.7001))[0] is False


def test_probe_evidence_is_attached_to_a_loss_and_is_never_tracking(monkeypatch):
    tracker = wrapper(monkeypatch, Factory([tracked(), lost("forward_flow_failed")]), found=good(.8))
    tracker.observe(IMAGE, 1., 1.1)
    track, mask = tracker.observe(IMAGE, 1.2, 1.3)
    assert track["status"] == "lost" and mask is None
    assert track["evidence"] == {"ok": True, "capture_s": 1.2, "target_id": "t", "ambiguous": False, "score": .8, "seed_score": .6, "second": .2}
    track, _ = tracker.observe(IMAGE, 1.4, 1.5)
    assert track["status"] == "lost_latched" and track["evidence"]["ok"] is True  # still no tracking from a probe


def test_no_evidence_before_anything_was_verified(monkeypatch):
    tracker = wrapper(monkeypatch, Factory([lost("forward_flow_failed")]), found=good(.9))
    track, _ = tracker.observe(IMAGE, 1., 1.1)
    assert "evidence" not in track and track["first_loss_reason"] == "forward_flow_failed"


# ---------------------------------------------------------------- 3. ambiguity
def test_a_close_runner_up_is_ambiguous_and_not_evidence():
    ok, ambiguous = judge(good(.9, second=.85))
    assert (ok, ambiguous) == (False, True)
    assert judge(good(.9, second=.5)) == (True, False)


def test_ambiguous_evidence_blocks_continuation_and_reseed(monkeypatch):
    tracker = wrapper(monkeypatch, Factory([tracked(), lost("forward_flow_failed")]), allow=lambda: True, found=good(.9, second=.88))
    tracker.observe(IMAGE, 1., 1.1)
    track, _ = tracker.observe(IMAGE, 1.2, 1.3)
    assert track["evidence"]["ok"] is False and track["evidence"]["ambiguous"] is True
    assert tracker.candidate is None and len(tracker.make.made) == 1
    rig = start(3., strict=False)
    rig.idle(.5)
    status = rig.step(rig.frame(2.5, status="recovering", reason="forward_flow_failed"), evidence=track["evidence"])
    assert status["phase"] == "SETTLE" and status["proposal"]["vx_mps"] == 0.


def test_iou_of_the_distinct_peak_rule():
    assert iou((0, 0, 10, 10), (0, 0, 10, 10)) == 1.
    assert iou((0, 0, 10, 10), (5, 0, 15, 10)) == pytest.approx(1 / 3)
    assert iou((0, 0, 10, 10), (20, 0, 30, 10)) == 0.


# ---------------------------------------------------------------- 4. reseed identity
def latched_wrapper(monkeypatch, scripts, allow, found, fail_at=()):
    """A tracker that tracked once and then lost the object (a reseed is not allowed until `allow` says so)."""
    factory = Factory([tracked(), lost("forward_flow_failed")], *scripts, fail_at=fail_at)
    switch = {"on": False}
    tracker = wrapper(monkeypatch, factory, lambda: switch["on"] and allow(), found)
    tracker.observe(IMAGE, 1., 1.1)
    tracker.observe(IMAGE, 1.2, 1.3)
    switch["on"] = True
    return tracker, factory


def test_reseed_only_while_stationary_and_only_on_075(monkeypatch):
    for allowed, found in ((False, good(.9)), (True, good(.74)), (True, good(.9, seed_score=.2)), (True, None), (True, good(.9, std=1.))):
        tracker, factory = latched_wrapper(monkeypatch, [], lambda allowed=allowed: allowed, found)
        tracker.observe(IMAGE, 1.4, 1.5)
        assert tracker.candidate is None and len(factory.made) == 1


def test_a_reseeded_tracker_replaces_the_latched_one_only_after_two_tracked_frames(monkeypatch):
    tracker, factory = latched_wrapper(monkeypatch, [[tracked((22, 22, 42, 42)), tracked((23, 22, 43, 42))]], lambda: True, good(.9))
    probe, _ = tracker.observe(IMAGE, 1.4, 1.5)  # the match: a candidate is made from it, but nothing is tracked yet
    assert probe["status"] == "lost_latched" and len(factory.made) == 2 and factory.made[1].box == (22, 22, 42, 42)
    first, _ = tracker.observe(IMAGE, 1.6, 1.7)
    assert first["status"] == "lost_latched" and tracker.tracker is factory.made[0]
    second, mask = tracker.observe(IMAGE, 1.8, 1.9)
    assert second["status"] == "tracked" and second["reseeded"] is True and mask is not None
    assert tracker.tracker is factory.made[1] and tracker.first_loss is None and tracker.verified[1] == (23, 22, 43, 42)
    assert second["target_id"] == "t" and factory.made[1].config["target_id"] == "t"   # the same identity, no new grounding
    assert tracker.observe(IMAGE, 2., 2.1)[0]["status"] == "lost_latched"   # the new tracker's script ran out


def test_a_candidate_that_loses_the_object_is_dropped_and_a_probe_alone_never_tracks(monkeypatch):
    tracker, factory = latched_wrapper(monkeypatch, [[lost("forward_flow_failed")]], lambda: True, good(.9))
    statuses = [tracker.observe(IMAGE, 1.4 + .2 * i, 1.5 + .2 * i)[0]["status"] for i in range(6)]
    assert "tracked" not in statuses and tracker.tracker is factory.made[0]
    assert len(factory.made) >= 3  # a new candidate was tried after the first one failed


def test_a_seed_that_cannot_be_built_is_no_reseed(monkeypatch):
    tracker, factory = latched_wrapper(monkeypatch, [], lambda: True, good(.9), fail_at=(1,))
    track, _ = tracker.observe(IMAGE, 1.4, 1.5)
    assert track["status"] == "lost_latched" and tracker.candidate is None and factory.made[1] is None


def test_reseed_waits_for_the_robot_to_stand_still(monkeypatch):
    allowed = {"still": False}
    tracker, factory = latched_wrapper(monkeypatch, [[tracked(), tracked()]], lambda: allowed["still"], good(.9))
    for i in range(3):
        tracker.observe(IMAGE, 1.4 + .2 * i, 1.5)
    assert len(factory.made) == 1
    allowed["still"] = True
    tracker.observe(IMAGE, 2.2, 2.3)
    assert len(factory.made) == 2


# ---------------------------------------------------------------- 5. limits counted from the capture, through the planner
def test_a_late_loss_verdict_does_not_extend_the_weak_budget(monkeypatch):
    """The loss is in a frame captured 0.17 s after the last tracked one but is delivered 0.5 s later; the 1.00 s limit
    still counts from the tracked capture."""
    rig = start(3., strict=False)
    rig.idle(.3)
    tracked_at = rig.t - .05
    rig.step(rig.frame(2.9))
    tracker = wrapper(monkeypatch, Factory([tracked(), recovering("geometry_gate")]), found=good(.8))
    tracker.observe(IMAGE, tracked_at, tracked_at + .1)
    loss = tracker.observe(IMAGE, tracked_at + .17, tracked_at + .27)[0]
    rig.idle(.5, track=False, evidence=None)   # the verdict is on its way
    status = rig.step(dict(rig.frame(2.8, status="recovering", reason="geometry_gate"), tracker=loss), evidence=loss["evidence"])
    assert status["weak"] and status["first_loss_reason"] == "geometry_gate"
    while rig.status["phase"] == "ADVANCE":
        rig.step(evidence=dict(loss["evidence"], capture_s=rig.t - .1))
    assert rig.status["stop_reason"] == "weak_budget" and rig.t - tracked_at <= .9 + .06


def test_evidence_without_a_fresh_capture_does_not_continue_the_leg(monkeypatch):
    rig = start(3., strict=False)
    rig.idle(.6)
    tracker = wrapper(monkeypatch, Factory([tracked(), recovering("geometry_gate")]), found=good(.8))
    tracker.observe(IMAGE, rig.t, rig.t + .1)
    loss = tracker.observe(IMAGE, rig.t + .05, rig.t + .15)[0]
    status = rig.step(dict(rig.frame(2.8, status="recovering", reason="geometry_gate"), tracker=loss),
                      evidence=dict(loss["evidence"], capture_s=rig.t - 1.))
    assert status["phase"] == "SETTLE" and status["stop_reason"] == "weak_budget"


# ---------------------------------------------------------------- the matcher itself (OpenCV)
@pytest.fixture
def cv():
    cv2 = pytest.importorskip("cv2")
    rng = np.random.RandomState(7)
    scene = cv2.GaussianBlur(rng.randint(0, 255, (240, 320), np.uint8), (3, 3), 0)
    return cv2, scene, rng


def paste(cv2, scene, patch, x, y, scale=1.):
    out = scene.copy()
    patch = cv2.resize(patch, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)
    out[y:y + patch.shape[0], x:x + patch.shape[1]] = patch
    return out, (x, y, x + patch.shape[1], y + patch.shape[0])


def test_matcher_finds_a_shifted_and_grown_object_and_agrees_with_the_seed(cv):
    cv2, scene, rng = cv
    patch = cv2.GaussianBlur(rng.randint(0, 255, (50, 60), np.uint8), (3, 3), 0)
    first, box = paste(cv2, scene, patch, 100, 90)
    for scale, dx, dy in ((1., 12, -9), (1.2, 8, 4), (.9, -10, 6), (1.3, 0, 0)):
        moved, truth = paste(cv2, scene, patch, 100 + dx, 90 + dy, scale)
        found = rt.match_template(moved, first[box[1]:box[3], box[0]:box[2]], box, first[box[1]:box[3], box[0]:box[2]])
        assert found["score"] > .9 and found["seed_score"] > .9 and found["std"] > 20
        assert iou(found["box"], truth) > .8
        assert judge(found, reseed=True)[0]


def test_matcher_rejects_another_object_and_an_empty_place(cv):
    cv2, scene, rng = cv
    patch = cv2.GaussianBlur(rng.randint(0, 255, (50, 60), np.uint8), (3, 3), 0)
    other = cv2.GaussianBlur(rng.randint(0, 255, (50, 60), np.uint8), (3, 3), 0)
    first, box = paste(cv2, scene, patch, 100, 90)
    template = first[box[1]:box[3], box[0]:box[2]]
    swapped, _ = paste(cv2, scene, other, 100, 90)
    found = rt.match_template(swapped, template, box, template)
    assert not judge(found)[0] and found["score"] < .65
    gone = rt.match_template(scene, template, box, template)
    assert not judge(gone)[0]
    far, _ = paste(cv2, scene, patch, 250, 20)   # the object moved out of the search region
    assert not judge(rt.match_template(far, template, box, template))[0]


def test_matcher_sees_two_equal_objects_as_ambiguous(cv):
    cv2, scene, rng = cv
    # a 60 px wide object made of two identical 30 px halves: the template also fits one half-width away on both sides,
    # all of it inside the 50 % search region and below the 0.5 overlap that would make it the same object
    tile = cv2.GaussianBlur(rng.randint(0, 255, (50, 30), np.uint8), (3, 3), 0)
    twin = scene.copy()
    twin[90:140, 70:190] = np.tile(tile, (1, 4))
    box = (100, 90, 160, 140)
    template = twin[90:140, 100:160].copy()
    found = rt.match_template(twin, template, box, template)
    assert found["score"] > .99 and found["second"] > .95
    assert judge(found) == (False, True)


def test_matcher_ignores_a_flat_template(cv):
    cv2, scene, _ = cv
    flat = np.full((40, 40), 90, np.uint8)
    assert rt.match_template(scene, flat, (100, 90, 140, 130), flat) is None


def test_the_real_wrapper_runs_around_feature_target(cv):
    cv2, scene, rng = cv
    from ai_modules.vision.feature_target import FeatureTarget
    config = json_tracker()
    patch = cv2.GaussianBlur(rng.randint(0, 255, (60, 70), np.uint8), (3, 3), 0)
    image, box = paste(cv2, scene, patch, 120, 90)
    color = lambda gray: cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)  # noqa: E731
    tracker = RollingTracker(config, color(image), box, lambda: True)
    track, mask = tracker.observe(color(paste(cv2, scene, patch, 124, 92)[0]), 1., 1.05)
    assert track["status"] == "tracked" and mask is not None and tracker.verified is not None
    blank = color(scene)
    lost_track, _ = tracker.observe(blank, 1.2, 1.25)
    assert lost_track["status"] != "tracked" and lost_track["first_loss_reason"] and lost_track["order_valid"] is True
    assert lost_track["evidence"]["ok"] is False
    assert isinstance(tracker.tracker, FeatureTarget)


def json_tracker():
    import json
    return json.loads((ROOT / "assistant/config/approach.json").read_text())["tracker"]
