"""The tracker of a walk's object: YOLO says which thing it is, the points carry it between two answers.

The points are scripted here, so the rules are tested without OpenCV. Real pictures: see test_points_lost_in_real_pixels.
"""
import importlib.util
import json
from pathlib import Path
import sys
import threading
import time

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "assistant/app")]
from ai_modules.navigation.rolling_approach import classify_track  # noqa: E402
from ai_modules.vision import rolling_tracker, target_tracker as tt  # noqa: E402

CONFIG = {"target_id": "t", "depth_inset_fraction": .2}
IMAGE = np.zeros((720, 1280, 3), np.uint8)
BOX = (600, 300, 700, 500)
DEAD = {"status": "lost_latched", "target_id": "t", "navigation_ready": False}


def held(box):
    return {"status": "tracked", "target_id": "t", "bbox_xyxy_pixels": list(box), "navigation_ready": False}


def lost(reason="geometry_gate", status="lost"):
    return {"status": status, "reason": reason, "target_id": "t", "navigation_ready": False}


class Points:
    """FeatureTarget.observe() with the results a test wants, then a latch."""
    def __init__(self, box, results):
        self.box, self.results = box, list(results)

    def observe(self, image, stamp, now, quality_ok=True):
        track = self.results.pop(0) if self.results else DEAD
        return dict(track), (np.ones(image.shape[:2], bool) if track["status"] == "tracked" else None)


class Yolo:
    """The slot's reader. `late`: the answer to a picture is there one picture later, unless somebody waits for it."""
    def __init__(self):
        self.ready, self.coming, self.waits = [], [], 0

    def sees(self, stamp, *boxes):
        self.ready, self.coming = self.ready + self.coming, [{"stamp": stamp, "boxes": [[s, list(b), w] for s, b, w in boxes]}]

    def read(self, timeout=0.):
        if timeout:
            self.waits += 1
            self.ready, self.coming = self.ready + self.coming, []
        got, self.ready = self.ready[-1:], []
        return got[0] if got else None


class Walk:
    def __init__(self, monkeypatch, *scripts, answers=True):
        monkeypatch.setattr(rolling_tracker.RollingTracker, "gray", staticmethod(lambda image: image[..., 0]))
        self.scripts, self.made, self.yolo, self.n = list(scripts), [], Yolo(), 0

        def make(config, image, box):
            self.made.append(Points(box, self.scripts.pop(0) if self.scripts else []))
            return self.made[-1]
        self.tracker = tt.TargetTracker(CONFIG, IMAGE, BOX, None, self.yolo if answers else None, make)

    def picture(self, *boxes, answered=True):
        self.n += 1
        stamp = 10. + .2 * self.n
        if answered:
            self.yolo.sees(stamp, *boxes)
        else:
            self.yolo.ready, self.yolo.coming = self.yolo.ready + self.yolo.coming, []
        self.track, self.mask = self.tracker.observe(IMAGE, stamp, stamp)
        return self.track["status"]


def moved(box, dx=0, dy=0):
    return (box[0] + dx, box[1] + dy, box[2] + dx, box[3] + dy)


CHAIR = (.8, BOX, "chair")


def test_the_points_lose_it_and_yolo_still_sees_it_so_the_walk_goes_on(monkeypatch):
    walk = Walk(monkeypatch, [held(BOX)], [held(BOX), lost()])
    assert walk.picture(CHAIR) == walk.picture(CHAIR) == "tracked"
    now = moved(BOX, 25, 8)
    assert walk.picture((.7, now, "chair")) == "tracked"
    assert walk.track["source"] == "yolo" and tuple(walk.track["bbox_xyxy_pixels"]) == now and walk.yolo.waits == 1
    assert walk.mask[400, 675] and not walk.mask[400, 602] and walk.made[-1].box == now   # new points on the object of now


def test_nobody_waits_for_yolo_while_the_points_hold_it(monkeypatch):
    walk = Walk(monkeypatch, [held(BOX)] * 9, *[[held(BOX)] * 9] * 9)
    assert [walk.picture(CHAIR) for _ in range(5)] == ["tracked"] * 5 and walk.yolo.waits == 0


def test_every_answer_gives_the_points_a_new_start_in_the_picture_it_belongs_to(monkeypatch):
    better = (605, 305, 695, 500)
    walk = Walk(monkeypatch, [held(BOX)] * 3, [held(better)])
    walk.picture((.8, better, "chair"))
    walk.picture((.8, better, "chair"))
    assert walk.made[-1].box == better and walk.track["source"] == "points" and walk.track["yolo_age_s"] == pytest.approx(.2)


def test_two_chairs_side_by_side_the_other_one_is_never_taken(monkeypatch):
    other = moved(BOX, 110)
    walk = Walk(monkeypatch, [held(BOX)] * 2, *[[held(BOX)] * 9] * 9)
    for _ in range(4):   # YOLO has a box for the neighbour only
        assert walk.picture((.9, other, "chair")) == "tracked" and tuple(walk.track["bbox_xyxy_pixels"]) == BOX
        walk.made[-1].results = [held(BOX)] * 9
    assert not walk.tracker.words and len(walk.made) == 1


def test_points_lost_between_two_equal_chairs_is_not_guessed(monkeypatch):
    walk = Walk(monkeypatch, [held(BOX)], [held(BOX), lost()])
    walk.picture(CHAIR), walk.picture(CHAIR)
    assert walk.picture((.9, moved(BOX, -50), "chair"), (.9, moved(BOX, 55), "chair")) == "recovering" and walk.mask is None
    assert walk.picture((.9, moved(BOX, 5), "chair"), (.9, moved(BOX, 110), "chair")) == "tracked"   # clear again
    assert walk.track["bbox_xyxy_pixels"][0] == 605


def test_the_neighbour_is_not_taken_when_yolo_misses_the_object(monkeypatch):
    other = moved(BOX, 70)   # within the reach of one sway of the camera
    walk = Walk(monkeypatch, [held(BOX)], [held(BOX), lost()])
    both = CHAIR, (.9, other, "chair")
    walk.picture(*both), walk.picture(*both)
    assert walk.picture((.9, other, "chair")) == "recovering"
    assert walk.picture((.9, moved(other, -30), "chair")) == "recovering"
    assert walk.picture((.8, moved(BOX, -50), "chair"), (.9, moved(other, -50), "chair")) == "tracked"   # both moved alike
    assert walk.track["bbox_xyxy_pixels"][0] == 550


def test_a_thing_of_another_kind_or_size_at_the_place_is_not_the_object(monkeypatch):
    walk = Walk(monkeypatch, [held(BOX)], [held(BOX), lost()])
    walk.picture(CHAIR), walk.picture(CHAIR)
    assert walk.picture((.9, BOX, "person")) == "recovering"
    assert walk.picture((.9, (500, 100, 800, 700), "chair")) == "recovering"


def test_the_word_may_change_between_the_words_it_has_had(monkeypatch):
    walk = Walk(monkeypatch, [held(BOX)], [held(BOX), lost()])
    both = ((.6, BOX, "fire extinguisher"), (.5, moved(BOX, 1), "bottle"))
    walk.picture(*both), walk.picture(*both)
    assert walk.picture((.4, moved(BOX, 10), "bottle")) == "tracked"
    assert walk.track["yolo_words"] == ["bottle", "fire extinguisher"]


def test_not_seen_is_first_recovering_then_lost_and_never_latched(monkeypatch):
    walk = Walk(monkeypatch, [held(BOX)], [held(BOX)])
    walk.picture(CHAIR), walk.picture(CHAIR)
    states = [walk.picture() for _ in range(5)]
    assert states == ["recovering"] * 3 + ["lost"] * 2
    assert walk.track["reason"] == walk.track["first_loss_reason"] == "not_seen"
    assert classify_track(walk.track, "not_seen") == ("weak", "not_seen")   # stand and look again, not the end of the walk
    assert walk.picture((.6, moved(BOX, 20), "chair")) == "tracked"


def test_a_thing_yolo_has_no_box_for_follows_the_old_rules(monkeypatch):
    script = [held(BOX), lost("forward_flow_failed", "recovering"), lost("geometry_gate"), DEAD]
    walk, old = Walk(monkeypatch, script), Walk(monkeypatch, script, answers=False)
    for _ in range(4):
        assert walk.picture((.9, (0, 0, 90, 90), "desk")) == old.picture()
        assert {k: v for k, v in walk.track.items() if not k.startswith("yolo_")} == old.track
    assert walk.yolo.waits == 0


def test_a_missed_answer_or_an_answer_to_an_unknown_picture_changes_nothing(monkeypatch):
    walk = Walk(monkeypatch, [held(BOX)] * 4)
    walk.yolo.ready = [{"stamp": 3., "boxes": [[.9, list(BOX), "chair"]]}]
    assert [walk.picture(answered=False) for _ in range(3)] == ["tracked"] * 3 and not walk.tracker.words


def test_a_stale_picture_stays_a_fault(monkeypatch):
    walk = Walk(monkeypatch, [held(BOX)], [held(BOX), lost("stale_or_future")])
    walk.picture(CHAIR), walk.picture(CHAIR)
    walk.picture(CHAIR)
    assert walk.track["reason"] == "stale_or_future"


def test_the_answers_travel_through_the_slot_of_the_obstacle_watch():
    from ai_modules.navigation.latest_slot import LatestSlot
    slot = LatestSlot(65536)
    answers, stamp = tt.Answers(slot), time.monotonic()
    assert answers.read() is None
    slot.publish(tt.report(stamp, [(np.float32(.51), np.array(BOX, np.float32), "chair")]))
    got = answers.read()
    assert got == {"stamp": stamp, "boxes": [[.51, [600., 300., 700., 500.], "chair"]]} and answers.read() is None
    threading.Timer(.05, lambda: slot.publish(tt.report(stamp + 1, []))).start()
    assert answers.read(2.)["stamp"] == stamp + 1


def test_the_obstacle_watch_hands_every_box_to_the_tracker(monkeypatch):
    import struct
    from ai_modules.navigation import obstacle_stop as way
    from ai_modules.navigation.latest_slot import LatestSlot
    frames, seen, boxes, cancel = LatestSlot(1000), LatestSlot(65536), LatestSlot(65536), threading.Event()
    now = time.monotonic()
    header = json.dumps({"ok": True, "local_requested_monotonic_s": now}).encode()
    frames.publish(struct.pack("!I", len(header)) + header)

    class Eyes:
        def look(self, *_):
            return [(.7, BOX, "chair"), (.6, (0, 0, 5, 5), "lamp")], (1280, 720), lambda x, y: None
    thread = threading.Thread(target=way._watch, args=(Eyes(), frames, None, seen, cancel, 0, boxes))
    thread.start()
    got = tt.Answers(boxes).read(3.)
    cancel.set(), thread.join(3)
    assert got["stamp"] == now and [b[2] for b in got["boxes"]] == ["chair", "lamp"]


@pytest.mark.skipif(importlib.util.find_spec("cv2") is None, reason="real points need cv2")
def test_points_lost_in_real_pixels(monkeypatch):
    """The object turns into something with other pixels at the same place: points alone lose it, with YOLO's box it is followed on."""
    import cv2
    from ai_modules.vision import feature_target
    monkeypatch.setattr(feature_target, "cv2", cv2, raising=False)   # another test file may have left a stand-in there
    config = json.loads((ROOT / "assistant/config/approach.json").read_text())["tracker"]
    rng = np.random.default_rng(4)
    room = cv2.GaussianBlur(rng.integers(0, 255, (720, 1280, 3), np.uint8), (0, 0), 6)
    faces = [cv2.resize(rng.integers(0, 255, (20, 10, 3), np.uint8), (100, 200), interpolation=cv2.INTER_NEAREST) for _ in range(2)]

    def scene(n):
        image, x = room.copy(), 600 + 6 * n
        image[300:500, x:x + 100] = faces[n >= 4]
        return image, (x, 300, x + 100, 500)
    yolo, ends = Yolo(), []
    old = rolling_tracker.RollingTracker(config, *scene(0))
    new = tt.TargetTracker(config, *scene(0), None, yolo)
    for n in range(1, 10):
        image, box = scene(n)
        yolo.sees(.2 * n, (.8, box, "chair"))
        ends = [t.observe(image, .2 * n, .2 * n)[0] for t in (old, new)]
    assert ends[0]["status"] != "tracked" and ends[1]["status"] == "tracked" and rolling_tracker.iou(ends[1]["bbox_xyxy_pixels"], box) > .8


def test_the_album_keeps_every_picture_and_never_ends_a_walk(tmp_path, monkeypatch, capfd):
    import shutil
    from experiments.r1_object_grounding.p6_robot_local import runtime
    album = runtime.Album(tmp_path / "pictures")
    for n in range(10):
        album.add(n, 5. + n, b"jpeg%d" % n)
        time.sleep(.01)
    end = time.monotonic() + 3
    while len(list((tmp_path / "pictures").glob("*.jpg"))) < 10 and time.monotonic() < end:
        time.sleep(.02)
    assert (tmp_path / "pictures/seq00003_8.000.jpg").read_bytes() == b"jpeg3" and len(list((tmp_path / "pictures").iterdir())) == 10
    broken = runtime.Album(tmp_path / "no/such/folder")
    for n in range(40):
        broken.add(n, 1., b"x")   # a full queue is no error either
    full = shutil.disk_usage(tmp_path)._replace(free=int(1e9))
    monkeypatch.setattr(shutil, "disk_usage", lambda _: full)
    runtime.Album(tmp_path / "full").add(1, 1., b"x")
    time.sleep(.1)
    assert not list((tmp_path / "full").iterdir()) and "not kept" in capfd.readouterr().err


def test_three_chairs_in_a_row_missing_target_never_jumps_to_neighbour(monkeypatch):
    b = moved(BOX, 70)
    c = moved(BOX, 140)
    walk = Walk(monkeypatch, [held(BOX)], [held(BOX), lost()])
    all_three = CHAIR, (.9, b, "chair"), (.9, c, "chair")
    walk.picture(*all_three), walk.picture(*all_three)
    # Target A disappears; B and C stay unmoved -> must NOT jump onto B
    assert walk.picture((.9, b, "chair"), (.9, c, "chair")) == "recovering"
    # Unrelated lamp at shifted neighbour position also must NOT fool layout check
    assert walk.picture((.9, b, "chair"), (.9, moved(b, 70), "lamp")) == "recovering"
    # All three sway +70 px together -> genuine camera sway, recover A at 670
    assert walk.picture((.8, moved(BOX, 70), "chair"), (.9, moved(b, 70), "chair"), (.9, moved(c, 70), "chair")) == "tracked"
    assert walk.track["bbox_xyxy_pixels"][0] == 670


def test_frame_one_points_loss_still_learns_from_tight_yolo_box(monkeypatch):
    walk = Walk(monkeypatch, [lost()])
    assert walk.picture(CHAIR) == "tracked"
    assert walk.track["source"] == "yolo" and walk.track["yolo_words"] == ["chair"]


def test_heartbeat_touch_runs_while_waiting_for_yolo(monkeypatch):
    touches = []
    monkeypatch.setattr(rolling_tracker.RollingTracker, "gray", staticmethod(lambda image: image[..., 0]))
    scripts = [[held(BOX)], [held(BOX), lost()]]
    yolo = Yolo()
    tracker = tt.TargetTracker(CONFIG, IMAGE, BOX, None, yolo, lambda c, i, b: Points(b, scripts.pop(0) if scripts else []), touch=lambda: touches.append(1))
    yolo.sees(10.2, CHAIR)
    tracker.observe(IMAGE, 10.2, 10.2)
    yolo.sees(10.4, CHAIR)
    tracker.observe(IMAGE, 10.4, 10.4)
    yolo.sees(10.6, CHAIR)
    tracker.observe(IMAGE, 10.6, 10.6)
    assert len(touches) >= 1


@pytest.mark.skipif(importlib.util.find_spec("cv2") is None, reason="needs cv2")
def test_corrupt_jpeg_is_skipped_without_crashing_perception(tmp_path, monkeypatch):
    import struct, types
    import cv2
    from experiments.r1_object_grounding.p6_robot_local import runtime
    from ai_modules.vision import camera_frames, target_tracker as tt_mod
    from ai_modules.navigation import target_odom

    config = json.loads((ROOT / "assistant/config/approach.json").read_text())
    seed = tmp_path / "seed.jpg"
    ok, encoded = cv2.imencode(".jpg", np.full((720, 1280, 3), 120, np.uint8))
    assert ok
    seed.write_bytes(encoded.tobytes())

    now = time.monotonic()
    hdr = json.dumps({"ok": True, "sequence": 1, "local_requested_monotonic_s": now}).encode()
    bad_packet = struct.pack("!I", len(hdr)) + hdr + b"\xff\xd8not-a-valid-jpeg"
    calls = [0]

    def read(prev, timeout=0.):
        calls[0] += 1
        if calls[0] == 1:
            return 1, bad_packet
        cancel.set()
        return None

    events = []
    cancel, ready = threading.Event(), threading.Event()
    seeds = types.SimpleNamespace(read=lambda timeout=0.: (1, b"[100,100,200,200]"))
    monkeypatch.setattr(tt_mod, "TargetTracker", lambda *_: types.SimpleNamespace(observe=lambda *a: (held(BOX), np.ones((720, 1280), bool))))
    monkeypatch.setattr(camera_frames, "CameraFrames", lambda *_: types.SimpleNamespace(pose_only=lambda *_: {"status": "unavailable"}))
    monkeypatch.setattr(target_odom, "TargetOdom", lambda *_: types.SimpleNamespace(pinned=None, register=lambda *_: None))

    runtime.perception(config, types.SimpleNamespace(read=read), types.SimpleNamespace(read=lambda: None),
                       types.SimpleNamespace(publish=lambda b: events.append(json.loads(b))), cancel, seed, seeds, ready, "task",
                       heartbeat=types.SimpleNamespace(value=0.))
    assert len(events) == 1
    assert "error" not in events[0]
    assert events[0]["temporal"]["status"] == "corrupt_jpeg_skipped"
