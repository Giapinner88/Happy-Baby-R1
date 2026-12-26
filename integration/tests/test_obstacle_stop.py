"""Something in the way of a walk: what counts, when the robot stops, what it says, and that "đi tiếp đi" goes on. No robot, no network."""
import asyncio
import importlib.util
import json
import math
from pathlib import Path
import struct
import sys
import threading
import time
import types

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "assistant/app"), str(ROOT / "assistant/runtime"), str(ROOT / "voice")]
from ai_modules.navigation import obstacle_stop as way  # noqa: E402
from hb_voice import sayings  # noqa: E402
from ai_modules.navigation.rolling_approach import DWELL_S, RollingApproach  # noqa: E402

SIZE = (1280, 720)


@pytest.fixture(autouse=True)
def cut_surfaces_count(monkeypatch):
    """The rule for furniture without its foot in the picture is off for now (IGNORE_CUT_SURFACES). It is tested as it is when on."""
    monkeypatch.setattr(way, "IGNORE_CUT_SURFACES", False)


def test_cut_off_furniture_is_passed_over_while_the_switch_is_on(monkeypatch):
    seen = [(.8, (300, 240, 900, 719), "desk")], SIZE, floor
    assert [t["word"] for t in way.things_on_floor(*seen)] == ["desk"]
    monkeypatch.setattr(way, "IGNORE_CUT_SURFACES", True)
    assert way.things_on_floor(*seen) == []
    assert [t["word"] for t in way.things_on_floor([(.8, (300, 240, 900, 719), "person")], SIZE, floor)] == ["person"]   # people always count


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


def test_the_bare_floor_goes_from_one_side_of_the_picture_to_the_other():
    """As it was called in the trials: "desk" up to 0.86, "bed" up to 0.77. A real desk 0.4 m away fills 0.55 of the width."""
    extinguisher = (.7, (610, 380, 670, 504), "fire extinguisher")   # it stands on the floor, and so "on" that desk
    for score, word in ((.86, "desk"), (.77, "bed"), (.56, "dining table")):
        for box in ((0, 330, 1279, 720), (2, 130, 1254, 720)):
            seen = way.things_on_floor([(score, box, word), extinguisher], SIZE, floor)
            assert [t["word"] for t in seen] == ["fire extinguisher"]
    for box, word in (((300, 240, 1010, 720), "desk"), ((100, 380, 1260, 720), "desk"), ((0, 380, 1200, 720), "desk"), ((1, 170, 1279, 720), "couch"), ((74, 137, 1280, 720), "bed"), ((50, 137, 1280, 720), "desk"),
                      ((568, 259, 1079, 720), "bench")):   # a desk 0.1 m before the body in the dark, and a cabinet
        assert [t["word"] for t in way.things_on_floor([(.8, box, word)], SIZE, floor)] == [word]


def test_the_floor_does_not_hide_the_sofa_in_front_of_it():
    seen = way.things_on_floor([(.8, (0, 180, 1279, 720), "bed"), (.7, (60, 175, 1270, 720), "couch")], SIZE, floor)
    assert [t["word"] for t in seen] == ["couch"]


def test_a_desk_without_a_foot_stops_the_walk_also_when_its_target_is_measured_far_behind_it():
    """The floor range of a laptop on a desk is 2.9 times too long: 4.2 m for 1.46 m. The robot pushed against the desk."""
    c = way.Corridor()
    laptop, desk = (.8, (600, 300, 680, 412), "laptop"), (.6, (280, 240, 990, 720), "desk")
    for i in range(1, 4):
        c.move(.2 * i, 0., 0.)
        c.aim(.2 * i, (4.2, 0., -.6))
        c.see(.2 * i, way.things_on_floor([desk, laptop], SIZE, floor), .2 * i)
    blocked, furniture = c.near(0.)
    assert blocked["word"] == "desk" and furniture is None


@pytest.mark.parametrize("believed", [(.95, 0., .2), (1.6, 0., .2), (3., .1, -.6), (4.2, 0., -.6)])
def test_the_cabinet_of_a_television_stops_the_walk_wherever_the_television_is_believed(believed):
    """Live walk of 2026-12-24, 17:20: the cabinet was a "desk" of 0.74 without a foot, and the television stood too near its front edge to
    count as standing on it. Nothing stopped the robot. Boxes of a drawn picture of that room."""
    television, cabinet = (.86, (346, 36, 1152, 634), "tv"), (.74, (54, 389, 1224, 720), "desk")
    c = way.Corridor()
    for i in range(1, 4):
        c.move(.2 * i, 0., 0.)
        c.aim(.2 * i, believed)
        c.see(.2 * i, way.things_on_floor([television, cabinet], SIZE, floor), .2 * i)
    blocked, furniture = c.near(0.)
    if believed[0] > 1.:                                          # nearer than that the robot takes no step at all
        assert (furniture or blocked)["word"] == "desk" and bool(furniture) == (believed[0] < 2.)


# ---- furniture at an angle (2026-12-24: stopped 0.6 m too early for the corner of a desk that stood beside the way) ----
TURNED = (.8, (0, 200, 700, 720 - 120), "desk")   # its foot is read 0.90 m ahead, its sides 1.17 m left and 0.12 m right of the middle


def strip(*found):
    asked = []

    def again(x0, x1):
        asked.append((x0, x1))
        return list(found)
    again.asked = asked
    return again


def test_the_narrow_end_of_a_cabinet_at_the_feet_is_found_in_the_middle_of_the_picture():
    whole = [(.53, (3, 266, 1272, 718), "desk"), (.27, (624, 260, 1106, 718), "bench")]     # as drawn on 2026-12-24: the floor, and the cabinet
    end = (.75, (624, 255, 958, 719), "podium")
    assert way.things_on_floor(whole, SIZE, floor, strip(end)) == []                       # a walk to an object looks as before
    seen, = way.things_on_floor(whole, SIZE, floor, strip((.9, (700, 200, 760, 719), "lamp"), end), True)
    assert seen["word"] == "podium" and seen["cut"] and seen["table"] and seen["wide"]
    c = corridor(1.5, [[seen]] * 2)
    assert (c.near(0.)[0] or c.near(0.)[1])["word"] == "podium"                              # the walk does not begin
    for other in ((.75, (322, 255, 958, 719), "podium"), (.49, end[1], "podium"), (.75, (624, 255, 958, 500), "podium"), (.75, end[1], "rug")):
        assert way.things_on_floor(whole, SIZE, floor, strip(other), True) == []             # the floor, too weak, its foot is seen, flat
    again = strip(end)
    assert [t["word"] for t in way.things_on_floor([(.8, (200, 200, 1000, 719), "desk")], SIZE, floor, again, True)] == ["desk"] and not again.asked


def test_a_desk_at_an_angle_becomes_a_part_in_the_way_and_a_part_beside_it():
    again = strip((.7, (440, 200, 700, 520), "podium"), (.9, (440, 200, 700, 470), "laptop"))
    inside, beside = way.things_on_floor([TURNED], SIZE, floor, again)
    x0, x1 = again.asked[0]
    assert abs(x0 - 440) < 3 and abs(x1 - 840) < 3   # 0.40 m to both sides
    assert abs(inside["near"] - (1.35 - way.WIDE_SHORT_M)) < .01 and inside["left"] == way.STRIP_M and "beside" not in inside
    assert abs(beside["near"] - .75) < .01 and beside["right"] == way.STRIP_M and abs(beside["left"] - 1.17 * .75 / .9) < .01 and beside["beside"]


def test_only_a_clear_second_look_moves_a_desk_away():
    for found in ((), ((.2, (440, 200, 700, 470), "desk"),), ((.9, (700, 100, 840, 470), "desk"),), ((.9, (440, 200, 700, 719), "desk"),)):
        only, = way.things_on_floor([TURNED], SIZE, floor, strip(*found))   # nothing, too weak, somewhere else, without its foot
        assert only["unsure"] and abs(only["near"] - .75) < .01
    only, = way.things_on_floor([TURNED], SIZE, floor, strip((.7, (440, 200, 700, 600), "desk")))   # as near in the way as beside it
    assert "unsure" not in only and abs(only["near"] - .75) < .01
    for box, word in (((560, 200, 700, 600), "desk"), ((440, 200, 700, 600), "box"), ((0, 200, 700, 470), "desk")):   # narrow, no furniture, still far away
        again = strip()
        assert len(way.things_on_floor([(.8, box, word)], SIZE, floor, again)) == 1 and not again.asked


def test_the_part_in_the_way_stops_the_robot_and_the_part_beside_it_only_slows_it_down():
    desk_ = lambda *a: dict(thing(*a, "desk"), wide=True)
    parts = [desk_(1.1, .4, -.1), dict(desk_(.6, 1.3, .4), beside=True)]
    c = corridor(3., [parts] * 3)
    assert c.near(.4)[0] is None and c.careful() and c.ahead()["distance_m"] == 1.1
    c = corridor(3., [[desk_(.5, .4, -.1)]] * 3)
    assert c.near(.4)[0]["word"] == "desk"
    assert not corridor(3., [[desk_(1.5, .4, -.1)]] * 3).careful() and not corridor(3., [[desk_(.8, 1.4, .7)]] * 3).careful()


def test_furniture_near_by_does_not_go_away_when_its_foot_leaves_the_picture():
    inside, beside = dict(thing(1., .4, 0., "bed"), wide=True), dict(thing(.6, 1.9, .4, "bed"), wide=True, beside=True)
    c = corridor(3., [[inside, beside]] * 3)   # as a cabinet at 45 degrees on 2026-12-24, which the robot then touched
    cut = dict(thing(.45, 1.9, .02, "bed", cut=True), wide=True, table=True)
    for i in range(17):
        now = .8 + .2 * i
        c.move(now, .2, 0.)
        c.see(now, [cut] if i < 5 else [], now)
    assert c.near(.2)[0]["word"] == "bed"
    far = dict(inside, near=1.8)
    c = corridor(3., [[far]] * 3)
    for i in range(way.MISSES):   # seen well and no longer there
        c.see(.8 + .2 * i, [], .8 + .2 * i)
    assert c.ahead() is None


def test_wide_things_are_taken_nearer_than_their_foot_is_read():
    read = lambda box, word: way.things_on_floor([(.8, box, word)], SIZE, floor)[0]["near"]
    assert abs(read((200, 200, 900, 600), "couch") - .75) < .01 and abs(read((200, 200, 900, 600), "chair") - .75) < .01   # a sofa was a "chair"
    assert abs(read((560, 200, 720, 600), "chair") - .9) < .01 and abs(read((200, 200, 900, 600), "person") - .9) < .01

def test_one_unsure_picture_keeps_the_measured_place_and_two_are_believed():
    near = dict(thing(.95, .9, -.1, "desk"), unsure=True)
    c = corridor(3., [[thing(1.2, .4, -.1, "desk")]] * 3)
    c.see(.8, [near], .8)
    assert c.ahead()["distance_m"] == 1.2 and c.ahead()["unsure"]
    c.see(1., [near], 1.)
    assert c.ahead()["distance_m"] < 1.1


# ---- the desk that carries the target (2026-12-24: the robot pushed against it) ----
def desk(near, target=2., up=.2, word="desk", left=.9, right=-.9, more=(), **kw):
    c = way.Corridor()
    c.move(0., 0., 0.)
    c.aim(0., (target, 0., up))
    for i in (1, 2, 3):
        c.move(.2 * i, 0., 0.)
        c.see(.2 * i, [dict(thing(near, left, right, word), **kw), *more], .2 * i)
    return c


def test_the_desk_of_the_target_ends_the_walk_and_is_no_obstacle():
    for word in ("desk", "podium", "bench", "cabinet"):
        blocked, table = desk(.5, word=word).near(.4)
        assert blocked is None and table["word"] == word
    assert desk(.9).near(.4) == (None, None) and desk(.6).near(0.)[1]


def test_what_does_not_carry_the_target_stays_an_obstacle():
    assert desk(.5, up=-.43).near(.4)[0]["word"] == "desk"            # the target stands on the floor behind it
    assert desk(.55, target=1.14, up=-.43).near(.4)[1]                 # or right at it
    assert desk(.5, target=2.8).near(.4)[0]                           # too far behind its edge
    assert desk(1.5, target=2.4, more=[thing(.5, word="chair")]).near(.4)[0]["word"] == "chair"
    blocked, table = desk(.5, target=2.2, more=[thing(1.6, .9, -.9, "desk")]).near(.4)   # a low table before the desk
    assert blocked["word"] == "desk" and table is None


def test_a_desk_without_its_foot_in_the_picture_counts_whatever_stands_on_it():
    seen = lambda score, x: way.things_on_floor([(score, (500, 380, 1100, 719), "desk"), (.9, (x - 40, 380, x + 40, 470), "laptop")], SIZE, floor)
    for score, x, counts in ((.8, 900, True), (.6, 640, True), (.6, 900, True), (.45, 900, True), (.3, 640, False)):
        assert bool(corridor(1.5, [[t for t in seen(score, x) if t["word"] == "desk"]] * 3).near(0.)[1]) is counts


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


def test_a_person_who_steps_nearer_than_the_picture_shows_is_near_and_a_robot_that_goes_on_keeps_the_place():
    man = lambda near, **kw: thing(near, word="person", **kw)
    below = man(.59, cut=True)
    for word, near in (("person", .59), ("box", .9)):                          # a box does not walk: its foot is only badly seen
        c = corridor(pictures=[[thing(.9, word=word)]] * 2 + [[dict(below, word=word)]] * 2)
        assert c.ahead()["distance_m"] == pytest.approx(near) and len(c.things) == 1
    c = corridor(pictures=[[man(.9)]] * 2 + [[below], [man(.9)], [below], [man(.9)]])   # one picture each time
    assert c.ahead()["distance_m"] == pytest.approx(.9)
    c = corridor(pictures=[[man(.9)]] * 2 + [[below]] * 2 + [[man(1.1)]] * 5)           # and back again
    assert c.ahead()["distance_m"] > 1.05
    c = corridor(pictures=[[man(1.2)]] * 2)
    for i in range(1, 47):                                                     # 0.3 m/s to somebody who stands still
        now, ahead = .4 + .05 * i, 1.2 - .3 * .05 * i
        c.move(now, .3, 0.)
        if i % 4 == 0:
            c.see(now, [man(ahead) if ahead > .59 else below], now)
    assert c.ahead()["distance_m"] == pytest.approx(1.2 - .3 * 2.3, abs=.02)   # not where the picture ends


def test_a_person_who_fills_the_picture_is_not_the_floor():
    for box in ((150, 0, 1130, 720), (0, 0, 1279, 720)):
        (t,) = way.things_on_floor([(.8, box, "person")], SIZE, floor)
        assert t["word"] == "person" and t["cut"]
        assert way.things_on_floor([(.8, box, "speaker")], SIZE, floor) == []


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

    def __init__(self, blocks, desk=lambda w: None, target=2.5, unseen_s=0.):
        self.desk, self.target, self.unseen_s, self.lost, self.stops = desk, target, unseen_s, None, set()
        self.p, self.blocks, self.now, self.ack, self.x, self.sent = RollingApproach(CONFIG, {"standoff_m": 1.}), blocks, 0., None, 0., []

    def step(self, tracked=True):
        self.now += .05
        event = None
        if round(self.now / .05) % 3 == 0:
            stamp = self.now - .04
            event = {"capture": {"ok": True}, "local_requested_monotonic_s": stamp,
                     "tracker": {"status": "tracked", "target_id": "a"} if tracked else {"status": "lost", "reason": "geometry_gate"},
                     "temporal": {"status": "single_frame_estimate", "measurement_mode": "single_frame", "samples": 1, "range_m": self.target - self.x},
                     "body_frame_proposal": {"status": "diagnostic_proposal", "frame": "pelvis_link", "estimated_point_body_m": [self.target - self.x, 0., 0.]}}
        if self.lost and self.x > self.lost[0]:
            self.lost, self.unseen_s = None, self.now + self.lost[1]
        self.p.blocked, self.p.furniture, self.p.unseen = self.blocks(self), self.desk(self), self.now < self.unseen_s
        s = self.p.update(event, self.now, camera_capture_s=self.now - .04, worker_progress_s=self.now, ack=self.ack)
        v = s["proposal"]["vx_mps"]
        if s["send"] and (self.ack is not None or s["state"] == "APPROACH"):   # the owner is opened for the first leg
            self.ack = {"vx_mps": v, "wz_radps": s["proposal"]["wz_radps"], "received_monotonic_s": self.now + .001}
            self.sent.append((self.now, v))
        self.now += .001
        self.x += .05 * v
        self.stops.add(s["stop_reason"])
        return s

    def end(self, limit=60., **kw):
        while self.now < limit:
            s = self.step(**kw)
            if s["state"] in ("DONE", "ABORTED"):
                return s
        raise AssertionError("no end")


BOX = {"word": "box", "score": .8, "distance_m": .5}
DESK = {"word": "desk", "score": .8, "distance_m": .5}


def test_the_walk_ends_at_the_desk_as_an_arrival_only_when_the_object_is_near_enough():
    for at, reason in ((.9, "estimated_visual_goal"), (.3, "obstacle_ahead")):   # 1.6 m and 2.2 m from the target
        walk = Walk(lambda w: None, lambda w: DESK if w.x > at else None)
        end = walk.end()
        assert end["reason"] == reason and walk.x < at + .05
        assert (end["at_furniture"], end["obstacle"]) == ((DESK, None) if at == .9 else (None, DESK))


def test_nothing_moves_when_the_desk_is_right_in_front_and_the_first_leg_waits_for_the_first_pictures():
    walk = Walk(lambda w: None, lambda w: DESK, target=1.5)
    assert walk.end()["at_furniture"] == DESK and not any(v for _, v in walk.sent)
    began = []
    for unseen in (0., 1.8, 99.):
        walk = Walk(lambda w: None, unseen_s=unseen)
        while walk.p.phase == "LOOK":
            walk.step()
        began.append(walk.now)
    assert began[0] < 1.2 and 1.8 <= began[1] < 2.1
    assert walk.p.terminal == ("ABORTED", "watch_off") and began[2] < 5. and not any(v for _, v in walk.sent)


def test_a_leg_stops_when_the_watch_is_lost_and_goes_on_only_when_it_is_back():
    for away, reason in ((2., "estimated_visual_goal"), (99., "watch_off")):
        walk = Walk(lambda w: None)
        walk.lost = (.5, away)
        end = walk.end()
        assert end["reason"] == reason and "watch_lost" in walk.stops
        if reason == "watch_off":
            assert walk.x < .75


def test_an_object_that_is_already_near_needs_no_watch():
    walk = Walk(lambda w: None, target=1., unseen_s=99.)
    assert walk.end()["reason"] == "estimated_visual_goal" and walk.now < 1.5


def test_after_a_stop_for_the_desk_no_leg_goes_nearer():
    """Moving it counts from 0.7 m on, standing from 0.62 m: the leg that stopped between the two was followed by another one."""
    walk = Walk(lambda w: None, lambda w: DESK if w.x > .9 and w.p.vx > 0 else None)
    end = walk.end()
    assert end["at_furniture"] == DESK and end["segment_index"] == 1


def test_unsure_furniture_is_looked_at_once_more_before_the_walk_ends():
    desk_ = dict(DESK, unsure=True)
    walk = Walk(lambda w: desk_ if w.x > .5 and "look_closer" not in w.stops else None)   # the look showed that it stands beside the way
    assert walk.end()["reason"] == "estimated_visual_goal" and "look_closer" in walk.stops
    walk = Walk(lambda w: desk_ if w.x > .5 else None)
    end = walk.end()
    assert end["reason"] == "obstacle_ahead" and end["obstacle"] == desk_ and "look_closer" in walk.stops and walk.x < .75


def test_beside_furniture_the_robot_goes_slowly():
    walk = Walk(lambda w: None)
    walk.p.careful = True
    assert walk.end()["reason"] == "estimated_visual_goal" and max(v for _, v in walk.sent) <= walk.p.steer_v + 1e-6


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


class Eyes:
    """The camera of the watch. The YOLO process is away for the first `away` tries and once more after `breaks` pictures."""

    def __init__(self, away=0, breaks=None):
        self.away, self.breaks, self.tries, self.pictures = away, breaks, 0, 0

    def __call__(self, config):
        self.tries += 1
        if self.tries <= self.away:
            raise FileNotFoundError("yolo.sock")
        return self

    def look(self, header, jpeg, poses):
        self.pictures += 1
        if self.pictures == self.breaks:
            raise ConnectionError("the YOLO process closed the connection")
        return [], SIZE, floor


def watching(eyes, monkeypatch, until, seconds=3.):
    """Runs the watch on pictures that keep coming, until `until`(seen) or the time is over. Returns what it published last."""
    from ai_modules.navigation.latest_slot import LatestSlot
    monkeypatch.setattr(way, "RETRY_S", .02)
    frames, seen, cancel = LatestSlot(1000), LatestSlot(1000), threading.Event()
    thread = threading.Thread(target=way.watch, args=({}, frames, None, seen, cancel), kwargs={"camera": eyes})
    thread.start()
    end = time.monotonic() + seconds
    while time.monotonic() < end and not until(seen):
        header = json.dumps({"ok": True, "local_requested_monotonic_s": time.monotonic()}).encode()
        frames.publish(struct.pack("!I", len(header)) + header)
        time.sleep(.01)
    cancel.set()
    thread.join(2)
    assert not thread.is_alive()
    return way.peek(seen, 0)


@pytest.mark.skipif(importlib.util.find_spec("cv2") is None, reason="the watch needs cv2")
def test_the_watch_comes_back_when_the_yolo_process_does_and_says_the_trouble_once(capfd, monkeypatch):
    assert watching(Eyes(away=99), monkeypatch, lambda seen: False, .3) is None
    assert capfd.readouterr().err.count("obstacle watch interrupted") == 1
    assert watching(Eyes(away=3), monkeypatch, lambda seen: way.peek(seen, 0))
    eyes = Eyes(breaks=2)
    assert watching(eyes, monkeypatch, lambda seen: way.peek(seen, 2)) and eyes.tries == 2


class Process:
    alive = True

    def is_alive(self):
        return self.alive


def guard():
    from ai_modules.navigation.latest_slot import LatestSlot
    g = way.Guard.__new__(way.Guard)
    g.seen, g.last, g.corridor, g.report, g.failed, g.process = LatestSlot(1000), 0, way.Corridor(), None, False, Process()
    return g


def test_the_guard_knows_when_nobody_looks_at_the_way():
    planner = types.SimpleNamespace(held_vx=0., held_wz=0., vx=0., measurement=None)

    def check(g, now, stamp=None):
        if stamp is not None:
            g.seen.publish(json.dumps({"stamp": stamp, "things": []}).encode())
        g.check(planner, now)
        return planner.unseen
    g = guard()
    assert check(g, 10.) and check(g, 10.2, 10.1) and not check(g, 10.4, 10.3)   # two pictures
    assert not planner.careful and not check(g, 11.25) and not planner.careful
    assert not check(g, 11.35) and planner.careful                               # the newest is 1 s old: slowly
    assert not check(g, 12.25) and check(g, 12.35)                               # 2 s: hung, or nothing to see with
    assert not check(g, 12.5, 12.4) and not planner.careful                      # it works again
    assert check(g, 14.5, 13.6)                                                  # a picture that is too old to be used is none
    assert not check(g, 14.6, 14.5)
    g.process.alive = False
    assert check(g, 14.7)
    g = guard()
    check(g, 10., 9.9), check(g, 10.1, 10.05)
    assert not planner.unseen
    g.corridor.see = None   # the check itself fails
    assert check(g, 10.2, 10.15) and check(g, 10.3)


def test_the_blind_way_of_a_hung_watch_ends_before_what_it_could_not_show_yet():
    from ai_modules.navigation import rolling_approach
    assert way.UNSEEN_S == rolling_approach.WATCH_AGE_S
    walk, hung = Walk(lambda w: None, target=7.), None
    walk.p.max_total = 8.
    while walk.x < 1.:
        walk.step()
    at, x = walk.now, walk.x
    while walk.sent[-1][1] > 0:
        age = walk.now - at
        walk.p.careful = age > way.SLOW_S
        walk.unseen_s = math.inf if age > way.UNSEEN_S else 0.
        walk.step()
    assert "watch_lost" in walk.stops and 1.3 * (walk.x - x) + rolling_approach.brake_reserve(.2) < 1.05


# ---- the words ----
def test_the_sentence_at_the_desk_asks_for_nothing_and_changes():
    from r1_assistant import way_lines
    last = None
    for _ in range(40):
        for thing_, name in (({"word": "podium", "score": .4}, "cái bàn"), ({"word": "cabinet", "score": .9}, "cái tủ"), ({"word": "bed", "score": .3}, "chỗ để đồ")):
            text = way_lines.at_furniture(thing_)
            assert name in text and text.endswith(", ") and text != last and not any(w in text for w in ("lấy", "dời", "dẹp", "cất"))
            last = text


@pytest.mark.parametrize("side", ["left", "right"])
def test_the_arm_extends_and_the_elbow_does_not_stay_behind(side):
    folder = ROOT / "assistant/app/experiments/r1_target_control"
    sys.path.insert(0, str(folder))
    from vision_geometry import plan_point
    spec = importlib.util.spec_from_file_location("r1_target_control_control", folder / "control.py")
    ctrl_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ctrl_mod)
    point_fk, JOINTS = ctrl_mod.point_fk, ctrl_mod.JOINTS
    control, vision = (json.loads((folder / n).read_text()) for n in ("config.json", "vision_config.json"))
    joints = dict(zip(JOINTS, control["default_arm_rad"] + [0., 0.]), waist_roll_joint=0., waist_yaw_joint=0.)
    urdf = ROOT / "assistant/app/assets/R1.urdf"
    for height in (.1, -.5):   # until 2026-12-26 a hanging arm got the pose nearest to it: the elbow behind the body
        plan = plan_point([1.2, .3 if side == "left" else -.3, height], joints, urdf, control, vision, head_required=False)
        assert plan["status"] == "planned" and plan["details"]["selected_arm"] == side
        assert point_fk(urdf, side, plan["joints_rad"], control)[0][0] > .4


def test_the_sentences_name_what_is_sure_and_never_repeat_the_last_one():
    from r1_assistant import way_lines
    last, person, thing = None, (sayings.WAY_PERSON, sayings.WAY_PERSON_AGAIN), (sayings.WAY_THING, sayings.WAY_THING_AGAIN)
    way_lines._asked.clear()
    for n in range(60):
        for obstacle, first, lines in (({"word": "person", "score": .5}, not n, person), ({"word": "podium", "score": .97}, False, (sayings.WAY_UNSURE,) * 2),
                                       (None, False, thing), ({"word": "chair", "score": .4}, False, thing)):
            text, lines = way_lines.sentence(obstacle), lines[not first]   # a second stop within a minute knows of the first
            assert text in lines and text != last
            last = text
        assert "cái ghế" in way_lines.sentence({"word": "chair", "score": .9})
        assert "quả bóng" in way_lines.sentence({"word": "sports ball", "score": .96})   # 2026-12-24: "có vật gì nằm ngay lối đi"
        text = way_lines.sentence({"word": "desk", "score": .9})
        assert "cái bàn" in text and "dời" not in text and "lấy" not in text
    everything = (*sayings.PREPARED, *sayings.WAY_NAMED, *sayings.WAY_FIXED)
    assert not any(mark in line for line in everything for mark in "–—;")


def test_after_a_minute_it_asks_like_the_first_time(monkeypatch):
    from r1_assistant import way_lines
    way_lines._asked.clear()
    now = [1000.]
    monkeypatch.setattr(way_lines.time, "monotonic", lambda: now[0])
    assert way_lines.sentence(None) in sayings.WAY_THING
    assert way_lines.sentence({"word": "person"}) in sayings.WAY_PERSON   # another reason
    now[0] += 59
    assert way_lines.sentence(None) in sayings.WAY_THING_AGAIN
    now[0] += 61
    assert way_lines.sentence(None) in sayings.WAY_THING


def test_every_name_belongs_to_a_word_that_can_stop_the_robot():
    from r1_assistant import way_lines
    named = {*way_lines.NAMES, *way_lines.FIXED_NAMES}
    assert not named & way.NOT_IN_THE_WAY and way.SURFACES <= named | set(way_lines.TABLES)   # a podium is only ever "đồ", or the desk one arrived at
    assert not {"dog", "cat", "shoes", "helmet", "podium", "mouse", "robot"} & named   # often wrong, a toy, or worn by somebody
    classes = Path.home() / "workspace/hb-assets/models/yoloe26m/yoloe.classes.json"
    if classes.is_file():
        assert named <= set(json.loads(classes.read_text()))


# ---- the order around it ----
def test_all_pictures_vote_for_the_name_and_two_close_names_give_none():
    from r1_assistant import way_lines
    pictures = [("backpack", .7), ("chair", .85), ("backpack", .75), ("backpack", .7)]
    c = corridor(3., [[thing(.8, word=w, score=s)] for w, s in pictures])
    seen = c.ahead()
    assert seen["word"] == "chair" and seen["votes"] == {"backpack": [2.15, .75], "chair": [.85, .85]}
    same = lambda lines, text, name="": text in [l.format(it=name) for l in lines]
    first = lambda *a: (way_lines._asked.clear(), way_lines.sentence(*a))[1]   # not the sentence of a second stop
    for _ in range(20):
        assert same(sayings.WAY_NAMED, way_lines.sentence(seen), "cái ba lô")
        assert same(sayings.WAY_THING, first(dict(seen, votes={"backpack": [1.4, .7], "chair": [.9, .9]})))
        assert same(sayings.WAY_NAMED, way_lines.sentence(dict(seen, votes={"chair": [.8, .8], "stool": [.7, .7]})), "cái ghế")   # one name for both
        assert same(sayings.WAY_UNSURE, way_lines.sentence(dict(seen, votes={"cabinet": [1., .8], "box": [.9, .8]})))   # nobody carries it away
        assert same(sayings.WAY_THING, first(dict(seen, votes={"person": [.9, .5], "chair": [.8, .8]})))
        assert same(sayings.WAY_UNSURE, way_lines.sentence({"word": "chair", "score": .9, "wide": True}))   # a sofa
        assert "chỗ để đồ" in way_lines.at_furniture(dict(seen, votes={"cabinet": [1., .8], "desk": [.9, .8]}))
        assert "cái bàn" in way_lines.at_furniture(dict(seen, votes={"podium": [1., .8], "desk": [.9, .8]}))


@pytest.mark.parametrize("word,query,named", [
    ("chair", "cái ghế màu đỏ", False), ("chair", "cái ba lô", True), ("desk", "cái bàn phím", True), ("desk", "cái bàn", False),
    ("water bottle", "cái chai", False), ("washing machine", "máy tính", True), ("backpack", "Ba lô", False), ("person", "người", True)])
def test_no_name_that_is_also_the_name_of_the_target(word, query, named):
    from r1_assistant import way_lines
    way_lines._asked.clear()   # a first stop
    text = way_lines.sentence({"word": word, "score": .9}, query)
    name = way_lines.NAMES.get(word) or way_lines.FIXED_NAMES.get(word)
    assert (text in sayings.WAY_PERSON) if word == "person" else (name in text) is named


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


def test_one_stray_tall_label_does_not_erase_low_or_latch_wide():
    slippers = dict(thing(.5, .15, -.15, "slippers", .446, cut=True), low=True, wide=False)
    shoes = dict(thing(.5, .15, -.15, "shoes", .35, cut=True), low=True, wide=False)
    chair = dict(thing(.5, .4, -.4, "office chair", .358, cut=True), low=False, wide=True)
    c = corridor(pictures=[[slippers], [shoes], [chair]])
    (t,) = c.things
    assert t["word"] == "slippers" and t["low"] and not t["wide"]
    # A real chair seen consistently flips low=False and wide=True
    c.see(.8, [dict(chair, score=.55)], .8)
    assert not c.things[0]["low"] and c.things[0]["wide"]
    # A person always overrides low immediately
    c2 = corridor(pictures=[[slippers], [dict(thing(.5, word="person", score=.3), low=False)]])
    assert c2.things[0]["word"] == "person" and not c2.things[0]["low"]


def test_bare_floor_accounts_for_jammed_left_camera_rim():
    import numpy as np
    # Synthetic jammed left rim: dark corner (0..120), bright rim (120..200), dark floor (200..1280)
    img = np.full((720, 1280, 3), 38, dtype=np.uint8)
    img[560:, :120] = 10
    img[560:, 120:200] = 95
    rim = way.left_bezel(img)
    assert 195 <= rim <= 210
    # Unobstructed frame returns 0
    assert way.left_bezel(np.full((720, 1280, 3), 80, dtype=np.uint8)) == 0
    # Real live detections from approach1 (0.275) and approach3 (0.771) are dropped as bare floor with the rim offset
    assert way.things_on_floor([(0.771, (189.6, 392.4, 1249.4, 718.1), "desk")], SIZE, floor, left_edge=rim) == []
    assert way.things_on_floor([(0.275, (218.4, 327.0, 1233.4, 717.7), "desk")], SIZE, floor, left_edge=rim) == []
    # Without a rim, the same wide close boxes are still kept
    assert len(way.things_on_floor([(0.771, (189.6, 392.4, 1249.4, 718.1), "desk")], SIZE, floor, left_edge=0)) == 1
    # A real desk in front (not spanning to the right edge) stays an obstacle even with the rim
    assert len(way.things_on_floor([(0.75, (220, 240, 920, 719), "desk")], SIZE, floor, left_edge=rim)) == 1


def test_transient_near_wide_phantom_clears_when_stationary_without_moving_closer():
    """Robot runs e896b170 & 43db8a70 (2026-12-26): a transient non-cut wide podium/chair at ~0.4 m
    vanished for 6-8 consecutive stationary LOOK frames, yet stayed stuck forever because ahead < KEPT_M."""
    c = way.Corridor()
    c.move(0., 0., 0.)
    c.aim(0., (2.5, 0., -.5))
    # Seen on 3 frames with foot visible (cut=False) while stopping at x=0.14 m
    for i, near in enumerate((.40, .38, .42), 1):
        t = .2 * i
        c.move(t, 0., 0.)
        c.see(t, [dict(thing(near, .04, -.52, "podium", score=.48, cut=False), wide=True)], t)
    assert c.near(0.)[0]["word"] == "podium"
    # Robot stays stationary (look_closer); corridor is clear for MISSES frames -> phantom clears
    for i in range(way.MISSES):
        t = .8 + .2 * i
        c.move(t, 0., 0.)
        c.see(t, [dict(thing(1.98, 1.0, .35, "desk", score=.7, cut=False), wide=True)], t)
    assert c.near(0.)[0] is None and c.ahead() is None


def test_watch_still_publishes_yolo_boxes_when_pose_is_unavailable():
    from ai_modules.navigation.latest_slot import LatestSlot
    from ai_modules.vision import target_tracker as tt
    frames, seen, boxes, cancel = LatestSlot(1000), LatestSlot(65536), LatestSlot(65536), threading.Event()
    now = time.monotonic()
    header = json.dumps({"ok": True, "local_requested_monotonic_s": now}).encode()
    frames.publish(struct.pack("!I", len(header)) + header)

    class EyesNoPose:
        def look(self, *_):
            return [(.8, (600, 300, 700, 500), "chair")], None, None
    thread = threading.Thread(target=way._watch, args=(EyesNoPose(), frames, None, seen, cancel, 0, boxes))
    thread.start()
    got = tt.Answers(boxes).read(3.)
    cancel.set()
    thread.join(3)
    assert got is not None and got["stamp"] == now and got["boxes"][0][2] == "chair"
    assert way.peek(seen, 0) is None   # no floor projection published without pose
