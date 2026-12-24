"""Something in the way of a walk: what counts, when the robot stops, what it says, and that "đi tiếp đi" goes on. No robot, no network."""
import asyncio
import importlib
import json
import math
from pathlib import Path
import sys
import threading
import types

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "assistant/app"), str(ROOT / "assistant/runtime")]
from ai_modules.navigation import obstacle_stop as way  # noqa: E402
from ai_modules.navigation.rolling_approach import DWELL_S, RollingApproach  # noqa: E402

SIZE = (1280, 720)


def floor(x, y):
    """A camera without a lens: row 720 is 0.6 m away, row 360 the horizon, 1 m is 500 px wide."""
    return None if y <= 370 else (.6 * 360 / (y - 360), (640 - x) / 500)


def thing(near, left=.15, right=-.15, word="box", score=.8, cut=False):
    return {"word": word, "score": score, "near": near, "left": left, "right": right, "cut": cut}


def corridor(target=3., pictures=()):
    c = way.Corridor()
    c.move(0., 0., 0.)
    c.aim(0., (target, 0., 0.))
    for i, things in enumerate(pictures):
        c.move(.2 * (i + 1), 0., 0.)
        c.see(.2 * (i + 1), things, .2 * (i + 1))
    return c


# ---- what one picture says ----
def test_the_empty_dark_floor_is_not_a_table_and_a_wide_thing_without_a_foot_is_the_floor():
    floor_boxes = [(.74, (50, 340, 1250, 720), "desk"), (.68, (20, 330, 1270, 720), "podium")]   # seen on 2026-12-24, and in a drawn picture
    assert way.things_on_floor(floor_boxes, SIZE, floor) == []


def test_things_on_walls_flat_things_and_weak_words_do_not_count():
    found = [(.9, (600, 300, 700, 600), word) for word in ("mirror", "rug", "door", "electric cable")] + [(.2, (600, 300, 700, 600), "chair")]
    assert way.things_on_floor(found, SIZE, floor) == []


def test_one_thing_with_two_words_counts_once_and_a_person_wins():
    found = [(.8, (600, 100, 700, 600), "chair"), (.5, (602, 102, 698, 600), "person"), (.7, (601, 100, 700, 601), "stool")]
    assert [t["word"] for t in way.things_on_floor(found, SIZE, floor)] == ["person"]


def test_a_thing_on_a_table_is_not_on_the_floor():
    found = [(.9, (400, 300, 900, 700), "desk"), (.9, (600, 280, 700, 420), "bottle"), (.9, (950, 400, 1000, 600), "bottle")]
    assert [t["word"] for t in way.things_on_floor(found, SIZE, floor)] == ["desk", "bottle"]


def test_a_foot_below_the_picture_is_marked():
    (t,) = way.things_on_floor([(.9, (560, 200, 720, 719), "chair")], SIZE, floor)
    assert t["cut"] and t["near"] < .61


# ---- the corridor ----
def test_two_pictures_in_a_row_are_needed():
    assert corridor(pictures=[[thing(.5)]]).blocked(.4) is None
    assert corridor(pictures=[[thing(.5)], []]).blocked(.4) is None
    assert corridor(pictures=[[thing(.5)], [], [thing(.5)]]).blocked(.4) is None
    assert corridor(pictures=[[thing(.5)], [thing(.51)]]).blocked(.4)["word"] == "box"


def test_farther_than_the_stop_needs_is_no_reason_to_stop():
    for speed in (.1, .2, .3, .4):
        limit = way.trigger_m(speed)
        assert .29 <= limit - way.FRONT_M <= .46   # never the 0.70 m that was too early
        near, far = ([[thing(limit + d)]] * 2 for d in (-.01, .02))
        assert corridor(pictures=near).blocked(speed) and corridor(pictures=far).blocked(speed) is None
    assert way.trigger_m(.2) < way.trigger_m(.3) < way.trigger_m(.4)


def test_beside_the_way_is_not_in_the_way():
    for left, right in ((.8, .36), (-.36, -.8)):
        assert corridor(pictures=[[thing(.5, left, right)]] * 3).ahead() is None
    assert corridor(pictures=[[thing(.5, .6, .25)]] * 3).ahead()


def test_the_way_leads_to_the_target_not_straight_ahead():
    c = corridor(pictures=[[thing(1., .15, -.15)]] * 2)
    assert c.ahead()
    c.aim(.4, (2., 2., 0.))
    assert c.ahead() is None


def test_the_target_and_what_is_next_to_it_are_not_in_the_way():
    # the walk ends 1 m before the target: a thing that then is still 0.3 m from the body never stops it
    for near in (2., 1.8, 1.45):
        assert corridor(2., [[thing(near)]] * 3).ahead() is None
    assert corridor(2., [[thing(1.3)]] * 3).ahead()
    assert corridor(1.9, [[thing(1., word="desk")]] * 3).ahead() is None   # the table that carries it
    assert corridor(3., [[thing(1., word="desk")]] * 3).ahead()


def test_a_low_thing_below_the_picture_is_remembered_and_carried_on_with_the_motion():
    c = corridor(pictures=[[thing(1.2)], [thing(1.2)]])
    for i in range(1, 41):   # 2 s with 0.3 m/s, nothing more is seen of it once it is nearer than 0.7 m
        now = .4 + .05 * i
        c.move(now, .3, 0.)
        ahead = 1.2 - .3 * .05 * i
        if i % 4 == 0:
            c.see(now, [thing(ahead)] if ahead > .72 else [], now)
    assert c.ahead()["distance_m"] == pytest.approx(.6, abs=.02)
    c.move(2.6, .3, 0.)
    c.move(2.8, .3, 0.)
    assert c.blocked(.3)


def test_what_was_taken_away_is_forgotten_and_a_person_who_left_too():
    assert corridor(pictures=[[thing(1.)]] * 2 + [[]] * way.MISSES).ahead() is None
    assert corridor(pictures=[[thing(1.)]] * 2 + [[]] * (way.MISSES - 1)).ahead()
    assert corridor(pictures=[[thing(.5, word="person", cut=True)]] * 2 + [[]] * way.MISSES).ahead() is None
    assert corridor(pictures=[[thing(.5)]] * 2 + [[]] * way.MISSES).ahead()   # at the feet: out of the picture, still there


def test_old_and_unordered_pictures_change_nothing():
    c = corridor()
    c.move(5., 0., 0.)
    c.see(4., [thing(.5)], 5.)
    assert c.things == []
    c.see(4.9, [thing(.5)], 5.)
    c.see(4.8, [thing(.5)], 5.)
    assert c.things[0]["hits"] == 1


# ---- the planner ----
CONFIG = {"max_v_mps": .4, "max_accel_mps2": .3, "max_total_commanded_m": 3., "max_duration_s": 95.}


class Walk:
    """The planner with an owner that takes every command at once, a target 2.5 m ahead and a thing at `at`."""

    def __init__(self, blocks):
        self.p, self.blocks, self.now, self.ack, self.x, self.sent = RollingApproach(CONFIG, {"standoff_m": 1.}), blocks, 0., None, 0., []

    def step(self, tracked=True):
        self.now += .05
        event = None
        if round(self.now / .05) % 3 == 0:
            stamp = self.now - .04
            event = {"capture": {"ok": True}, "local_requested_monotonic_s": stamp,
                     "tracker": {"status": "tracked", "target_id": "a"} if tracked else {"status": "lost", "reason": "geometry_gate"},
                     "temporal": {"status": "single_frame_estimate", "measurement_mode": "single_frame", "samples": 1, "range_m": 2.5 - self.x},
                     "body_frame_proposal": {"status": "diagnostic_proposal", "frame": "pelvis_link", "estimated_point_body_m": [2.5 - self.x, 0., 0.]}}
        self.p.blocked = self.blocks(self)
        s = self.p.update(event, self.now, camera_capture_s=self.now - .04, worker_progress_s=self.now, ack=self.ack)
        v = s["proposal"]["vx_mps"]
        if s["send"] and (self.ack is not None or s["state"] == "APPROACH"):   # the owner is opened for the first leg
            self.ack = {"vx_mps": v, "wz_radps": s["proposal"]["wz_radps"], "received_monotonic_s": self.now + .001}
            self.sent.append((self.now, v))
        self.now += .001
        self.x += .05 * v
        return s

    def end(self, limit=60., **kw):
        while self.now < limit:
            s = self.step(**kw)
            if s["state"] in ("DONE", "ABORTED"):
                return s
        raise AssertionError("no end")


BOX = {"word": "box", "score": .8, "distance_m": .5}


def test_a_stop_is_zero_at_once_and_ends_the_round_after_the_robot_stands():
    walk = Walk(lambda w: BOX if w.x > .4 else None)
    end = walk.end()
    assert (end["state"], end["reason"], end["obstacle"]) == ("ABORTED", "obstacle_ahead", BOX)
    first = next(t for t, v in walk.sent if t > 2. and v == 0. and walk.x > .4)
    assert all(v == 0. for t, v in walk.sent if t >= first) and end["stop_reason"] == "obstacle_ahead"
    assert walk.now - first >= DWELL_S


def test_a_blocked_way_keeps_the_walk_from_beginning():
    walk = Walk(lambda w: BOX)
    end = walk.end()
    assert end["reason"] == "obstacle_ahead" and end["obstacle"] == BOX and not any(v for _, v in walk.sent)


def test_without_an_obstacle_the_walk_is_the_same_as_before():
    walk = Walk(lambda w: None)
    end = walk.end()
    assert end["reason"] == "estimated_visual_goal" and end["obstacle"] is None


def test_a_hidden_target_behind_an_obstacle_is_no_lost_target():
    walk = Walk(lambda w: None)
    while walk.p.phase == "LOOK":
        walk.step()
    walk.blocks = lambda w: BOX if w.p.phase != "ADVANCE" else None
    assert walk.end(tracked=False)["reason"] == "obstacle_ahead"
    walk = Walk(lambda w: None)
    assert walk.end(tracked=False)["reason"].startswith("target_lost")


# ---- the guard ----
def test_the_guard_never_ends_a_walk():
    guard = object.__new__(way.Guard)
    guard.seen, guard.last, guard.corridor, guard.report, guard.failed = None, 0, way.Corridor(), None, False
    planner = types.SimpleNamespace(held_vx=.2, held_wz=0., vx=.2, measurement=None)
    assert guard.check(planner, 1.) is None and guard.failed and guard.check(planner, 1.05) is None


def test_peek_leaves_the_event_of_the_tracker_alone():
    from ai_modules.navigation.latest_slot import LatestSlot
    slot = LatestSlot(100)
    slot.publish(b"one")
    assert way.peek(slot, 0) == (1, b"one") and way.peek(slot, 1) is None and slot.changed.is_set()


def test_without_the_yolo_process_the_watch_ends_quietly(capfd):
    def camera(config):
        raise FileNotFoundError("yolo.sock")
    way.watch({}, None, None, None, threading.Event(), camera=camera)
    assert "obstacle watch off" in capfd.readouterr().err


# ---- the words ----
def test_the_sentences_name_what_is_sure_and_never_repeat_the_last_one():
    from r1_assistant import way_lines
    last, person, thing = None, (way_lines.PERSON, way_lines.PERSON_AGAIN), (way_lines.THING, way_lines.THING_AGAIN)
    way_lines._asked.clear()
    for n in range(60):
        for obstacle, first, lines in (({"word": "person", "score": .5}, not n, person), ({"word": "podium", "score": .97}, not n, thing),
                                       (None, False, thing), ({"word": "chair", "score": .4}, False, thing)):
            text, lines = way_lines.sentence(obstacle), lines[not first]   # a second stop within a minute knows of the first
            assert text in lines and text != last
            last = text
        assert "cái ghế" in way_lines.sentence({"word": "chair", "score": .9})
        assert "quả bóng" in way_lines.sentence({"word": "sports ball", "score": .96})   # 2026-12-24: "có vật gì nằm ngay lối đi"
        text = way_lines.sentence({"word": "desk", "score": .9})
        assert "cái bàn" in text and "dời" not in text and "lấy" not in text
    everything = (*way_lines.PREPARED, *way_lines.NAMED, *way_lines.FIXED)
    assert not any(mark in line for line in everything for mark in "–—;")


def test_after_a_minute_it_asks_like_the_first_time(monkeypatch):
    from r1_assistant import way_lines
    way_lines._asked.clear()
    now = [1000.]
    monkeypatch.setattr(way_lines.time, "monotonic", lambda: now[0])
    assert way_lines.sentence(None) in way_lines.THING
    assert way_lines.sentence({"word": "person"}) in way_lines.PERSON   # another reason
    now[0] += 59
    assert way_lines.sentence(None) in way_lines.THING_AGAIN
    now[0] += 61
    assert way_lines.sentence(None) in way_lines.THING


def test_every_name_belongs_to_a_word_that_can_stop_the_robot():
    from r1_assistant import way_lines
    named = {*way_lines.NAMES, *way_lines.FIXED_NAMES}
    assert not named & way.NOT_IN_THE_WAY and way.SURFACES <= named
    assert not {"dog", "cat", "shoes", "helmet", "podium", "mouse", "robot"} & named   # often wrong, a toy, or worn by somebody
    classes = Path.home() / "workspace/hb-assets/models/yoloe26m/yoloe.classes.json"
    if classes.is_file():
        assert named <= set(json.loads(classes.read_text()))


# ---- the order around it ----
def robot(states):
    """The assistant's own approach loop; the rounds are given."""
    from r1_assistant import backends
    r = object.__new__(backends.RobotBackends)
    path = ROOT / "assistant/config/approach.json"
    config = json.loads(path.read_text())
    config["execute"] = True
    r.config = {"mode": "execute", "approach_config": "", "poll_s": 0., "search": {"approach_search": True, "relocate_rounds": 2}}
    r.approach, r.loaded, r.searched = None, None, []
    r._agent = lambda method, timeout_s=2, **params: {"body_heading_deg": 40., "moved_since": {"turned_deg": 0.}}

    def face(task, cancel, progress):
        r.searched.append(task.get("known_target"))
        return {"status": "found", "action": {"look": {"n": len(r.searched)}}}
    r._face = face
    feed = iter(states)

    class Manager:
        def __init__(self, config, admit):
            self.cancel = threading.Event()

        def submit(self, payload):
            return 202, {}

        def snapshot(self):
            return next(feed)
    module = types.SimpleNamespace(validate_config=lambda config: None, Manager=Manager, owner_permits=lambda: None)
    return r, config, module


STOPPED = {"stop_acknowledged": True, "release_acknowledged": True}


def test_it_asks_at_the_moment_of_the_stop_and_the_next_order_walks_to_the_same_object(monkeypatch, tmp_path):
    person = {"word": "person", "score": .6}
    walking = {"active": True, "state": "APPROACH", "stop_reason": None}
    stopping = {"active": True, "state": "WAITING", "stop_reason": "obstacle_ahead", "obstacle": person}
    ended = {"active": False, "state": "STOPPED", "reason": "obstacle_ahead", "obstacle": person, "stop": STOPPED, "motion_requests_sent": 9,
             "last_look": {"stamp": 1., "point": [2., 0., -.4]}}
    r, config, module = robot([walking, stopping, stopping, ended, walking, ended])
    monkeypatch.setitem(sys.modules, "runtime", module)
    path = tmp_path / "approach.json"
    path.write_text(json.dumps(config))
    r.config["approach_config"] = str(path)
    said = []
    task = {"action": "approach", "query": "cái bình cứu hỏa"}
    result = r._approach(task, threading.Event(), lambda s: said.append((s.get("stop_reason"), s["say"]["answer"])) if "say" in s else None)
    assert result["status"] == "blocked" and said == [("obstacle_ahead", result["answer"])]
    assert r.searched == [None]                                      # it does not look around again by itself
    r._approach(task, threading.Event(), lambda s: None)
    known = r.searched[1]                                            # the very same object, without a search
    assert known["heading_deg"] == 40. and known["elevation_deg"] == pytest.approx(math.degrees(math.atan2(-.8205, 1.9725)))
    assert len(r.searched) == 2


def test_another_object_is_searched_for(monkeypatch):
    r, _, module = robot([])
    r._remember_way({"query": "cái ghế"}, {"last_look": {"stamp": 1., "point": [2., 0., 0.]}})
    assert r._known_target({"query": "cái bàn"}) is None
    r._remember_way({"query": "cái ghế"}, {})
    assert r.known is None


# ---- "đi tiếp đi" ----
GO_ON = ("đi tiếp đi", "Đi tiếp đi bạn.", "Rồi đó, đi tiếp nha.", "mình tránh rồi đó", "dời ra rồi, đi đi", "xong rồi, đi tiếp đi", "tiếp tục đi", "mình lấy ra rồi nè",
         "hết vướng rồi", "đi được rồi đó")
NOT_YET = ("ừ", "ok", "được", "để mình dời", "chưa xong", "đợi chút", "đừng đi tiếp", "thôi dừng lại", "kể tiếp đi", "tiếp tục kể chuyện đi", "bạn đi tiếp được không vậy, sao thế",
           "chào bạn", "đi tới cái ghế", "quay trái đi", "")


def consent():
    pytest.importorskip("loguru")
    sys.path.insert(0, str(ROOT / "voice"))
    from hb_voice.camera_consent import CameraConsent
    return CameraConsent(local_turns=True, wait_s=.01)


def run_tool(c, tool, query, result):
    calls = []

    async def handler(params):
        calls.append(dict(params.arguments))
        await params.result_callback(result)

    async def back(value, **kw):
        calls.append(value)
    asyncio.run(c._gated(handler, tool=tool)(types.SimpleNamespace(arguments={"query": query}, result_callback=back)))
    return calls


def test_go_on_walks_to_the_same_thing_and_only_after_a_blocked_walk():
    for text in GO_ON:
        c = consent()
        c.open_turn()
        assert c.expected(text) is None, text
        c.observe("đi tới bình cứu hỏa", "1")
        run_tool(c, "approach_object", "bình cứu hỏa", {"status": "blocked", "answer": "x"})
        c.open_turn()
        assert c.expected(text) == ("approach_object", {"query": "bình cứu hỏa"}), text
        c.observe(text, "2")
        calls = run_tool(c, "approach_object", "chỗ cũ", {"status": "estimated_goal"})   # the model names it otherwise
        assert calls[0]["query"] == "bình cứu hỏa" and calls[0]["clear_order"] is True
        c.open_turn()
        assert c.expected(text) is None, text   # one permission is one walk


def test_what_is_no_go_on():
    for text in NOT_YET:
        c = consent()
        c.open_turn()
        c.observe("đi tới bình cứu hỏa", "1")
        run_tool(c, "approach_object", "bình cứu hỏa", {"status": "blocked", "answer": "x"})
        c.open_turn()
        assert c.expected(text) is None, text


def test_a_refusal_and_time_end_it():
    c = consent()
    c.open_turn()
    c.observe("đi tới bình cứu hỏa", "1")
    run_tool(c, "approach_object", "bình cứu hỏa", {"status": "blocked", "answer": "x"})
    c._way = (*c._way[:2], c._way[2] - 61)
    assert c.expected("đi tiếp đi") is None
