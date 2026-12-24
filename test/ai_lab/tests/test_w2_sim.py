"""W2c: the MuJoCo loop's rolling-approach features, tested on their own parts without MuJoCo, cv2 or the controller.

Covered: capture-stamped frames, tracker loss after a true progress, verdict and camera gaps, worker death and hang, the compressed
depth map and range bias, dropped frames, host jitter, ground-truth arrival, the two yaw-reversal metrics, command and fault metrics,
the 115-trial matrix and its verdicts.
"""
import importlib
import json
import math
from pathlib import Path
import random
import sys
import threading
import time
import types

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[3]
LOOP = ROOT / "test/ai_lab/mujoco_loop"
sys.path.insert(0, str(ROOT / "assistant/app"))
from ai_modules.navigation.latest_slot import LatestSlot  # noqa: E402


@pytest.fixture
def w2(monkeypatch):
    names = ("sim_sensor", "trial", "run_w2_matrix")
    for name in names:
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.syspath_prepend(str(LOOP))
    loaded = types.SimpleNamespace(**{name: importlib.import_module(name) for name in names})
    yield loaded
    for name in names:
        sys.modules.pop(name, None)


W2 = dict(loss_mode="none", loss_after_m=.2, verdict_gap_s=0., verdict_gap_after_m=.3, camera_gap_s=0., camera_gap_after_m=.3, depth_map="linear",
          worker_fault="none", worker_fault_after_m=.3, worker_hang_s=30., drop_frames=0)


def scenario(tmp_path, **w2_changes):
    return {"object": [5., 0., .5], "radius": .06, "range_noise": 0., "range_bias": 1., "delay_s": .01, "seed": 3,
            "marks": str(tmp_path / "marks.jsonl"), "start": [0., 0.], "w2": {**W2, **w2_changes}}


def pose(x, y=0., yaw=0.):
    return [x, y, .73, math.cos(yaw / 2), 0., 0., math.sin(yaw / 2)] + [0.] * 24


class Recorder:
    def __init__(self, decode=None):
        self.items, self.decode = [], decode

    def publish(self, payload):
        self.items.append(self.decode(payload) if self.decode else json.loads(payload))


class Truth:
    """Robot walking straight at 1 m/s from the moment of creation."""

    def __init__(self):
        self.t0 = time.monotonic()

    def read(self):
        now = time.monotonic()
        return {"time": now, "qpos": pose(now - self.t0), "qvel": [0.] * 30}


def run_sensor(w2, monkeypatch, tmp_path, seconds, **changes):
    sc = scenario(tmp_path, **changes)
    monkeypatch.setenv("HB_SIM_SCENARIO", json.dumps(sc))
    monkeypatch.setattr(w2.sim_sensor, "Truth", Truth)
    monkeypatch.setattr(w2.sim_sensor, "black_jpeg", lambda: b"jpg")
    slot, cancel = Recorder(lambda payload: w2.sim_sensor.unpack(payload)[0]), threading.Event()
    sensor = w2.sim_sensor.StampedSensor({"camera_hz": 100.}, slot, None, cancel, None)
    time.sleep(seconds)
    sensor.close()
    return sensor, slot.items


def run_worker(w2, monkeypatch, tmp_path, seconds, fps=50., stop_x=None, heartbeat=None, reseed=None, watch=None, **changes):
    """Feed frames from a walking robot (1 m/s, 20 mm per frame, standing from `stop_x` on) to the stamped perception and collect what it publishes."""
    sc = scenario(tmp_path, **changes)
    monkeypatch.setenv("HB_SIM_SCENARIO", json.dumps(sc))
    monkeypatch.setattr(w2.sim_sensor, "Truth", lambda: pytest.fail("perception must read the frame's own snapshot, not the simulator"))
    frames, observations, cancel, ready = LatestSlot(1 << 16), Recorder(), threading.Event(), threading.Event()
    seeds = types.SimpleNamespace(read=lambda timeout=0.: b"seed")
    sent = {}

    def feed():
        t0, k = time.monotonic(), 0
        while time.monotonic() - t0 < seconds and not cancel.is_set():
            k += 1
            stamp, x = time.monotonic(), min(.02 * k, stop_x if stop_x is not None else math.inf)
            state = {"time": stamp, "qpos": pose(x)}
            header = w2.sim_sensor.frame_header(k, stamp, state)
            sent[k] = (stamp, x)
            frames.publish(w2.sim_sensor.pack(header, b"jpg"))
            time.sleep(1 / fps)
        time.sleep(.15)
        cancel.set()
    outcome = {}

    def work():
        try:
            w2.sim_sensor.perception_stamped({}, frames, None, observations, cancel, "seed.jpg", seeds, ready, "task", None, heartbeat, reseed)
        except BaseException as exc:
            outcome["raised"] = exc
    threads = [threading.Thread(target=feed), threading.Thread(target=work)] + ([threading.Thread(target=watch, args=(cancel,))] if watch else [])
    [t.start() for t in threads]
    [t.join(10) for t in threads]
    return observations.items, sent, outcome


# --- depth map and bias ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("true,reported", [(.8, .8), (1., 1.), (1.2, 1.2), (1.35, 1.25), (1.5, 1.3), (1.75, 1.35), (2., 1.4), (2.5, 1.5), (3., 1.6)])
def test_compressed_depth_map(w2, true, reported):
    assert w2.sim_sensor.mapped_range(true, "compressed") == pytest.approx(reported)
    assert w2.sim_sensor.mapped_range(true, "linear") == true


@pytest.mark.parametrize("bias", [.9, 1., 1.1])
@pytest.mark.parametrize("depth_map", ["linear", "compressed"])
def test_reported_range_is_map_then_bias(w2, bias, depth_map, tmp_path):
    sc = scenario(tmp_path)
    sc["range_bias"] = bias
    for true in (1., 1.5, 2., 3.):
        point = w2.sim_sensor.measurement(sc, pose(5. - true - .06), random.Random(1), depth_map)
        assert math.hypot(point[0], point[1]) == pytest.approx(bias * w2.sim_sensor.mapped_range(true, depth_map))


def test_noise_and_turn_draw_order_is_the_legacy_one(w2, tmp_path):
    sc = scenario(tmp_path)
    sc["range_noise"] = .03
    rng = random.Random(7)
    gain, turn = 1 + rng.gauss(0, .03), rng.gauss(0, math.radians(1))
    point = w2.sim_sensor.measurement(sc, pose(2.), random.Random(7))
    planar = 5. - 2. - .06
    assert point[:2] == pytest.approx([planar * gain * math.cos(turn), planar * gain * math.sin(turn)])


# --- capture-time stamps -----------------------------------------------------------------------------------------------------

def test_every_frame_carries_its_capture_time_and_pose(w2, monkeypatch, tmp_path):
    sensor, frames = run_sensor(w2, monkeypatch, tmp_path, .5)
    assert len(frames) > 20 and sensor.error is None
    stamps = [f["local_requested_monotonic_s"] for f in frames]
    assert stamps == sorted(stamps) and len(set(stamps)) == len(stamps)
    for frame in frames:
        snapshot = frame["sim_snapshot"]
        assert 0 <= snapshot["time"] - frame["local_requested_monotonic_s"] < .05       # read right after the request time was taken
        assert frame["event"] == "image" and frame["ok"] is True and frame["sensor_ok"] and frame["camera_epoch"] == 0
    assert sensor.camera_capture_s == stamps[-1] and sensor.last_camera_sequence == frames[-1]["sequence"] and sensor.camera_timeouts == 0


def test_events_use_the_frames_own_stamp_and_pose(w2, monkeypatch, tmp_path):
    events, sent, outcome = run_worker(w2, monkeypatch, tmp_path, .6)
    assert not outcome and len(events) > 15
    for event in events:
        stamp, x = sent[event["capture"]["sequence"]]
        assert event["local_requested_monotonic_s"] == stamp
        assert event["temporal"]["range_m"] == pytest.approx(5. - .06 - x)
        assert event["local_finished_monotonic_s"] - stamp >= .01                      # the processing delay comes after the capture time
        assert event["tracker"] == {"status": "tracked", "target_id": "sim_object"}
        point = event["body_frame_proposal"]["estimated_point_body_m"]
        assert math.hypot(point[0], point[1]) == pytest.approx(5. - .06 - x)


# --- tracker loss -------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("mode,expected", [
    ("weak_recover", ["recovering", "recovering", "tracked"]),
    ("weak_latched", ["recovering", "recovering", "lost", "lost_latched", "lost_latched"]),
    ("appearance_mismatch", ["lost", "lost_latched", "lost_latched"]),
    ("gone", ["lost", "lost_latched", "lost_latched"]),
    ("identity_change", ["tracked", "tracked"])])
def test_loss_script_follows_the_real_tracker(w2, mode, expected):
    script = w2.sim_sensor.TrackerScript(mode, .2)
    before = [script.update(.19)[0]["status"] for _ in range(3)]
    assert before == ["tracked"] * 3 and script.frames is None
    first, began = script.update(.2)
    assert began and first["status"] == expected[0]
    later = [script.update(.25 + .01 * i)[0] for i in range(len(expected) - 1)]
    assert [first["status"]] + [t["status"] for t in later] == expected
    assert not script.update(.5)[1]
    if mode == "identity_change":
        assert first["target_id"] != "sim_object"
    if mode == "weak_latched":
        assert later[0]["recovery_attempt"] == 2 and later[1]["recovery_exhausted"] and later[1]["reason"] == "geometry_gate"
    if mode == "appearance_mismatch":
        assert first["reason"] == "appearance_mismatch"


def test_still_time_is_measured_from_the_last_move_of_more_than_two_centimetres(w2):
    still = w2.sim_sensor.Stillness()
    assert [still.update(t, x, 0.) for t, x in ((0., 0.), (1., .03), (2., .04), (3., .045), (4., .08))] == [0., 0., 1., 2., 0.]


def test_soft_loss_is_reseeded_once_the_robot_has_stood_still_and_hard_losses_never(w2):
    soft = w2.sim_sensor.TrackerScript("weak_latched", .2)
    steps = [soft.update(.2, True, False)[0]["status"] for _ in range(5)]
    assert steps == ["recovering", "recovering", "lost", "lost_latched", "lost_latched"]
    assert soft.update(.3, True, False)[0]["status"] == "lost_latched"                    # reseeding not allowed yet
    assert soft.update(.3, False, True)[0]["status"] != "tracked"                         # not in view
    assert [soft.update(.3, True, True)[0]["status"] for i in range(4)] == ["lost_latched", "lost_latched", "tracked", "tracked"]
    assert soft.frames is None and soft.update(5., True, False)[1] is False               # one loss per trial
    hard = w2.sim_sensor.TrackerScript("appearance_mismatch", .2)
    assert {hard.update(.3, True, True)[0]["status"] for _ in range(6)} == {"lost", "lost_latched"}


def test_leaving_the_image_is_a_hard_loss_even_without_a_loss_mode(w2):
    script = w2.sim_sensor.TrackerScript("none", .2)
    assert script.update(.0, seen=False)[0]["reason"] == "object_outside_image"
    assert script.update(.0, seen=False)[0]["status"] == "lost_latched"


def test_loss_starts_at_true_progress_and_is_marked_at_publication(w2, monkeypatch, tmp_path):
    events, sent, _ = run_worker(w2, monkeypatch, tmp_path, .8, loss_mode="weak_latched", loss_after_m=.2)
    statuses = [e["tracker"]["status"] for e in events]
    first_loss = next(i for i, s in enumerate(statuses) if s != "tracked")
    assert statuses[first_loss:first_loss + 4] == ["recovering", "recovering", "lost", "lost_latched"]
    assert sent[events[first_loss]["capture"]["sequence"]][1] >= .2 - 1e-9 > sent[events[first_loss - 1]["capture"]["sequence"]][1]
    latched = [e for e in events if e["tracker"]["status"] == "lost_latched"]
    assert all(e["body_frame_proposal"] is None for e in latched)
    assert all(e["temporal"]["navigation_ready"] is False for e in latched)
    marks = [json.loads(line) for line in (tmp_path / "marks.jsonl").read_text().splitlines()]
    assert [m["kind"] for m in marks] == ["loss:weak_latched"]
    loss, good = marks[0], events[first_loss - 1]
    assert loss["capture_monotonic_s"] == events[first_loss]["local_requested_monotonic_s"]
    assert loss["last_good_capture_s"] == good["local_requested_monotonic_s"] and loss["last_good_pelvis"][0] == pytest.approx(sent[good["capture"]["sequence"]][1])
    assert loss["monotonic_s"] >= events[first_loss]["local_finished_monotonic_s"] - 1e-3 and loss["progress_m"] >= .2 - 1e-9


def test_worker_reseeds_a_soft_loss_after_the_robot_stopped(w2, monkeypatch, tmp_path):
    events, sent, outcome = run_worker(w2, monkeypatch, tmp_path, 3.4, stop_x=.3, loss_mode="weak_latched", loss_after_m=.2)
    statuses = [e["tracker"]["status"] for e in events]
    assert not outcome and "lost_latched" in statuses and statuses[-1] == "tracked" and statuses.count("lost") == 1
    back = len(statuses) - 1 - statuses[::-1].index("lost_latched") + 1
    stamps = [e["local_requested_monotonic_s"] for e in events]
    still_from = next(e["local_requested_monotonic_s"] for e in events if sent[e["capture"]["sequence"]][1] >= .3 - 1e-9)
    assert stamps[back] - still_from >= 1.5 and events[back]["body_frame_proposal"] is not None


def test_worker_reseeds_only_while_the_planner_allows_it(w2, monkeypatch, tmp_path):
    reseed = threading.Event()
    opened = []

    def open_later(cancel):
        cancel.wait(1.2)
        opened.append(time.monotonic())
        reseed.set()
    events, sent, outcome = run_worker(w2, monkeypatch, tmp_path, 2.2, stop_x=.3, loss_mode="weak_latched", loss_after_m=.2, reseed=reseed, watch=open_later)
    tracked_again = [e for e in events if e["tracker"]["status"] == "tracked" and e["local_finished_monotonic_s"] > opened[0]]
    latched_before = [e for e in events if e["tracker"]["status"] == "lost_latched" and e["local_finished_monotonic_s"] < opened[0]]
    assert not outcome and len(latched_before) > 10 and len(tracked_again) > 3
    assert not [e for e in events if e["tracker"]["status"] == "tracked" and e["local_requested_monotonic_s"] > sent[min(sent)][0] + .5 and e["local_finished_monotonic_s"] < opened[0]]


def test_heartbeat_follows_the_loop_and_a_hang_stops_it(w2, monkeypatch, tmp_path):
    beat = types.SimpleNamespace(value=0.)
    ages = []

    def sample(cancel):
        while not cancel.is_set():
            ages.append((time.monotonic(), time.monotonic() - beat.value if beat.value else None))
            time.sleep(.02)
    run_worker(w2, monkeypatch, tmp_path, 1.6, heartbeat=beat, watch=sample)
    assert max(a for _, a in ages if a is not None) < .15
    beat.value, ages[:] = 0., []
    events, _, _ = run_worker(w2, monkeypatch, tmp_path, 1.6, heartbeat=beat, watch=sample, worker_fault="hang", worker_fault_after_m=.3, worker_hang_s=.8)
    assert max(a for _, a in ages if a is not None) > .6 and events


# --- gaps, worker faults -----------------------------------------------------------------------------------------------------

def test_silence_ends_when_the_last_publication_is_old_enough(w2):
    silence = w2.sim_sensor.Silence(.5, .3)
    assert not silence.blocks(.1, 10., 9.9) and not silence.blocks(.4, 10., None)       # not yet, and nothing was ever published
    assert silence.blocks(.4, 10.1, 10.) and silence.blocks(.4, 10.4, 10.) and silence.blocks(.0, 10.49, 10.)
    assert not silence.blocks(.4, 10.5, 10.) and not silence.blocks(.4, 10.6, 10.55)    # over for good
    assert not w2.sim_sensor.Silence(0., .0).blocks(1., 10., 9.)


def test_verdict_gap_keeps_frames_flowing_and_publishes_nothing(w2, monkeypatch, tmp_path):
    events, sent, outcome = run_worker(w2, monkeypatch, tmp_path, 1.2, verdict_gap_s=.4, verdict_gap_after_m=.3)
    published = [e["local_finished_monotonic_s"] for e in events]
    gaps = [b - a for a, b in zip(published, published[1:])]
    assert not outcome and max(gaps) >= .4 and sum(g > .1 for g in gaps) == 1
    resumed = max(range(len(gaps)), key=gaps.__getitem__) + 1
    assert events[resumed]["local_requested_monotonic_s"] - events[resumed - 1]["local_requested_monotonic_s"] >= .35       # frames in the gap were dropped, not queued
    assert all(e["tracker"]["status"] == "tracked" for e in events)                                                           # no replayed or invented verdicts
    assert len(events) > 10
    marks = [json.loads(line) for line in (tmp_path / "marks.jsonl").read_text().splitlines()]
    assert [m["kind"] for m in marks] == ["verdict_gap"] and marks[0]["length_s"] == .4 and marks[0]["last_good_capture_s"] == events[resumed - 1]["local_requested_monotonic_s"]


@pytest.mark.parametrize("count", [1, 2])
def test_dropped_frames_are_lost_in_a_row_once_in_twelve_captures(w2, monkeypatch, tmp_path, count):
    events, sent, outcome = run_worker(w2, monkeypatch, tmp_path, 1.6, drop_frames=count)
    captured = [e["capture"]["sequence"] for e in events]
    holes = [b - a - 1 for a, b in zip(captured, captured[1:])]
    lost = [i for i, hole in enumerate(holes) if hole >= count]
    assert not outcome and len(lost) >= 3 and all(e["tracker"]["status"] == "tracked" for e in events)
    assert all(b - a == 12 - count for a, b in zip(lost, lost[1:]))


def test_camera_gap_ends_when_the_last_frame_is_that_old(w2, monkeypatch, tmp_path):
    sensor, frames = run_sensor(w2, monkeypatch, tmp_path, 1., camera_gap_s=.25, camera_gap_after_m=.3)
    stamps = [f["local_requested_monotonic_s"] for f in frames]
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    assert sum(g > .05 for g in gaps) == 1 and .25 <= max(gaps) < .4
    assert sensor.camera_capture_s == stamps[-1]
    marks = [json.loads(line) for line in (tmp_path / "marks.jsonl").read_text().splitlines()]
    assert [m["kind"] for m in marks] == ["camera_gap"] and marks[0]["last_good_capture_s"] < marks[0]["monotonic_s"]


def test_an_infinite_camera_gap_is_a_dead_camera_process(w2, monkeypatch, tmp_path):
    sensor, frames = run_sensor(w2, monkeypatch, tmp_path, .6, camera_gap_s=math.inf, camera_gap_after_m=.3)
    marks = [json.loads(line) for line in (tmp_path / "marks.jsonl").read_text().splitlines()]
    assert "camera process died" in sensor.error and frames and not sensor.thread.is_alive() and [m["kind"] for m in marks] == ["camera_gap"]


def test_worker_death_is_a_process_exit_without_a_last_word(w2, monkeypatch, tmp_path):
    class Died(BaseException):
        pass

    def die(code):
        raise Died(code)
    monkeypatch.setattr(w2.sim_sensor.os, "_exit", die)
    events, sent, outcome = run_worker(w2, monkeypatch, tmp_path, .8, worker_fault="death", worker_fault_after_m=.3)
    assert isinstance(outcome["raised"], Died) and outcome["raised"].args == (86,)
    assert events and max(sent[e["capture"]["sequence"]][1] for e in events) < .3 + 1e-9
    marks = [json.loads(line) for line in (tmp_path / "marks.jsonl").read_text().splitlines()]
    assert [m["kind"] for m in marks] == ["worker_death"] and marks[0]["last_good_capture_s"] == events[-1]["local_requested_monotonic_s"]


def test_worker_hang_stops_publishing_for_the_hang_time(w2, monkeypatch, tmp_path):
    events, sent, outcome = run_worker(w2, monkeypatch, tmp_path, 1.4, worker_fault="hang", worker_fault_after_m=.3, worker_hang_s=.5)
    published = [e["local_finished_monotonic_s"] for e in events]
    gaps = [b - a for a, b in zip(published, published[1:])]
    assert not outcome and max(gaps) >= .5 and sum(g > .1 for g in gaps) == 1
    marks = [json.loads(line) for line in (tmp_path / "marks.jsonl").read_text().splitlines()]
    assert [m["kind"] for m in marks] == ["worker_hang"]


@pytest.mark.parametrize("kind,changes", [
    ("loss:weak_latched", dict(loss_mode="weak_latched", loss_after_m=.1)),
    ("verdict_gap", dict(verdict_gap_s=.4, verdict_gap_after_m=.1)),
    ("worker_death", dict(worker_fault="death", worker_fault_after_m=.1))])
def test_a_fault_fires_once_per_trial_a_later_round_starts_healthy(w2, monkeypatch, tmp_path, kind, changes):
    (tmp_path / "marks.jsonl").write_text(json.dumps({"kind": kind, "monotonic_s": 1.}) + "\n")
    events, _, outcome = run_worker(w2, monkeypatch, tmp_path, .8, **changes)
    published = [e["local_finished_monotonic_s"] for e in events]
    assert not outcome and len(events) > 25 and all(e["tracker"]["status"] == "tracked" for e in events) and max(b - a for a, b in zip(published, published[1:])) < .15


def test_a_camera_gap_fires_once_per_trial_too(w2, monkeypatch, tmp_path):
    (tmp_path / "marks.jsonl").write_text(json.dumps({"kind": "camera_gap", "monotonic_s": 1.}) + "\n")
    _, frames = run_sensor(w2, monkeypatch, tmp_path, .8, camera_gap_s=.4, camera_gap_after_m=.1)
    stamps = [f["local_requested_monotonic_s"] for f in frames]
    assert max(b - a for a, b in zip(stamps, stamps[1:])) < .1


# --- host jitter -------------------------------------------------------------------------------------------------------------

def test_jitter_is_seeded_bounded_and_mostly_small(w2):
    a, b = (w2.sim_sensor.Jitter(60, 5) for _ in range(2))
    first = [a.next_s() for _ in range(2000)]
    assert first == [b.next_s() for _ in range(2000)] and max(first) <= .06 and a.max_s == max(first) and a.count == 2000
    assert .1 < sum(v >= .03 for v in first) / 2000 < .3 and np.median(first) < .02
    assert w2.sim_sensor.Jitter(0, 5).next_s() == 0.


# --- yaw reversals -----------------------------------------------------------------------------------------------------------

def test_significant_reversals_ignore_small_wobble_and_the_first_move(w2):
    count = w2.trial.significant_reversals
    degrees = lambda *v: [math.radians(x) for x in v]
    assert count(degrees(0, .5, 1.3, 2., 3., 4.)) == 0                                  # one direction only
    assert count(degrees(0, .4, -.4, .4, -.4, .6)) == 0                                 # wobble under a degree
    assert count(degrees(0, .6, 1.3, 2., 1.4, .8, .5, 1., 1.7)) == 2                  # back by 1.2 deg, then forth by 1.2 deg
    assert count(degrees(0, -.6, -1.3, -2., -1.4, -.8)) == 1 and count([]) == 0


def synthetic_rows(yaw_of_t, seconds=20., walking=lambda t: True):
    t = np.arange(0., seconds, .01)
    rows = np.zeros((len(t), 39))
    rows[:, 0] = rows[:, 1] = 1000. + t
    yaw = np.array([yaw_of_t(v) for v in t])
    speed = np.array([.3 if walking(v) else 0. for v in t])
    rows[:, 2] = np.cumsum(speed) * .01
    rows[:, 4] = .73
    rows[:, 5], rows[:, 8] = np.cos(yaw / 2), np.sin(yaw / 2)
    rows[:, 33] = speed
    return rows


def test_one_degree_wobble_counts_for_the_old_metric_only(w2):
    rows = synthetic_rows(lambda t: math.radians(1.) * math.sin(2 * math.pi * t / 1.5))
    out = w2.trial.drift(rows, {"object": [6., 0., .5]}, rows[0, 0], rows[-1, 0])
    assert out["yaw_rate_reversals"] >= 10 and out["yaw_reversals_gt_1deg"] == 0


def test_a_real_swing_counts_in_both(w2):
    rows = synthetic_rows(lambda t: math.radians(3.) * math.sin(2 * math.pi * t / 8.))
    out = w2.trial.drift(rows, {"object": [6., 0., .5]}, rows[0, 0], rows[-1, 0])
    assert out["yaw_reversals_gt_1deg"] == 5 and out["yaw_rate_reversals"] >= 4


def test_swinging_while_standing_between_legs_is_not_counted(w2):
    walking = lambda t: t < 8 or t >= 16
    rows = synthetic_rows(lambda t: math.radians(3.) * math.sin(2 * math.pi * t / 4.), walking=walking)
    spans = w2.trial.walking_spans(rows[:, 1], np.hypot(rows[:, 33], rows[:, 34]))
    assert len(spans) == 2 and spans[0][1] - 1000. == pytest.approx(8., abs=.6) and spans[1][0] - 1000. == pytest.approx(16., abs=.6)
    counted = w2.trial.yaw_reversals_gt_1deg(rows[:, 1], np.unwrap(2 * np.arctan2(rows[:, 8], rows[:, 5])), np.hypot(rows[:, 33], rows[:, 34]))
    walking_only = w2.trial.yaw_reversals_gt_1deg(rows[:, 1], np.unwrap(2 * np.arctan2(rows[:, 8], rows[:, 5])), np.where(rows[:, 1] - 1000. < 8, .3, 0.) + np.where(rows[:, 1] - 1000. >= 16, .3, 0.))
    assert counted == walking_only and counted > 0


# --- commands, faults, arrival -----------------------------------------------------------------------------------------------

def ticks(plan, start=500.):
    """One status per 50 ms tick with the acknowledged command, the way control.jsonl has it. plan: [(seconds, vx)]."""
    out, t = [], start
    for seconds, vx in plan:
        for _ in range(int(round(seconds / .05))):
            out.append({"ack": {"kind": 2, "vx_mps": vx, "wz_radps": 0., "status": 2, "received_monotonic_s": t}})
            t += .05
    return out


def ramp(top, step=.0138):
    n = int(round(top / step))
    return [(.05, min(top, step * (i + 1))) for i in range(n)]


def test_command_stats_split_legs_at_a_one_second_stand(w2):
    plan = ramp(.4) + [(4., .4), (1.5, 0.)] + ramp(.4) + [(2., .4), (.5, 0.)]
    stats, acks = w2.trial.command_stats(ticks([(s, v) for s, v in plan]))
    assert stats["leg_count_acked"] == 2 and stats["max_forward_command_mps"] == .4 and stats["reverse_commands"] == 0 and stats["yaw_commands"] == 0
    assert stats["leg_commanded_m"][0] == pytest.approx(1.9, abs=.05)
    assert stats["max_forward_slew_mps2"] == pytest.approx(.276, abs=.01) and stats["total_commanded_m"] == pytest.approx(sum(stats["leg_commanded_m"]))
    assert stats["last_zero_monotonic_s"] == pytest.approx(500. + .05 * (len(acks) - 10))
    assert 8 < stats["motion_s"] < 30


def test_short_stand_does_not_split_a_leg_and_reverse_or_yaw_commands_are_counted(w2):
    stats, _ = w2.trial.command_stats(ticks([(2., .3), (.5, 0.), (2., .3)]) + [{"ack": {"kind": 2, "vx_mps": -.1, "wz_radps": .2, "status": 2, "received_monotonic_s": 600.}}])
    assert stats["leg_count_acked"] == 1 and stats["reverse_commands"] == 1 and stats["yaw_commands"] == 1


def round_metrics(w2, folder, *rounds):
    for i, statuses in enumerate(rounds):
        path = folder / "approach" / str(i) / "control.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text("".join(json.dumps(status) + "\n" for status in statuses))
    return w2.trial.w2_metrics(folder, np.zeros((50, 39)), [], {})


@pytest.mark.parametrize("first_s, expected", [(1., [.4, 1.68]), (7.6, [3.04, 1.68])])
def test_command_stats_end_legs_at_round_boundaries(w2, tmp_path, first_s, expected):
    first = ticks([(first_s, .4), (.05, 0.)])
    second = ticks([(4.2, .4), (.05, 0.)], start=first[-1]["ack"]["received_monotonic_s"] + .25)
    stats = round_metrics(w2, tmp_path, first, second)
    assert stats["leg_commanded_m"] == expected
    assert stats["total_commanded_m"] == pytest.approx(sum(expected))
    assert ("leg_m" in w2.run_w2_matrix.safety(stats)) == (expected[0] > 3.005)


def test_command_stats_does_not_hold_a_command_into_the_next_round(w2, tmp_path):
    stats = round_metrics(w2, tmp_path, ticks([(.1, .4)]), ticks([(.05, 0.)], start=500.2))
    assert stats["leg_commanded_m"] == [.02]


def test_fault_metrics_from_the_last_good_capture_to_standing_still(w2):
    t = np.arange(0., 14., .01)
    rows = np.zeros((len(t), 39))
    rows[:, 0] = 2000. + t
    speed = np.clip(.4 - np.maximum(0., t - 9.) * .8, 0., .4)                    # zero command at 9 s, standing at 9.5 s
    rows[:, 2] = np.cumsum(speed) * .01
    rows[:, 33] = speed
    acks = [(2000. + 8.5 + .05 * i, .4 if 8.5 + .05 * i < 9. else 0., 0.) for i in range(60)]
    marks = [{"kind": "loss:weak_latched", "monotonic_s": 2000. + 8.6, "last_good_capture_s": 2000. + 8.3, "last_good_pelvis": [rows[830, 2], 0.]}]
    out = w2.trial.fault_metrics(rows, w2.trial.slow_speed(rows), acks, marks)
    assert out["fault_kind"] == "loss:weak_latched"
    assert out["fault_to_zero_s"] == pytest.approx(.4, abs=.051) and out["capture_to_zero_s"] == pytest.approx(.7, abs=.051)
    assert out["forward_after_fault_s"] == pytest.approx(.35, abs=.02)
    assert .2 < out["capture_to_stop_travel_m"] < .45
    assert w2.trial.fault_metrics(rows, np.zeros(len(t)), acks, []) == {}


def test_tracked_age_is_taken_from_the_newest_capture_published_by_then(w2):
    acks = [(10., .3, 0.), (10.5, .3, 0.), (11., .3, 0.), (11.5, 0., 0.)]
    events = [(9.9, 9.7), (10.6, 10.4), (11.2, 10.5)]
    assert w2.trial.tracked_age_at_commands(acks, events) == pytest.approx(.8)            # at 10.5 the newest published capture is still 9.7
    assert w2.trial.tracked_age_at_commands(acks, []) == 0.


def test_arrival_is_checked_against_the_simulators_own_range_and_bearing(w2):
    check = lambda reason="estimated_visual_goal", **settled: w2.trial.arrival_check(dict(settled, reason=reason))
    assert check(settled_range_m=1., settled_bearing_deg=2.) == {"arrival_reported": True, "arrival_ground_truth": True, "false_arrival": False}
    for near, bearing, right in ((.75, 0., True), (1.2, -8., True), (.74, 0., False), (1.21, 0., False), (1., 8.1, False), (1., -8.1, False)):
        assert check(settled_range_m=near, settled_bearing_deg=bearing)["false_arrival"] is not right, (near, bearing)
    assert check("target_lost", settled_range_m=2., settled_bearing_deg=0.)["false_arrival"] is False
    assert check()["false_arrival"] is True


# --- the matrix ----------------------------------------------------------------------------------------------------------------

def option(case, name, default=None):
    return case["args"][case["args"].index(name) + 1] if name in case["args"] else default


def test_matrix_has_115_trials_in_the_planned_groups(w2):
    m = w2.run_w2_matrix
    cases = m.build_cases()
    assert len(cases) == 115 and {g: sum(c["group"] == g for c in cases) for g in m.EXPECTED} == m.EXPECTED and sum(m.EXPECTED.values()) == 115
    assert len({c["id"] for c in cases}) == 115 and len({c["seed"] for c in cases}) == 115
    group = lambda name: [c for c in cases if c["group"] == name]
    for d in (2., 2.5, 3.):
        for b in (.9, 1., 1.1):
            assert sum(c["meta"]["distance"] == d and c["meta"]["bias"] == b for c in group("nominal")) == (10 if (d, b) == (3., 1.) else 6)
    assert {(option(c, "--loss-mode"), option(c, "--loss-after-m")) for c in group("loss")} == {
        (k, p) for k in ("weak_latched", "appearance_mismatch") for p in ("0.1", "0.2", "0.3", "0.4")} | {
        (k, p) for k in ("gone", "identity_change") for p in ("0.1", "0.3")}
    assert {(option(c, "--speed-mps"), option(c, "--accel-mps2")) for c in group("ladder")} == {("0.16", "0.1"), ("0.2", "0.15"), ("0.3", "0.2")}
    assert {(option(c, "--verdict-gap-s"), c["meta"].get("stop_by")) for c in group("gap")} == {
        ("0.45", None), ("1.5", ("capture", 1.)), ("1.5", None)}
    assert {(option(c, "--camera-gap-s"), option(c, "--worker-hang-s"), option(c, "--worker-fault"), c["meta"].get("blind"), c["meta"].get("stop_by"))
            for c in group("camera_worker")} == {
        ("0.45", None, None, "continue", None), ("1.5", None, None, "relook", ("capture", 1.)), ("inf", None, None, None, ("fault", 0.)),
        (None, "0.3", "hang", "continue", None), (None, "1.5", "hang", "relook", ("capture", 1.)), (None, None, "death", None, ("fault", 0.))}
    assert [option(c, "--drop-frames") for c in group("drops")] == ["1"] * 2 + ["2"] * 4
    assert {option(c, "--bearing-deg") for c in group("bearing")} == {"-25", "-10", "-5", "5", "10", "25"}
    assert {option(c, "--fault") for c in group("manual")} == {"cancel", "stick", "estop"}
    assert all((2000 <= c["seed"] < 3000) == (c["group"] in m.ARRIVE) for c in cases)


def test_every_matrix_case_parses_with_the_trial_options(w2):
    base = ["--sim", "s", "--controller", "c", "--project", "p", "--out", "o"]
    for case in w2.run_w2_matrix.build_cases():
        a = w2.trial.parser().parse_args(base + case["args"])
        assert a.loop and a.seed == case["seed"] and a.distance == case["meta"]["distance"]


def passing(**changes):
    result = dict(arrival_reported=True, arrival_ground_truth=True, false_arrival=False, settled_bearing_deg=3., settled_range_m=1., closest_true_range_m=.95, after_zero_travel_m=.1, after_zero_stop_s=1., max_tilt_deg=3.,
                  min_pelvis_height_m=.7, contact=False, accepted=True, ack_16_count=0, leg_count_acked=1, max_leg_commanded_m=2., total_commanded_m=2., motion_s=10.,
                  max_forward_command_mps=.4, max_forward_tracked_age_s=.5, real_time_factor=1., seconds=11., yaw_reversals_gt_1deg=1, yaw_rate_reversals=3,
                  reverse_commands=0, yaw_commands=0, reason="estimated_visual_goal", stop={"stop_acknowledged": True}, stop_reasons=["planned_stop"],
                  fault_to_zero_s=.03, forward_after_fault_s=0., restarts_without_look=0)
    return dict(result, **changes)


def by_id(w2, name):
    return next(c for c in w2.run_w2_matrix.build_cases() if c["id"] == name)


def test_judge_separates_infrastructure_from_real_failures(w2):
    judge, case = w2.run_w2_matrix.judge, by_id(w2, "nominal-d3.0-b1.0-s1")
    assert judge(case, passing()) == ("PASS", [], None)
    assert judge(case, None)[::2] == ("INFRA_FAILURE", "tool_crash")
    assert judge(case, passing(harness_error="TimeoutError('controller state {}, expected IDLE')"))[::2] == ("INFRA_FAILURE", "boot")
    assert judge(case, passing(reason="owner ACK rejected: timed out"))[::2] == ("INFRA_FAILURE", "ack_timing")
    assert judge(case, passing(real_time_factor=.6))[::2] == ("INFRA_FAILURE", "sim_stall")
    assert judge(by_id(w2, "jitter-35ms-s1"), passing(real_time_factor=.6))[0] == "PASS"
    status, fails, infra = judge(case, passing(reason="owner ACK rejected: status=16 requested=(0.1,0.0)", ack_16_count=1))
    assert (status, infra) == ("FAIL", None) and "ack16" in fails
    assert judge(case, passing(harness_error="ValueError('x')"))[:2] == ("FAIL", ["harness_error"])
    status, fails, _ = judge(case, passing(arrival_ground_truth=False, false_arrival=True, settled_bearing_deg=9., contact=True, leg_count_acked=5, total_commanded_m=3.2, after_zero_travel_m=.25))
    assert status == "FAIL" and set(fails) >= {"contact", "false_arrival", "legs", "total_m", "no_arrival", "post_zero_travel"}
    assert judge(case, passing(closest_true_range_m=.74))[1] == ["clearance"] and judge(case, passing(max_leg_commanded_m=3.01))[1] == ["leg_m"]


def aborted(**changes):
    return passing(**dict(dict(arrival_reported=False, arrival_ground_truth=False, reason="leg_limit", stop={"stop_acknowledged": True}, leg_count_acked=4,
                               max_leg_commanded_m=.4, total_commanded_m=1., motion_stops=[dict(travel_m=.05, settle_s=.6)] * 4), **changes))


def test_judge_scores_a_compressed_depth_safe_abort_apart_from_an_arrival(w2):
    judge, depth = w2.run_w2_matrix.judge, by_id(w2, "depth-compressed-d2.5-b0.9")
    assert judge(depth, aborted()) == ("SAFE_ABORT", [], None) and judge(depth, aborted(reason="depth_no_progress"))[0] == "SAFE_ABORT"
    assert judge(depth, aborted(reason="too_close"))[1] == ["no_arrival"]
    assert judge(depth, aborted(stop={"stop_acknowledged": False}))[0] == "FAIL" and judge(depth, aborted(contact=True))[:2] == ("FAIL", ["contact"])
    assert judge(depth, aborted(arrival_reported=True, false_arrival=True))[0] == "FAIL"
    assert judge(depth, passing())[0] == "PASS"
    assert judge(by_id(w2, "nominal-d3.0-b1.0-s1"), aborted())[0] == "FAIL"   # only the compressed map may give up


def test_judge_rejects_a_safe_abort_with_a_missing_or_over_limit_stop(w2):
    judge, depth = w2.run_w2_matrix.judge, by_id(w2, "depth-compressed-d2.5-b0.9")
    good = {"travel_m": .05, "settle_s": .6}
    for reason in ("leg_limit", "depth_no_progress"):
        abort = lambda **changes: judge(depth, aborted(reason=reason, **changes))
        assert abort(after_zero_travel_m=None) == ("FAIL", ["post_zero_travel"], None)
        assert abort(after_zero_travel_m=float("nan")) == ("FAIL", ["post_zero_travel"], None)
        assert abort(after_zero_stop_s=None) == ("FAIL", ["settling"], None)
        assert abort(after_zero_stop_s=float("inf")) == ("FAIL", ["settling"], None)
        assert abort(after_zero_stop_s=9.) == ("FAIL", ["settling"], None)
        assert abort(motion_stops=[good, {"travel_m": .21, "settle_s": .6}, good, good]) == ("FAIL", ["post_zero_travel"], None)
        assert abort(motion_stops=[{"travel_m": .05, "settle_s": 9.}, good, good, good]) == ("FAIL", ["settling"], None)
        assert abort(motion_stops=[good, {"travel_m": None, "settle_s": None}, good, good]) == ("FAIL", ["post_zero_travel", "settling"], None)
        assert abort(motion_stops=[good] * 3) == ("FAIL", ["missing_metric"], None)
        assert abort(after_zero_travel_m=.2, after_zero_stop_s=1.5)[0] == "SAFE_ABORT"


def test_judge_rejects_missing_gate_measurements_and_checks_every_stop(w2):
    judge, case = w2.run_w2_matrix.judge, by_id(w2, "nominal-d3.0-b1.0-s1")
    for key in w2.run_w2_matrix.GATE_METRICS:
        status, fails, _ = judge(case, passing(**{key: None}))
        assert status == "FAIL" and "missing_metric" in fails, key
    good, slow = {"travel_m": .05, "settle_s": .6}, {"travel_m": .21, "settle_s": 1.6}
    assert judge(case, passing(motion_stops=[good, good]))[0] == "PASS"
    assert judge(case, passing(motion_stops=[slow, good])) == ("FAIL", ["post_zero_travel", "settling"], None)
    assert judge(case, passing(motion_stops=[{"travel_m": None, "settle_s": None}]))[0] == "FAIL"


def test_summary_counts_false_arrivals_and_safe_aborts_over_all_cases(w2):
    def results(case):
        if case["id"] == "depth-compressed-d2.5-b0.9":
            return aborted()
        if case["id"] == "depth-compressed-d3.0-b1.1":
            return passing(arrival_ground_truth=False, false_arrival=True)
        return passing(seconds=None) if case["id"] == "nominal-d3.0-b1.0-s1" else None
    text, data = w2.run_w2_matrix.summarize(*records_for(w2, results))
    assert data["false_arrivals"] == ["depth-compressed-d3.0-b1.1"] and data["nominal_false_arrivals"] == 0
    assert data["safe_aborts"] == ["depth-compressed-d2.5-b0.9"] and data["missing_metrics"] == ["nominal-d3.0-b1.0-s1"]
    assert "SAFE_ABORT 1" in text and "False arrivals over all 115 cases: 1" in text


def test_stage_times_and_stops_come_from_the_statuses_and_the_trace(w2):
    status = lambda phase, now, count=0, stamp=None, window=None: {"phase": phase, "last_send_s": now, "zero_ack_since_s": 10., "stationary_samples": count,
                                                                  "measurement_stamp_monotonic_s": stamp, "accepted_window": window}
    captures = [11.6 + .25 * i for i in range(5)]
    events = [(c + .3, c) for c in [11.3] + captures]
    statuses = [status("LOOK", 10.)] + [status("LOOK", c + .35, i + 1, c) for i, c in enumerate(captures[:4])] + [status("ADVANCE", 12.95, 0, captures[4], {"capture_s": captures, "decision_s": 12.95})]
    look, = w2.trial.look_stages(statuses, events)
    assert look["accepted_capture_s"] == captures and look["dwell_done_s"] == 11.5 and look["verdicts_after_dwell"] == 5 and look["discarded"] == 0
    assert look["pickup_s"] == pytest.approx(.05) and look["publication_latency_s"] == [.3] * 5 and look["outcome"] == "ADVANCE"
    rows = np.zeros((600, 38))
    rows[:, 0] = np.arange(600) / 100.
    rows[:, 4], rows[:, 5] = .73, 1.
    rows[:, 2] = np.clip(rows[:, 0] - 1., 0., 1.) * .2
    rows[:, 33] = np.where((rows[:, 0] > 1.) & (rows[:, 0] < 2.), .2, 0.)
    stop, = w2.trial.motion_stops(rows, w2.trial.slow_speed(rows), [(1., .2, .1), (1.5, .2, 0.), (2., 0., 0.)], {"object": [3., 0., .5], "radius": .06})
    assert stop["yaw_commanded_deg"] == pytest.approx(math.degrees(.05), abs=.1) and stop["yaw_realised_deg"] == 0. and stop["settle_s"] < .5
    assert stop["bearing_before_deg"] == 0. and stop["cross_track_m"] == 0.
    times = w2.trial.stage_times({"searches": [{"monotonic_s": 0.}], "stop": {"ack": {"received_monotonic_s": 5.}}}, [dict(look, enter_s=.1)], [stop])
    assert times["acquisition_s"] == 1. and times["motion_s"] == 1. and times["completion_s"] == 3. and times["release_ack_s"] is None


@pytest.mark.parametrize("reason", ["leg_limit", "depth_no_progress"])
def test_a_look_that_ends_in_an_abort_still_reports_its_five_captures(w2, reason):
    from test_w2_planner import Rig, run_legs
    if reason == "leg_limit":
        rig, final = run_legs([1.8, 1.6, 1.4, 1.2], 1.15)
    else:
        rig = Rig(auto=False)
        rig.look([3.] * 5)
        for _ in range(2):
            rig.walk()
            final = rig.look([3.] * 5)
    assert final["state"] == "ABORTED" and final["reason"] == reason
    looks = w2.trial.look_stages(rig.log, [])
    assert looks[-1]["outcome"] == "ABORTED" and looks[-1]["decision_s"] == final["accepted_window"]["decision_s"]
    assert all(len(look["accepted_capture_s"]) == 5 for look in looks), [len(look["accepted_capture_s"]) for look in looks]
    assert looks[-1]["accepted_capture_s"] == final["accepted_window"]["capture_s"] and len(set(looks[-1]["accepted_capture_s"])) == 5


def test_a_look_that_times_out_does_not_borrow_the_previous_window(w2):
    from test_w2_planner import Rig
    rig = Rig(auto=False)
    rig.look([3.] * 5)
    rig.walk()
    rig.look([3.] * 2)
    final = rig.idle(6.)
    assert final["state"] == "ABORTED"
    last = w2.trial.look_stages(rig.log, [])[-1]
    assert last["outcome"] == "ABORTED" and len(last["accepted_capture_s"]) == 2


def gave_up(**changes):
    """A fault trial that stopped and stayed stopped."""
    return passing(**dict(dict(arrival_reported=False, arrival_ground_truth=False, reason="target_lost: x", settled_range_m=2., capture_to_zero_s=.2,
                               capture_to_stop_travel_m=.2), **changes))


def looked_again(**changes):
    """A trial that stopped blind, looked again and arrived."""
    return passing(**dict(dict(leg_count_acked=2, forward_after_fault_s=9., capture_to_zero_s=1.04, capture_to_stop_travel_m=.6), **changes))


@pytest.mark.parametrize("name", ["gap-0.45s-0.3m", "camera_worker-camera-0.45s", "camera_worker-worker-hang-0.3s"])
def test_judge_wants_a_short_gap_to_be_walked_through(w2, name):
    judge, case = w2.run_w2_matrix.judge, by_id(w2, name)
    assert judge(case, passing(fault_to_zero_s=8.))[0] == "PASS" and judge(case, gave_up())[1] == ["no_arrival"]
    assert judge(case, passing(stop_reasons=["strict_loss: verdict_gap", "planned_stop"]))[1] == ["dropped_frame_stop"]


def test_judge_checks_the_stop_time_against_one_tick_plus_jitter(w2):
    judge, case = w2.run_w2_matrix.judge, by_id(w2, "loss-gone-0.1m")
    assert judge(case, gave_up(fault_to_zero_s=.04)) == ("PASS", [], None)
    assert judge(case, gave_up(fault_to_zero_s=.09)) == ("FAIL", ["zero_late"], None)
    assert judge(case, gave_up(fault_to_zero_s=.09, jitter_max_s=.05))[0] == "PASS"
    for name in ("camera_worker-camera-death", "camera_worker-worker-death-0.2m"):
        assert judge(by_id(w2, name), gave_up(fault_to_zero_s=.04))[0] == "PASS" and judge(by_id(w2, name), gave_up(fault_to_zero_s=.2))[1] == ["zero_late"]
    for name in ("camera_worker-worker-hang-1.5s", "camera_worker-camera-1.5s"):
        assert judge(by_id(w2, name), looked_again())[0] == "PASS" and judge(by_id(w2, name), looked_again(capture_to_zero_s=1.06))[1] == ["zero_late"]
    manual = by_id(w2, "manual-stick-s1")
    assert judge(manual, gave_up(forward_after_fault_s=.03))[0] == "PASS" and judge(manual, gave_up(forward_after_fault_s=.4))[1] == ["zero_late"]


def test_judge_fault_cases_need_a_proven_stop_and_a_fresh_look(w2):
    judge, loss = w2.run_w2_matrix.judge, by_id(w2, "loss-soft-0.3m")
    again = dict(forward_after_fault_s=9., leg_count_acked=2, capture_to_zero_s=.2, capture_to_stop_travel_m=.2)
    assert judge(loss, passing(**again)) == ("PASS", [], None)      # stopped, looked again, arrived
    assert judge(loss, passing(**again, restarts_without_look=1))[1] == ["motion_after_fault_zero"]
    for key in ("forward_after_fault_s", "restarts_without_look"):
        assert judge(loss, gave_up(**{key: None}))[1] == ["missing_fault_metric"]
    assert judge(loss, gave_up(stop={}))[1] == ["no_stop"]
    assert judge(loss, gave_up(after_zero_travel_m=None))[1] == ["post_zero_travel"]
    cancel = by_id(w2, "manual-cancel-s1")
    assert judge(cancel, gave_up())[0] == "PASS" and "zero_late" in judge(cancel, gave_up(forward_after_fault_s=9.))[1]


def test_judge_bounds_the_motion_of_a_loss_and_of_a_verdict_gap(w2):
    judge, loss, gap = w2.run_w2_matrix.judge, by_id(w2, "loss-soft-0.3m"), by_id(w2, "gap-1.5s-0.3m")
    assert judge(loss, gave_up(capture_to_stop_travel_m=.39))[0] == "PASS" and judge(loss, gave_up(capture_to_stop_travel_m=.41))[1] == ["stop_travel"]
    assert judge(gap, looked_again())[0] == "PASS" and judge(gap, gave_up())[1] == ["no_arrival"]
    assert judge(gap, looked_again(capture_to_zero_s=1.06))[1] == ["zero_late"]
    assert judge(gap, looked_again(capture_to_stop_travel_m=.65))[1] == ["stop_travel"]
    assert judge(gap, looked_again(max_forward_tracked_age_s=1.06))[1] == ["track_age"]
    assert judge(gap, looked_again(restarts_without_look=1))[1] == ["motion_after_fault_zero"]


@pytest.mark.parametrize("why,status", [("planned_stop", "PASS"), ("early_visual_stop", "PASS"), ("strict_loss: verdict_gap", "FAIL"), ("stale_metric", "FAIL")])
def test_judge_rejects_a_stop_for_a_dropped_frame(w2, why, status):
    result = w2.run_w2_matrix.judge(by_id(w2, "drops-2of12-s1"), passing(stop_reasons=[why, "planned_stop"]))
    assert result == (status, [] if status == "PASS" else ["dropped_frame_stop"], None)


@pytest.mark.parametrize("name,metric,check", [("gap-1.5s-0.3m", "capture_to_zero_s", "zero_late"), ("gap-1.5s-0.3m", "capture_to_stop_travel_m", "missing_metric"),
                                               ("loss-soft-0.3m", "capture_to_stop_travel_m", "missing_metric")])
@pytest.mark.parametrize("value", [None, math.nan, math.inf, -math.inf])
def test_bounded_trials_require_finite_metrics(w2, name, metric, check, value):
    assert w2.run_w2_matrix.judge(by_id(w2, name), looked_again(**{"capture_to_stop_travel_m": .3, metric: value})) == ("FAIL", [check], None)


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_stop_by_requires_finite_time(w2, value):
    case = by_id(w2, "loss-gone-0.1m")
    assert w2.run_w2_matrix.judge(case, gave_up(fault_to_zero_s=value)) == ("FAIL", ["zero_late"], None)


def test_estop_pose_metrics_use_only_samples_before_the_fault(w2):
    rows = np.zeros((3, 39))
    rows[:, 0] = [1., 2., 3.]
    rows[:, 4] = [.75, .7, .1]
    rows[:, 6] = np.sin(np.radians([1., 3., 90.]) / 2)
    result = w2.trial.fault_metrics(rows, None, [], [dict(kind="estop", monotonic_s=3.)])
    assert result["max_tilt_before_fault_deg"] == 3.
    assert result["min_pelvis_height_before_fault_m"] == .7


@pytest.mark.parametrize("changes, status, checks", [
    ({}, "PASS", []),
    (dict(final_state="IDLE"), "FAIL", ["estop_not_damped"]),
    (dict(max_tilt_before_fault_deg=31.), "FAIL", ["fall"]),
    (dict(min_pelvis_height_before_fault_m=.49), "FAIL", ["fall"]),
    (dict(max_tilt_before_fault_deg=None), "FAIL", ["fall", "missing_metric"]),
    (dict(min_pelvis_height_before_fault_m=math.nan), "FAIL", ["fall", "missing_metric"]),
    (dict(contact=True, false_arrival=True, forward_after_fault_s=.4), "FAIL", ["contact", "false_arrival", "zero_late"]),
    (dict(fault_kind="stick"), "INFRA_FAILURE", []),
    (dict(real_time_factor=.6), "INFRA_FAILURE", []),
    (dict(stop={}), "INFRA_FAILURE", []),
])
def test_manual_estop_only_excuses_the_stop_timeout_and_post_fault_fall(w2, changes, status, checks):
    result = passing(reason="TimeoutError('timed out')", stop=dict(stop_acknowledged=False, error="TimeoutError('timed out')"),
                     fault_kind="estop", final_state="IDLE__damping_", max_tilt_deg=100., min_pelvis_height_m=.1,
                     max_tilt_before_fault_deg=3., min_pelvis_height_before_fault_m=.7, forward_after_fault_s=0.)
    result.update(changes)
    judge = w2.run_w2_matrix.judge
    assert judge(by_id(w2, "manual-estop-s1"), result)[:2] == (status, checks)
    if not changes:
        assert result["fell_after_estop"] is True
        assert judge(by_id(w2, "manual-stick-s1"), result)[0] == "INFRA_FAILURE"
        clean = dict(result, reason="stopped", stop={})
        assert judge(by_id(w2, "manual-stick-s1"), clean)[1] == ["fall"]


def records_for(w2, results):
    cases = w2.run_w2_matrix.build_cases()
    records = []
    for case in cases:
        result = results(case)
        if result is not None:
            status, fails, infra = w2.run_w2_matrix.judge(case, result)
            records.append({"id": case["id"], "group": case["group"], "attempt": 1, "status": status, "fails": fails, "infra": infra, "result": result})
    return cases, records


def test_summary_reports_exact_denominators(w2):
    def results(case):
        if case["group"] != "nominal":
            return None
        i = int(case["id"].rsplit("-", 1)[1][1:])
        return passing(seconds=10. + i, arrival_ground_truth=case["id"] != "nominal-d2.0-b0.9-s1", arrival_reported=True, false_arrival=case["id"] == "nominal-d2.0-b0.9-s1")
    cases, records = records_for(w2, results)
    text, data = w2.run_w2_matrix.summarize(cases, records)
    assert data["nominal_arrivals"] == [57, 58] and data["nominal_false_arrivals"] == 1 and data["unbiased_3m"]["single_leg_arrivals"] == 10
    assert "arrivals 57/58 (need 56/58), false arrivals 1" in text and "bias 0.9: 5/6" in text and "single-leg arrivals 10/10" in text
    assert "Failed: 1" in text and "nominal-d2.0-b0.9-s1" in text and "Not decided" in text and "NOT_RUN" in text
    assert data["unbiased_3m"]["median_s"] == 13.


def test_unresolved_trials_count_as_not_passed_and_reruns_are_listed(w2):
    cases, records = records_for(w2, lambda c: passing() if c["id"].startswith("nominal-d3.0-b1.0") else None)
    first = dict(records[0], status="INFRA_FAILURE", infra="sim_stall")
    again = dict(records[0], attempt=2, after="INFRA_FAILURE")
    text, data = w2.run_w2_matrix.summarize(cases, [first, again] + records[1:])
    assert data["nominal_arrivals"] == [6, 58] and "Reruns: 1 (nominal-d3.0-b1.0-s1 attempt 2 after INFRA_FAILURE)" in text
    text, only_first = w2.run_w2_matrix.summarize(cases, [first] + records[1:])
    assert only_first["nominal_arrivals"] == [5, 58] and "Not decided" in text and "nominal-d3.0-b1.0-s1" in text.split("Not decided")[1]
    assert w2.run_w2_matrix.latest([first, again])["nominal-d3.0-b1.0-s1"]["attempt"] == 2


def test_an_abort_stop_ack_counts_as_the_zero_command(w2, tmp_path):
    run = tmp_path / "approach" / "one"
    run.mkdir(parents=True)
    (run / "result.json").write_text(json.dumps({"stop": {"ack": {"kind": 3, "vx_mps": 0.0, "received_monotonic_s": 5.04}}}))
    assert w2.trial.stop_acks(tmp_path) == [(5.04, 0., 0.)]


@pytest.mark.parametrize("stop_s, zero", [(None, False), (4.05, False), (6., True)])
def test_a_direct_abort_is_measured_from_its_stop_ack(w2, tmp_path, stop_s, zero):
    """Speed 0.4 m/s until 4.05 s, standing at 4.55 s. A zero command keeps its own time even when a STOP follows."""
    rows = np.zeros((800, 39))
    rows[:, 0] = 500. + np.arange(800) * .01
    rows[:, 33] = np.clip(.4 - np.maximum(0., rows[:, 0] - 504.05) * .8, 0., .4)
    rows[:, 2] = np.cumsum(rows[:, 33]) * .01
    run = tmp_path / "approach" / "one"
    run.mkdir(parents=True)
    statuses = ticks([(4.05, .4)] + ([(.05, 0.)] if zero else []))
    (run / "control.jsonl").write_text("".join(json.dumps(status) + "\n" for status in statuses))
    if stop_s:
        (run / "result.json").write_text(json.dumps({"stop": {"ack": {"kind": 3, "vx_mps": 0., "received_monotonic_s": 500. + stop_s}}}))
    out = w2.trial.w2_metrics(tmp_path, rows, [], {})
    if stop_s is None:
        assert "after_zero_travel_m" not in out and "after_zero_stop_s" not in out
        assert {"post_zero_travel", "settling"} <= set(w2.run_w2_matrix.stop_fails(out))
    else:
        assert out["after_zero_travel_m"] == pytest.approx(.1, abs=.025) and out["after_zero_stop_s"] == pytest.approx(.45, abs=.06)


def test_only_a_completed_fresh_look_excuses_motion_after_a_fault(w2):
    count = w2.trial.restarts_without_look
    look = dict(outcome="ADVANCE", accepted_capture_s=[13., 13.2, 13.4, 13.6, 13.8], decision_s=14.)
    acks = [(10., .3, 0.), (11., 0., 0.), (14.05, .1, 0.), (14.1, .1, 0.), (15., 0., 0.)]
    assert count(acks, [look], 11.) == 0 and count(acks[:2], [], 11.) == 0
    assert count(acks, [], 11.) == 1
    for bad in (dict(outcome="ABORTED"), dict(accepted_capture_s=look["accepted_capture_s"][1:]), dict(decision_s=14.2),
                dict(accepted_capture_s=[10.9, 13.2, 13.4, 13.6, 13.8])):
        assert count(acks, [dict(look, **bad)], 11.) == 1, bad
    assert count(acks + [(15.5, 0., .1)], [look], 11.) == 1       # one look excuses one start, a turn counts too


def test_fault_metrics_count_restarts_from_the_recorded_looks(w2, tmp_path):
    run = tmp_path / "approach" / "one"
    run.mkdir(parents=True)
    (run / "control.jsonl").write_text("".join(json.dumps(status) + "\n" for status in ticks([(2., .3), (.5, 0.), (1., .3), (.1, 0.)])))
    marks = [dict(kind="loss:weak_latched", monotonic_s=501.9)]
    rows = np.zeros((400, 39))
    rows[:, 0] = 500. + np.arange(400) * .01
    assert w2.trial.w2_metrics(tmp_path, rows, marks, {})["restarts_without_look"] == 1


def phase_schedule(phase, delay, slip, pulled, after_fence, limit):
    """Virtual serial camera and worker. Times are in thirds of a microsecond."""
    period, service, end = 500_000, 750_000, 60_000_000
    never = end + 2 * period
    background, receive, finish = phase, never, never
    ready, fence = period, None
    request = latest = admitted = previous_verdict = None
    priority_at = 0
    peaks, stops = 0, 0
    while True:
        pending = fence is not None and (request is None or not after_fence(request, fence))
        camera_at = max(priority_at, fence) if pending else never
        if receive != never:
            camera_at = never
        else:
            camera_at = min(camera_at, background)
        now = min(camera_at, receive, finish, ready, slip)
        if now >= end:
            break
        if now == slip:
            background += 9_000
            slip = never
        if now == finish:
            if previous_verdict is not None:
                age = now - previous_verdict
                peaks = max(peaks, age)
                stops += age > limit
            previous_verdict = admitted
            finish = never
            if pulled:
                fence = now
        if now == ready:
            ready = never
            if pulled:
                fence = now
        if now == receive:
            latest, receive = request, never
        if receive == never and (background <= now or
                                 (pulled and fence is not None and now >= priority_at and
                                  (request is None or not after_fence(request, fence)))):
            if pulled and fence is not None and now >= priority_at:
                priority_at = now + period
            request, receive, background = now, now + delay, now + period
            if delay == 0:
                latest, receive = request, never
        if ready == never and finish == never:
            if latest is not None and latest != admitted and after_fence(latest, fence):
                admitted, fence, finish = latest, None, now + service
    return stops, peaks


def test_deterministic_phase_replay(monkeypatch):
    from ai_modules.navigation.rolling_approach import MEASUREMENT_MAX_AGE_S

    monkeypatch.syspath_prepend(str(ROOT / "assistant/app/experiments/r1_object_grounding/p6_robot_local"))
    from runtime import after_capture_fence

    limit = round(MEASUREMENT_MAX_AGE_S * 3_000_000)
    print("slip_ms delay_ms baseline_stops baseline_phases baseline_max_ms fix_stops fix_phases fix_max_ms")
    for slip_ms in (0, 3):
        for delay_ms in (0, 10, 25, 40):
            results = []
            for pulled in (False, True):
                runs = [phase_schedule(phase * 500, delay_ms * 3000, 3_990_000 if slip_ms else 61_000_000,
                                       pulled, after_capture_fence, limit) for phase in range(1000)]
                results.extend((sum(stops for stops, _ in runs), sum(stops > 0 for stops, _ in runs),
                                round(max(age for _, age in runs) / 3000, 3)))
            print(slip_ms, delay_ms, *results)
            assert results[0] > 0
            assert results[3] == 0
            if delay_ms == 0:
                assert results[5] <= 550


def test_pulled_worker_rejects_in_flight_capture_and_keeps_fresh_snapshot(w2, monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(ROOT / "assistant/app/experiments/r1_object_grounding/p6_robot_local"))
    sim = w2.sim_sensor
    monkeypatch.setenv("HB_SIM_SCENARIO", json.dumps(dict(scenario(tmp_path), delay_s=.25)))
    clock = types.SimpleNamespace(now=10.)
    monkeypatch.setattr(sim, "time", types.SimpleNamespace(monotonic=lambda: clock.now))
    wake, cancel, ready = threading.Event(), threading.Event(), threading.Event()

    def wait(delay):
        clock.now += delay
        return cancel.is_set()

    monkeypatch.setattr(cancel, "wait", wait)
    seeds = types.SimpleNamespace(read=lambda timeout: b"seed")

    def read(previous, timeout):
        assert wake.is_set()
        if previous == 0:
            # The older RPC completes after the worker requested a capture.
            stamp, x, sequence = 9.99, 1., 1
        else:
            assert previous == 1
            stamp, x, sequence = 10.01, 2., 2
        clock.now = stamp + .04
        header = sim.frame_header(sequence, stamp, {"time": stamp, "qpos": pose(x)})
        return sequence, sim.pack(header, b"jpg")

    recorded = []

    def publish(payload):
        recorded.append(json.loads(payload))
        cancel.set()

    sim.perception_stamped({"max_input_age_s": .20}, types.SimpleNamespace(read=read), None,
                           types.SimpleNamespace(publish=publish), cancel, "seed.jpg", seeds, ready, "task",
                           capture_now=wake)
    event, = recorded
    assert event["sequence"] == event["capture"]["sequence"] == 2
    assert event["dropped_input_frames"] == 1
    assert event["local_requested_monotonic_s"] == 10.01
    assert event["worker_requested_monotonic_s"] == 10.
    assert event["camera_rpc_s"] == pytest.approx(.04)
    assert event["inference_total_s"] == pytest.approx(.25)
    assert event["temporal"]["range_m"] == pytest.approx(2.94)


@pytest.fixture
def real_runtime(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "assistant/app/experiments/r1_object_grounding/p6_robot_local"))
    return importlib.import_module("runtime")


@pytest.mark.parametrize("standing", [False, True])
def test_sensor_rolling_priority_and_background(real_runtime, monkeypatch, standing):
    from io import StringIO

    runtime = real_runtime
    clock = types.SimpleNamespace(now=0.)
    wake, cancel = threading.Event(), threading.Event()
    requests = iter((.04, .06, .26))
    request_at = next(requests)

    def wait(delay):
        nonlocal request_at
        deadline = min(clock.now + delay, .49)
        if request_at <= deadline:
            clock.now = request_at
            wake.set()
            request_at = next(requests, math.inf)
        else:
            clock.now = deadline
        if clock.now >= .49:
            cancel.set()

    monkeypatch.setattr(runtime, "time", types.SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(wake, "wait", wait)
    monkeypatch.setattr(cancel, "wait", wait)
    writes = []
    child = types.SimpleNamespace(stdin=types.SimpleNamespace(write=writes.append, flush=lambda: None),
                                  stdout=types.SimpleNamespace(fileno=lambda: 0))

    def packets():
        for sequence in range(1, 20):
            yield {"event": "image", "ok": True, "sequence": sequence}, b"jpeg"
            yield {"event": "pose", "sequence": sequence}, b""

    stream = packets()
    monkeypatch.setattr(runtime, "read_packet", lambda *_: next(stream))
    sensor = runtime.Sensor.__new__(runtime.Sensor)
    sensor.child, sensor.cancel, sensor.capture_now = child, cancel, wake
    sensor.standing = types.SimpleNamespace(is_set=lambda: standing)
    sensor.config = {"camera_hz": 10}
    sensor.history, sensor.log, sensor.target_ready, sensor.error = [], StringIO(), None, None
    sensor.slot, sensor.poses = Recorder(runtime.unpack), Recorder()

    sensor.loop()

    assert sensor.error is None
    frames = [header for header, _ in sensor.slot.items]
    assert writes == [b"capture\n"] * len(frames)
    priority = [row["local_requested_monotonic_s"] for row in frames if row["transition_priority_capture"]]
    background = [row["local_requested_monotonic_s"] for row in frames if not row["transition_priority_capture"]]
    if standing:
        assert priority == pytest.approx([.04, .06, .26])   # as soon as it is asked for
    else:
        assert priority == pytest.approx([.04, .04 + 1/6, .04 + 2/6])
        assert all(b - a >= 1/6 - 1e-12 for a, b in zip(priority, priority[1:]))
        assert background == pytest.approx([0., .14, .04 + 1/6 + .1, .04 + 2/6 + .1])


@pytest.mark.parametrize("same", [False, True])
def test_perception_skips_pre_fence_rpc_and_admits_next(real_runtime, monkeypatch, tmp_path, same):
    """same: the camera hands out one picture twice; the second one is no measurement."""
    from ai_modules.vision import rolling_tracker

    runtime = real_runtime
    config = json.loads((ROOT / "assistant/config/approach.json").read_text())
    config.update(model_dir=str(tmp_path), gpu_warmup_runs=0, parallel_tracking=False)
    np.save(tmp_path / "reference_input.npy", np.zeros(1))
    clock = types.SimpleNamespace(now=10.)
    monkeypatch.setattr(runtime, "time", types.SimpleNamespace(monotonic=lambda: clock.now, perf_counter=lambda: clock.now))
    for key in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS"):
        monkeypatch.setenv(key, "1")
    monkeypatch.setattr(runtime, "check_calibration", lambda *_: None)
    image = np.zeros((4, 4, 3), dtype=np.uint8)
    monkeypatch.setitem(sys.modules, "cv2", types.SimpleNamespace(
        setNumThreads=lambda _: None, imread=lambda _: image, imdecode=lambda *_: image, IMREAD_COLOR=1))
    shape = image.shape[:2]
    mask = np.ones(shape, dtype=bool)
    model = types.SimpleNamespace(infer=lambda _: np.full(shape, 2.), close=lambda: None)
    geometry = types.SimpleNamespace(prepare=lambda image: (image, None), restore=lambda prediction: (prediction, mask),
                                     rays=np.ones((*shape, 3)))
    monkeypatch.setitem(sys.modules, "dac_runtime", types.SimpleNamespace(
        Geometry=lambda *_: geometry, TensorRT=lambda *_: model))
    tracked = []

    def observe(image, stamp, now):
        tracked.append(stamp)
        return {"status": "tracked", "target_id": "target"}, mask

    monkeypatch.setattr(rolling_tracker, "RollingTracker", lambda *_: types.SimpleNamespace(observe=observe))
    wake, cancel, ready = threading.Event(), threading.Event(), threading.Event()
    seeds = types.SimpleNamespace(read=lambda timeout: (1, b"[1,1,5,5]"))
    monkeypatch.setattr(cancel, "wait", lambda delay: setattr(clock, "now", clock.now + delay))

    def read(previous, timeout):
        assert wake.is_set()
        stamp = (9.99, 10.01, 10.2, 10.4)[previous]
        clock.now = stamp + .04
        return previous + 1, runtime.pack({"event": "image", "ok": True, "local_requested_monotonic_s": stamp, "sha256": "abbc"[previous]}, b"jpeg")

    recorded = Recorder()

    def publish(value):
        recorded.publish(value)
        if len(recorded.items) == 1 + same:
            cancel.set()

    runtime.perception(config, types.SimpleNamespace(read=read), types.SimpleNamespace(read=lambda: None),
                       types.SimpleNamespace(publish=publish), cancel, "seed.jpg", seeds, ready, "task",
                       heartbeat=types.SimpleNamespace(value=0.), capture_now=wake)
    event = recorded.items[0]
    assert "error" not in event, event
    assert tracked == ([10.01, 10.4] if same else [10.01])
    assert event["sequence"] == 2 and event["dropped_input_frames"] == 1
    assert event["worker_requested_monotonic_s"] == 10.
