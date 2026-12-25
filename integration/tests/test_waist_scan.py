"""The search scan that turns the waist and the head instead of stepping. No robot: a fake owner on UDP."""
import json
import math
from pathlib import Path
import re
import socket
import struct
import sys
import threading
import time
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "assistant/app"
P4 = APP / "experiments/r1_object_grounding/p4_search"
TARGET = APP / "experiments/r1_target_control"
for folder in (P4, APP):
    sys.path.insert(0, str(folder))
linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="robot_agent needs Linux")
CONFIG = json.loads((P4 / "config.json").read_text())


@pytest.fixture
def agent_module():
    sys.path.insert(0, str(APP / "agent"))
    sys.path.insert(0, str(APP / "agent/target_control"))
    import robot_agent
    return robot_agent


class Owner:
    """The controller as the contract says: slews the waist at 1.5 rad/s and 3 rad/s2, clamps to 95 deg, back to zero on enable=0 or silence."""

    def __init__(self):
        self.waist = self.waist_speed = self.head = self.head_speed = 0.
        self.head_goal = 0.
        self.command, self.heard = None, 0.
        self.support, self.stuck_at, self.quiet_at = True, None, 0.
        self.packets, self.arm_packets, self.lost = [], [], False
        self.arm_q = list(json.loads((APP / "agent/target_control/config.json").read_text())["default_arm_rad"])
        self.arm_dq = [0.] * 10
        self.stick_s, self.tick = -math.inf, 0
        self.waist_socket, self.arm_socket = (socket.socket(socket.AF_INET, socket.SOCK_DGRAM) for _ in range(2))
        for s in (self.waist_socket, self.arm_socket):
            s.bind(("127.0.0.1", 0))
            s.setblocking(False)
        self.over = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def read(self, sock):
        while True:
            try:
                yield sock.recv(200)
            except BlockingIOError:
                return

    def run(self):
        last = time.monotonic()
        while not self.over.wait(.005):
            now = time.monotonic()
            dt, last = now - last, now
            for data in self.read(self.waist_socket):
                magic, seq, rad, enable = struct.unpack("<IIfI", data)
                self.packets.append((now, magic, seq, rad, enable))
                self.command, self.heard = (rad if enable else None), now
            for data in self.read(self.arm_socket):
                values = struct.unpack("<II4B12f", data)
                self.arm_packets.append(values)
                if values[2]:
                    self.head_goal = values[6 + 10]
            goal = self.command if self.command is not None and now - self.heard < .3 else 0.
            goal = max(-math.radians(95), min(math.radians(95), goal))
            left = goal - self.waist
            wanted = math.copysign(min(1.5, math.sqrt(6. * abs(left)), abs(left) / dt), left)
            speed = self.waist_speed + max(-3. * dt, min(3. * dt, wanted - self.waist_speed))
            if not self.support or now < self.quiet_at or self.stuck_at is not None or abs(left) < 1e-4:
                speed = 0.
            self.waist, self.waist_speed = self.waist + speed * dt, speed
            turn = max(-2. * dt, min(2. * dt, self.head_goal - self.head))
            self.head, self.head_speed = self.head + turn, turn / dt
            self.tick += 1

    def latest(self):
        if self.lost:
            raise TimeoutError("no fresh LowState")
        q = list(self.arm_q) + [self.head, 0.]
        dq = list(self.arm_dq) + [self.head_speed, 0.]
        return {"time_s": time.monotonic(), "q": q, "dq": dq, "body_heading_deg": 0., "head_yaw_deg": math.degrees(self.head),
                "head_speed_deg_s": math.degrees(self.head_speed), "waist_roll_rad": 0., "waist_yaw_rad": self.waist,
                "waist_yaw_deg": math.degrees(self.waist), "waist_speed_deg_s": math.degrees(self.waist_speed)}

    def close(self):
        self.over.set()
        self.thread.join(1)
        self.waist_socket.close()
        self.arm_socket.close()


@pytest.fixture
def robot(agent_module, monkeypatch):
    m, owner = agent_module, Owner()
    monkeypatch.setattr(m, "require_walk_search_mode", lambda *a, **k: {})
    monkeypatch.setattr(m, "WAIST_PORT", owner.waist_socket.getsockname()[1])
    reader = object.__new__(m.RobotState)
    reader.latest = owner.latest
    reader.motion = owner
    agent = object.__new__(m.Agent)
    agent.cfg = dict(json.loads((APP / "agent/target_control/config.json").read_text()),
                     udp_port=owner.arm_socket.getsockname()[1])
    agent.a = SimpleNamespace(yaw_port=9)
    agent.bounds = m.limits(APP / "assets/R1.urdf", agent.cfg)
    agent.reader, agent.lock, agent.cancel = reader, threading.RLock(), threading.Event()
    agent.sock, agent.seq = socket.socket(socket.AF_INET, socket.SOCK_DGRAM), 0
    agent.goal = agent.body_goal = agent.last_error = agent.enabled_at = agent.pointing = None
    agent.waist_goal = agent.waist_band = None
    agent.stops, agent.last_rpc = 0, time.monotonic()
    agent.thread = threading.Thread(target=agent.loop, daemon=True)
    agent.thread.start()
    yield agent, owner, m
    agent.cancel.set()
    agent.thread.join(1)
    agent.sock.close()
    owner.close()


def turn(agent, waist, head):
    return agent.request("move_waist", {"waist_deg": waist, "head_yaw_deg": head})


def wait_for(condition, seconds=3.):
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        time.sleep(.01)
    return condition()


@linux
def test_waist_and_head_turn_together_and_the_contract_holds(robot):
    agent, owner, m = robot
    began = time.monotonic()
    result = turn(agent, 95, 25)
    assert time.monotonic() - began < 3
    assert result["waist_yaw_deg"] == pytest.approx(95, abs=8) and result["head_yaw_deg"] == pytest.approx(25, abs=2)
    time.sleep(.5)   # held between two requests
    assert math.degrees(owner.waist) == pytest.approx(95, abs=1)
    sent = [p for p in owner.packets if p[4]]
    assert {p[1] for p in sent} == {0x31545357} and all(p[3] == pytest.approx(math.radians(95)) for p in sent)
    assert max(b[0] - a[0] for a, b in zip(sent, sent[1:])) < .1 and len(sent) / (sent[-1][0] - sent[0][0]) > 20
    result = turn(agent, -85, -35)   # straight from one side to the other
    assert result["waist_yaw_deg"] == pytest.approx(-85, abs=8)
    turn(agent, 0, 0)
    assert abs(math.degrees(owner.waist)) <= 8
    enabled_utl = [p for p in owner.arm_packets if p[2]]
    assert enabled_utl and all(p[3] == 0 and p[4] == 1 for p in enabled_utl)   # head-only: never locks arms


@linux
def test_move_head_and_rest_arms_never_lock_raised_arms(robot, monkeypatch):
    agent, owner, m = robot
    monkeypatch.setattr(m, "check_runtime_processes", lambda *_: None)
    agent.a.runtime_root = "/"
    default = list(agent.cfg["default_arm_rad"])

    # Fast path when arms are already rested.
    began = time.monotonic()
    assert agent.request("rest_arms", {}) == {"status": "rest_commanded_without_tracking_gate"}
    assert time.monotonic() - began < .35

    # When arms are raised, rest_arms waits past enabled_at until arms settle back to default.
    agent.request("release", {})
    owner.arm_q = [default[0] - .5, *default[1:]]
    owner.arm_packets.clear()

    def lower():
        time.sleep(.6)
        owner.arm_q = list(default)
    threading.Thread(target=lower, daemon=True).start()
    began = time.monotonic()
    agent.request("rest_arms", {})
    assert .55 < time.monotonic() - began < 1.5
    agent.request("move_head", {"yaw_deg": 20.})
    time.sleep(.15)
    enabled_utl = [p for p in owner.arm_packets if p[2]]
    assert enabled_utl and all(p[3] == 0 and p[4] == 1 for p in enabled_utl)


@linux
def test_the_wider_waist_band_is_only_around_the_commanded_angle(robot):
    agent, owner, m = robot
    owner.stuck_at = True
    owner.waist = math.radians(40)
    with pytest.raises(ValueError, match="waist yaw outside"):
        turn(agent, -85, -35)
    owner.stuck_at, owner.waist = None, 0.
    turn(agent, 60, 0)
    assert agent.waist_band == (50, 70)
    owner.command, owner.stuck_at = None, True
    owner.waist = math.radians(30)
    with pytest.raises(ValueError, match="waist yaw outside"):
        agent.request("capture", {})


@linux
def test_without_the_robot_state_nothing_is_commanded(robot, monkeypatch):
    """The check before a search looks at the camera alone, so the first command of the search has to find out."""
    agent, owner, m = robot
    monkeypatch.setattr(m, "check_runtime_processes", lambda *_: None)
    agent.a.runtime_root = "/"
    owner.lost = True
    for method, params in (("rest_arms", {}), ("move_head", {"yaw_deg": 30.}), ("move_body", {"heading_deg": 60.}),
                           ("move_waist", {"waist_deg": 60., "head_yaw_deg": 0.}), ("state", {})):
        with pytest.raises(Exception, match="no fresh LowState"):
            agent.request(method, params)
    time.sleep(.2)
    assert owner.head_goal == owner.waist == owner.head == 0. and not [p for p in owner.packets if p[4]]


@linux
def test_a_gait_that_settles_late_is_not_taken_for_a_missing_owner(robot):
    agent, owner, m = robot
    owner.quiet_at = time.monotonic() + 2.2
    assert abs(turn(agent, 95, 25)["waist_yaw_deg"] - 95) <= m.WAIST_TOLERANCE_DEG


@linux
@pytest.mark.parametrize("waist", [7, -5])
def test_a_short_turn_is_over_when_the_waist_is_there_and_not_before_it_starts(robot, waist):
    agent, owner, m = robot
    owner.quiet_at = time.monotonic() + 1.   # the gait comes to rest first; the angle is inside the tolerance all the time
    assert turn(agent, waist, 0)["waist_yaw_deg"] == pytest.approx(waist, abs=1.5)


@linux
def test_an_owner_without_waist_support_fails_fast_with_the_reason(robot):
    agent, owner, m = robot
    owner.support = False
    began = time.monotonic()
    with pytest.raises(RuntimeError, match="waist did not move"):
        turn(agent, 95, 25)
    assert time.monotonic() - began < 4.5 and agent.body_goal is None


@linux
@pytest.mark.parametrize("cause", ["stick", "lost state", "mode", "lease"])
def test_an_abort_at_95_gives_the_waist_back(robot, cause, monkeypatch):
    agent, owner, m = robot
    turn(agent, 95, 25)
    count = len(owner.packets)
    if cause == "stick":
        owner.stick_s = time.monotonic()
    elif cause == "lost state":
        owner.lost = True
    elif cause == "mode":
        def refuse(*a, **k):
            raise RuntimeError("object search requires armed R2+A or R2+X locomotion")
        monkeypatch.setattr(m, "require_walk_search_mode", refuse)
    else:
        agent.last_rpc -= 36
    assert wait_for(lambda: agent.waist_goal is None)
    assert wait_for(lambda: abs(owner.waist) < math.radians(2))
    assert [p[4] for p in owner.packets[count:]][-1] == 0
    owner.lost = False
    with pytest.raises(RuntimeError):
        turn(agent, -85, -35)


@linux
@pytest.mark.parametrize("method", ["release", "stop"])
def test_release_and_stop_answer_after_the_measured_centre(robot, method):
    agent, owner, m = robot
    turn(agent, 95, 25)
    began = time.monotonic()
    assert agent.request(method, {}) == {"status": "released"}
    assert abs(math.degrees(owner.waist)) <= 10 and agent.waist_band is None
    assert .6 < time.monotonic() - began < 2.


@linux
def test_release_in_the_middle_of_a_turn_ends_it(robot):
    agent, owner, m = robot
    errors = []

    def run():
        try:
            turn(agent, 95, 25)
        except Exception as exc:
            errors.append(exc)
    thread = threading.Thread(target=run)
    thread.start()
    time.sleep(.6)
    agent.request("release", {})
    thread.join(2)
    assert errors and not thread.is_alive() and abs(math.degrees(owner.waist)) <= 10


@linux
def test_a_waist_that_stays_turned_is_reported_and_blocks_the_step(robot):
    agent, owner, m = robot
    turn(agent, 95, 25)
    owner.stuck_at = True
    with pytest.raises(RuntimeError, match="did not return to centre"):
        agent.center_waist(.5)
    agent.drop_waist()
    with pytest.raises(RuntimeError, match="did not return to centre"):
        agent.request("move_body", {"heading_deg": 30})
    assert agent.body_goal is None


@linux
def test_no_step_and_no_rest_with_a_turned_waist(robot, monkeypatch):
    agent, owner, m = robot
    turn(agent, 60, 0)
    agent.request("move_body", {"heading_deg": 30})
    assert abs(math.degrees(owner.waist)) <= 10 and agent.body_goal is not None


@linux
def test_a_target_needs_the_waist_it_was_planned_for(robot, monkeypatch):
    agent, owner, m = robot
    pointed = []
    monkeypatch.setattr(agent, "point", lambda target, since: pointed.append(math.degrees(owner.waist)) or {"status": "ok"})
    turn(agent, 60, 0)
    with pytest.raises(ValueError, match="not where the target was planned"):
        agent.request("execute_target", {"target": {"waist_yaw_deg": 20.}})
    agent.request("execute_target", {"target": {"waist_yaw_deg": math.degrees(owner.waist)}})
    agent.request("execute_target", {"target": {}})   # planned for a centred waist
    assert pointed[0] == pytest.approx(60, abs=8) and abs(pointed[1]) <= 10


# ---- the order of the views ----

class Scan:
    """A replay world that records the motion; `found` is the number of the view with the object."""

    def __init__(self, found=None, **scenario):
        import backends

        class World(backends.Replay):
            def __init__(world):
                views = [{"decision": "not_found"} for _ in range(5)]
                if found is not None:
                    views[found] = {"decision": "selected", "identity_key": "x", "bbox": [.4, .4, .6, .6],
                                    "target_heading_deg": [0, 60, 120, -60, -120][found]}
                    views[found + 1:] = [{"decision": "selected", "identity_key": "x", "bbox": [.4, .4, .6, .6]}]
                super().__init__(dict(scenario, observations=views))
                world.log = []

            def move_waist(world, waist, head):
                world.log.append(("waist", waist, head))
                super().move_waist(waist, head)

            def move_body(world, heading):
                world.log.append(("body", round(heading)))
                super().move_body(heading)
        self.world = World()

    def run(self, **config):
        from search import Search
        engine = Search(self.world, dict(CONFIG, front_gate=True, **config))
        self.result = engine.run("x")
        self.events = engine.events
        return self.result


def test_config_chooses_the_waist_scan():
    assert CONFIG["scan_mode"] == "waist" and CONFIG["waist_views_deg"] == [[60, 0], [95, 25], [-60, 0], [-85, -35]]


@pytest.mark.parametrize("front_gate", [True, False])
def test_front_then_left_then_right_then_centre_without_a_step(front_gate):
    scan = Scan()
    result = scan.run() if front_gate else None
    if not front_gate:
        from search import Search
        result = Search(scan.world, dict(CONFIG, front_gate=False)).run("x")
    assert result["status"] == "not_found_in_observed_views"
    assert scan.world.log == [("waist", 60, 0), ("waist", 95, 25), ("waist", -60, 0), ("waist", -85, -35), ("waist", 0, 0)]
    assert result["captures"] == 5 and result["body_travel_deg"] == 0
    assert [v["interval_deg"] for v in result["coverage"]] == [[-60, 60], [0, 120], [60, 180], [-120, 0], [-180, -60]]
    assert result["angular_coverage"]["unobserved_intervals_deg"] == []


@pytest.mark.parametrize("found,moves", [(0, 0), (1, 1), (2, 2), (4, 4)])
def test_the_first_view_with_the_object_ends_the_scan(found, moves):
    scan = Scan(found)
    assert scan.run()["status"] == "found"
    assert [m[0] for m in scan.world.log] == ["waist"] * moves and scan.result["captures"] == found + 1


def test_what_stands_at_the_edge_of_one_view_is_well_inside_another():
    """On 2026-12-24 the extinguisher stood at the edge of two views and was refused in both."""
    centres = [0] + [waist + head for waist, head in CONFIG["waist_views_deg"]]
    for bearing in range(-150, 151, 5):
        assert min(abs(bearing - centre) for centre in centres) <= 35, bearing


def test_without_waist_support_the_head_looks_alone_and_no_step_is_taken():
    scan = Scan(stuck_waist=True)
    result = scan.run()
    assert result["status"] == "not_found_in_observed_views" and result["captures"] == 3
    assert scan.world.log == [("waist", 60, 0), ("waist", 0, 0), ("waist", 0, 25), ("waist", 0, -35), ("waist", 0, 0)]
    assert [e["fallback"] for e in scan.events if e["state"] == "WAIST_UNAVAILABLE"] == ["head_only_no_steps"]
    assert result["angular_coverage"]["unobserved_intervals_deg"] and result["body_travel_deg"] == 0


def test_the_body_steps_are_still_there():
    scan = Scan()
    result = scan.run(scan_mode="body_steps")
    assert result["status"] == "not_found_in_observed_views"
    assert [m for m in scan.world.log if m[0] == "body"] and not [m for m in scan.world.log if m[0] == "waist"]


def test_the_approach_still_turns_the_body_after_a_find():
    scan = Scan(1)
    from search import Search
    # face_only is the hand-over to the walk: it may step, and it starts with a centred waist
    engine = Search(scan.world, dict(CONFIG, front_gate=True, face_only=True))
    engine.confirm_faced = lambda query, action: {}
    assert engine.run("x")["status"] == "found"
    assert scan.world.log == [("waist", 60, 0), ("body", 60)] and scan.world.waist == 0


def test_a_recenter_does_not_rest_the_arms_a_second_time():
    scan = Scan(0)
    world, rests, asked = scan.world, [], []
    rest, act = world.rest_arms, world.act
    world.rest_arms = lambda: (rests.append(1), rest())
    world.scenario["observations"][0]["target_heading_deg"] = 100

    def out_of_reach_once(observation):
        asked.append(1)
        if len(asked) == 1:
            raise ValueError("unreachable_head")
        return act(observation)
    world.act = out_of_reach_once
    scan.run(scan_mode="body_steps")
    assert [m[0] for m in world.log] == ["body"] and len(rests) == 1
    assert "TARGET_RECENTER" in [e["state"] for e in scan.events]


# ---- an object behind: the one place where the waist mode steps ----

def behind(heading, again=True, reach=120):
    """An object first seen in a rear view at `heading`. The arm reaches it within `reach` deg of where the body faces."""
    scan = Scan()
    seen = {"decision": "selected", "identity_key": "x", "bbox": [.4, .4, .6, .6], "target_heading_deg": heading}
    views = [{"decision": "not_found"}] * (1 if heading > 0 else 3) + [dict(seen)]
    views += [dict(seen) if again else {"decision": "not_found"} for _ in range(2)]
    world = scan.world
    world.scenario["observations"] = views
    world.pointed = []

    def act_with_waist(observation, limit):
        off = (observation["target_heading_deg"] - world.body - world.waist + 180) % 360 - 180
        if abs(observation["target_heading_deg"] - world.body) % 360 > reach and abs(off) > 25:
            raise ValueError("unreachable_without_steps: bearing %.0f deg" % off)
        world.pointed.append((observation["observation_id"], world.body))
        return {"status": "pointed"}
    world.act_with_waist = act_with_waist
    return scan


@pytest.mark.parametrize("heading", [150, -150, 180])
def test_an_object_behind_is_faced_seen_again_and_pointed_at(heading):
    scan = behind(heading)
    assert scan.run()["status"] == "found"
    world = scan.world
    body = [m for m in world.log if m[0] == "body"]
    assert len(body) == 1 and abs(body[0][1]) == abs(heading)   # one turn, straight to face it
    assert world.log[-2:] == [("waist", 0, 0), body[0]]          # the waist is centred before the step
    fresh = "replay_%d" % world.index
    assert world.pointed == [(fresh, world.body)] and scan.result["body_travel_deg"] == abs(heading)


def test_an_object_that_is_gone_after_the_turn_is_not_pointed_at():
    scan = behind(150, again=False)
    assert scan.run()["status"] == "target_lost_after_recenter"
    assert scan.world.pointed == [] and len([m for m in scan.world.log if m[0] == "body"]) == 1


def test_another_object_in_another_direction_is_not_taken_for_it():
    scan = behind(150)
    for record in scan.world.scenario["observations"][-2:]:
        record["target_heading_deg"] = 130
    assert scan.run()["status"] == "target_lost_after_recenter" and scan.world.pointed == []


def test_a_reachable_object_takes_no_step():
    scan = behind(100)
    assert scan.run()["status"] == "found"
    assert not [m for m in scan.world.log if m[0] == "body"] and len(scan.world.pointed) == 1


def test_still_out_of_reach_after_facing_it_ends_without_a_second_turn():
    scan = behind(150)

    def never(observation, limit):
        raise ValueError("unreachable_without_steps: too low")
    scan.world.act_with_waist = never
    assert scan.run()["status"] == "target_unreachable"
    assert len([m for m in scan.world.log if m[0] == "body"]) == 1


def test_bad_waist_views_are_refused():
    from search import validate_config
    for change in ({"waist_views_deg": [[96, 0]]}, {"waist_views_deg": [[0, 40]]}, {"waist_views_deg": []},
                   {"scan_mode": "hips"}, {"waist_limit_deg": 100}):
        with pytest.raises(ValueError):
            validate_config(dict(CONFIG, **change))


def test_a_view_the_head_cannot_reach_is_refused_before_anything_moves():
    # 24 Dec 2026 01:04: 35 deg to the left at waist 95. The controller stopped the head at 24, and the search failed after 12 s.
    from search import validate_config
    validate_config(CONFIG)
    for change in ({"waist_views_deg": [[60, 0], [95, 35]]}, {"scan_views_deg": [[95, 26]]}, {"head_yaws_deg": [30, -25]}):
        with pytest.raises(ValueError, match="the head cannot turn"):
            validate_config(dict(CONFIG, **change))


def test_the_head_range_is_the_one_of_the_controller():
    spec = (ROOT / "controller/src/config/RobotSpec.hpp").read_text(encoding="utf-8")
    limits = [math.degrees(float(re.search(r"kHeadYaw%s\s*=\s*(-?[\d.]+)f" % end, spec)[1])) for end in ("Min", "Max")]
    vision = json.loads((TARGET / "vision_config.json").read_text())
    assert CONFIG["head_yaw_range_deg"] == pytest.approx(limits, abs=.05)
    assert [math.degrees(v) for v in vision["head_command_yaw_rad"]] == pytest.approx(limits, abs=.05)


# ---- 24 Dec 2026 15:08: the trash can that was a chair ----

def test_when_the_verifier_refuses_the_chosen_thing_another_one_in_the_picture_will_do():
    scan = behind(150)
    refused, other = scan.world.scenario["observations"][-2:]
    refused.update(decision="not_found", verifier_status="rejected")
    other["target_heading_deg"] = 180          # the real chair, 30 deg beside it
    wanted, look = [], scan.world.process_view
    scan.world.process_view = lambda query, seen: wanted.append(getattr(scan.world, "expected", None)) or look(query, seen)
    assert scan.run()["status"] == "found" and len(scan.world.pointed) == 1
    assert wanted[-2]["required"] and wanted[-1] is None
    assert len([m for m in scan.world.log if m[0] == "body"]) == 1      # no second turn


def test_a_named_side_still_means_that_one_object():
    scan = behind(150)
    refused, other = scan.world.scenario["observations"][-2:]
    refused.update(decision="not_found", verifier_status="rejected")
    other["target_heading_deg"] = 180
    from search import Search
    assert Search(scan.world, dict(CONFIG, front_gate=True)).run("cái ghế bên trái")["status"] == "target_lost_after_recenter"
    assert scan.world.pointed == []


@pytest.mark.parametrize("x_min, x_max, score, first", [
    (923, 1000, .36, -60), (0, 80, .36, 60), (500, 600, .36, 60), (923, 1000, .1, 60), (923, 990, .36, 60)])
def test_a_thing_cut_off_at_the_edge_of_the_front_view_is_looked_at_first(x_min, x_max, score, first):
    scan = Scan()
    scan.world.scenario["observations"][0]["candidates"] = [{"score": score, "bbox_norm_1000": {"x_min": x_min, "x_max": x_max}}]
    assert scan.run()["status"] == "not_found_in_observed_views"
    turns = [m[1:] for m in scan.world.log if m[0] == "waist"]
    left, right = [(60, 0), (95, 25)], [(-60, 0), (-85, -35)]
    assert turns == [*(left + right if first > 0 else right + left), (0, 0)]       # every view once, only the order differs


@pytest.mark.parametrize("later, status", [("a monitor", "found"), ("nothing", "found"), ("a fault", "failed")])
@pytest.mark.parametrize("heading", [10, 100])
def test_a_laptop_will_do_only_when_no_view_has_a_better_screen(heading, later, status):
    scan = behind(60)
    see = scan.world.scenario["observations"]
    laptop = {**see[1], "second_best": True, "target_heading_deg": heading}
    empty = {"decision": "not_found", **({"verifier_status": "timeout"} if later == "a fault" else {})}
    see[:] = [laptop, see[1]] if later == "a monitor" else [laptop, *[empty] * 4, laptop]
    result = scan.run()
    assert result["status"] == status
    chosen = [e for e in scan.events if e["state"] == "SECOND_BEST"]
    if later == "a monitor":
        assert not chosen and [p[0] for p in scan.world.pointed] == ["replay_2"]
    elif later == "nothing":        # after the whole scan and only from a new picture, with a turn when it is not in front
        assert len(chosen) == 1 and [p[0] for p in scan.world.pointed] == ["replay_6"]
        assert [m for m in scan.world.log if m[0] == "body"] == ([("body", 100)] if heading == 100 else [])
    else:
        assert not chosen and not scan.world.pointed


def refusing(tmp_path, **old):
    """A backend after the verifier refused one box; a pixel is a tenth of a degree and the camera looks where the body does."""
    import backends
    backend = backends.FrontGatePipelineBackend(SimpleNamespace(), tmp_path, SimpleNamespace(config={}))
    backend.directions = lambda directory, captured, shape, boxes: [
        (captured["pose"]["body_heading_deg"] - ((b[0] + b[2]) / 2 - 640) / 10, 0.) for b in boxes]
    backend.refused.append({"view": (None, facing(0), SHAPE), "candidates": [{"bbox_px": [599, 203, 639, 278], "score": .41, **old}]})
    return backend


SHAPE = (720, 1280, 3)


def facing(body):
    return {"pose": {"body_heading_deg": body, "head_yaw_deg": 0., "waist_yaw_deg": 0.}}


def test_a_refusal_holds_in_the_same_view_and_is_judged_again_from_another(tmp_path):
    backend = refusing(tmp_path)
    left = lambda box, score, body: backend.not_refused(None, facing(body), SHAPE, [{"bbox_px": box, "score": score}])
    assert left([602, 204, 643, 278], .51, .3) == []                                  # what the robot pointed at
    assert left([599, 203, 639, 278], .75, .3)[0]["refused_before"]                   # clearly better: the verifier again, not YOLO alone
    assert left([580, 180, 660, 300], .5, .3)[0]["refused_before"]                    # much larger
    assert left([799, 203, 839, 278], .9, 20)[0]["refused_before"]                    # the same place from another view
    assert "refused_before" not in left([270, 213, 367, 294], .88, .3)[0]             # the real chair in the same picture


def test_a_refused_corner_says_nothing_about_the_whole_thing(tmp_path):
    backend = refusing(tmp_path, bbox_px=[1182, 589, 1280, 717])
    whole = {"bbox_px": [600, 300, 760, 560], "score": .8}
    assert backend.not_refused(None, facing(-60), SHAPE, [whole]) == [whole]


@pytest.mark.parametrize("box, same", [([599, 203, 639, 278], False), ([600, 200, 680, 290], True), ([0, 203, 40, 278], True)])
def test_the_same_place_counts_only_for_a_box_of_the_same_shape(tmp_path, box, same):
    backend = refusing(tmp_path)
    backend.chosen_box = ([140, 260, 232, 353], SHAPE[:2])       # table and can together
    backend.expected = {"heading_deg": (640 - (box[0] + box[2]) / 2) / 10, "elevation_deg": None, "tolerance_deg": 8, "required": True}
    found, = backend.near_expected(None, facing(0), SHAPE, [{"bbox_px": box, "score": .4}], True)
    assert ("same_place_deg" in found) == same


# ---- a view without the object leaves its picture and its reason ----

def missed_view(tmp_path, decision, monkeypatch):
    np, cv2 = pytest.importorskip("numpy"), pytest.importorskip("cv2")
    import backends
    capture = tmp_path / "capture"
    capture.mkdir()
    cv2.imwrite(str(capture / "frame.jpg"), np.zeros((72, 128, 3), np.uint8))
    (capture / "capture.json").write_text('{"pose": 1}')
    answer = {"decision": decision, "verifier_status": "rejected", "candidates": []}
    pipeline = SimpleNamespace(config={"verifier_backend": "qwen", "max_candidates": 5}, evaluate_view=lambda *a, **k: dict(answer))
    backend = backends.FrontGatePipelineBackend(SimpleNamespace(), tmp_path / "run", pipeline)
    monkeypatch.setattr(backend, "_plan_local_selected", lambda *a: answer)
    backend.process_view("cái ghế", {"capture_dir": str(capture), "image_sha256": "s", "captured_at_s": 0.,
                                     "pose": {"body_heading_deg": 0., "head_yaw_deg": 0.}})
    return capture, tmp_path / "run/view_001"


@pytest.mark.parametrize("decision", ["not_found", "ask"])
def test_a_missed_view_keeps_its_picture(tmp_path, monkeypatch, decision):
    capture, view = missed_view(tmp_path, decision, monkeypatch)
    assert (view / "missed.jpg").read_bytes() == (capture / "frame.jpg").read_bytes()
    assert json.loads((view / "missed_capture.json").read_text()) == {"pose": 1}
    assert json.loads((view / "front_gate.json").read_text())["verifier_status"] == "rejected"


def test_a_find_keeps_no_second_picture_and_a_full_disk_does_not_end_the_search(tmp_path, monkeypatch):
    _, view = missed_view(tmp_path, "selected", monkeypatch)
    assert not (view / "missed.jpg").exists()
    import backends
    monkeypatch.setattr(backends.shutil, "copyfile", lambda *a: (_ for _ in ()).throw(OSError(28, "no space")))
    (tmp_path / "b").mkdir()
    missed_view(tmp_path / "b", "not_found", monkeypatch)


def test_only_the_oldest_missed_pictures_are_deleted(tmp_path):
    import os
    from backends import prune_missed
    for n in range(5):
        view = tmp_path / ("run_%d" % n) / "view_001"
        view.mkdir(parents=True)
        for name in ("missed.jpg", "front_gate.json"):
            (view / name).write_text("x")
            os.utime(view / name, (n, n))
    prune_missed(tmp_path, keep=2)
    assert sorted(p.parent.parent.name for p in tmp_path.rglob("missed.jpg")) == ["run_3", "run_4"]
    assert len(list(tmp_path.rglob("front_gate.json"))) == 5


# ---- geometry: known directions with a turned waist ----

def geometry():
    pytest.importorskip("numpy")
    sys.path.insert(0, str(TARGET))
    import vision_geometry
    return vision_geometry, json.loads((TARGET / "vision_config.json").read_text()), APP / "assets/R1.urdf"


@pytest.mark.parametrize("waist_deg,head_deg", [(0, 0), (60, 0), (95, 25), (-60, 0), (-85, -35)])
def test_a_picture_direction_counts_the_waist_exactly_once(tmp_path, waist_deg, head_deg):
    cv2 = pytest.importorskip("cv2")
    _, vision, urdf = geometry()
    import backends
    calibration = APP / "data/calibration/r1_camera.npz"
    np = pytest.importorskip("numpy")
    with np.load(calibration) as cal:
        K, D, wh = cal["camera_matrix"], cal["dist_coeffs"], tuple(map(int, cal["image_size_wh"]))
    centre = cv2.fisheye.projectPoints(np.array([[[0., 0., 1.]]]), np.zeros(3), np.zeros(3), K, D)[0].ravel()
    q = {"waist_roll_joint": 0., "waist_yaw_joint": math.radians(waist_deg), "head_pitch_joint": 0.,
         "head_yaw_joint": math.radians(head_deg)}
    (tmp_path / "capture.json").write_text(json.dumps({"state_near_rpc_midpoint_proxy": {"q_rad": q}}))
    backend = backends.FrontGatePipelineBackend(SimpleNamespace(), tmp_path, None)
    backend.setup = (TARGET, vision, calibration, urdf)
    heading, _ = backend.directions(tmp_path, {"pose": {"body_heading_deg": 10.}}, (wh[1], wh[0]),
                                    [[*centre, *centre]])[0]
    off = (heading - (10 + waist_deg + head_deg) + 180) % 360 - 180
    assert abs(off) < 2.5   # the camera sits a few cm off the waist axis


class Arm:
    """The transport of act_with_waist: the waist goes where it is told, with the sag of a real one."""

    def __init__(self, sag=0.):
        self.calls, self.waist, self.sag = [], 0., sag

    def rpc(self, method, **params):
        self.calls.append((method, params))
        if method == "state":
            return {"q": [0.] * 12, "waist_roll_rad": 0., "waist_yaw_rad": math.radians(self.waist)}
        if method == "move_waist":
            self.waist = params["waist_deg"] - self.sag
        return {"status": "command_completed"}


def view_of(tmp_path, bearing, capture_waist, status="planned", sag=0.):
    """A finished view of an object 2 m away at `bearing` from the pelvis, seen with the waist at capture_waist."""
    vg, vision, urdf = geometry()
    import backends
    q = {"waist_roll_joint": 0., "waist_yaw_joint": math.radians(capture_waist), "head_pitch_joint": 0., "head_yaw_joint": 0.}
    point = [2 * math.cos(math.radians(bearing)), 2 * math.sin(math.radians(bearing)), -.2]
    out = tmp_path / "view"
    for name, data in (("capture/capture.json", {"state_near_rpc_midpoint_proxy": {"q_rad": q}}),
                       ("geometry.json", {"details": {"approximate_target_waist_xyz_m": vg.body_to_waist(point, q, urdf).tolist()}}),
                       ("pipeline.json", {"status": status}), ("bbox/result.json", {"target": {"target_id": "t"}})):
        (out / name).parent.mkdir(parents=True, exist_ok=True)
        (out / name).write_text(json.dumps(data))
    arm = Arm(sag)
    backend = backends.PipelineBackend(arm, tmp_path, [])
    backend.setup = (TARGET, vision, None, urdf)
    backend.plans["o"] = out
    backend.act = lambda observation: {"status": "as planned"}
    return backend, arm, point, q, urdf


@pytest.mark.parametrize("bearing,capture_waist,waist", [
    (100, 95, 80), (117, 95, 95), (-120, -85, -88), (-128, -85, -95), (60, 95, 40), (0, 95, 0)])
def test_pointing_turns_the_waist_and_aims_at_the_object(tmp_path, bearing, capture_waist, waist):
    backend, arm, point, q, urdf = view_of(tmp_path, bearing, capture_waist, sag=2.)
    vg = geometry()[0]
    backend.on_waist_turn = lambda: arm.calls.append(("announced", {}))
    backend.act_with_waist({"observation_id": "o", "image_sha256": "s"}, 95)
    assert [c[0] for c in arm.calls] == ["state", "announced", "move_waist", "state", "execute_target"]
    arm.calls.pop(1)
    assert arm.calls[1][1]["waist_deg"] == pytest.approx(waist, abs=.5)
    target = arm.calls[-1][1]["target"]
    assert target["waist_yaw_deg"] == pytest.approx(waist - 2, abs=.5)
    there = dict(q, waist_yaw_joint=math.radians(target["waist_yaw_deg"]))
    assert vg.waist_to_body(target["approximate_target_waist_xyz_m"], there, urdf) == pytest.approx(point, abs=1e-6)


def test_an_object_straight_ahead_keeps_the_planned_target(tmp_path):
    backend, arm, *_ = view_of(tmp_path, 5, 0)
    assert backend.act_with_waist({"observation_id": "o"}, 95) == {"status": "as planned"} and arm.calls == []


@pytest.mark.parametrize("bearing", [121, 130, 180, -131, -140, -170])
def test_behind_cannot_be_pointed_at_without_a_step_and_nothing_moves(tmp_path, bearing):
    """With the camera 22 deg down, waist and head together reach about 118 deg to the left and 129 deg to the right. Beyond that the
    search turns the body once, looks again and points (test_an_object_behind_is_faced_seen_again_and_pointed_at)."""
    backend, arm, *_ = view_of(tmp_path, bearing, 95 if bearing > 0 else -85)
    backend.on_waist_turn = lambda: arm.calls.append(("announced", {}))
    with pytest.raises(ValueError, match="unreachable_without_steps"):
        backend.act_with_waist({"observation_id": "o", "image_sha256": "s"}, 95)
    assert [c[0] for c in arm.calls] == ["state"]


# ---- "cái ghế sau lưng bạn", said in the first order ----

class Room:
    """Chairs at fixed headings, all beyond doubt. A picture shows what lies within 60 deg of where the camera looks."""

    def __init__(self, *chairs, stuck_waist=False, face_only=False):
        import backends

        class World(backends.Replay):
            queries, looks, place = [], [], None

            def __init__(world):
                super().__init__({"observations": [], "stuck_waist": stuck_waist})
                world.queries, world.looks, world.turns = [], [], []

            def move_body(world, heading):
                world.turns.append(round(heading))
                super().move_body(heading)

            def view(world, query):
                state = world.state()
                at = state["body_heading_deg"] + state["waist_yaw_deg"] + state["head_yaw_deg"]
                world.looks.append(round(at))
                world.queries.append(query)
                expected = getattr(world, "expected", None)
                near = [c for c in chairs if abs((c - at + 180) % 360 - 180) < 60 and (not world.place or world.place(c))
                        and (not expected or abs((c - expected["heading_deg"] + 180) % 360 - 180) <= 8)]
                best = min(near, key=lambda c: abs((c - at + 180) % 360 - 180), default=None)
                world.scenario["observations"] = [{"decision": "not_found"}] * 40 if best is None else [
                    {"decision": "selected", "identity_key": "chair", "bbox": [.4, .4, .6, .6], "target_heading_deg": best}] * 40

            def process_view(world, query, seen):
                world.view(query)
                return super().process_view(query, seen)

            def act_with_waist(world, observation, limit):
                return {"status": "pointed", "at": observation["target_heading_deg"]}
        self.world = World()
        self.face_only = face_only

    def run(self, query):
        from search import Search
        engine = Search(self.world, dict(CONFIG, front_gate=True, face_only=self.face_only))
        self.result = engine.run(query)
        self.events = engine.events
        return self.result


@pytest.mark.parametrize("face_only", [True, False])        # a walk begins with face_only, a find points
@pytest.mark.parametrize("query, chair", [("cái ghế sau lưng bạn", 150), ("cái ghế ở đằng sau", -150), ("cái ghế phía sau bạn", 180),
                                          ("cái ghế bên trái bạn", 90), ("cái ghế bên phải", -90)])
def test_the_chair_where_the_person_said_and_not_the_sure_one_in_front(query, chair, face_only):
    room = Room(0, chair, face_only=face_only)
    assert room.run(query)["status"] == "found", room.result
    assert abs(room.world.looks[0]) >= 60                   # the first picture is already of that side
    target = room.result["action"].get("look", room.result["action"]).get("target_heading_deg", room.result["action"].get("at"))
    assert (target - chair) % 360 == 0
    if "sau" in query:
        assert set(room.world.queries) == {"cái ghế"}       # the picture shows what is behind; Qwen need not look for it there


@pytest.mark.parametrize("chairs", [(0,), (0, 60), (-45,)])
def test_nothing_behind_is_not_the_chair_in_front(chairs):
    room = Room(*chairs)
    assert room.run("cái ghế sau lưng bạn")["status"] == "not_found_in_observed_views"
    assert room.world.looks == [120, -120, 180] and room.world.turns == [180]


def test_behind_without_a_waist_turns_the_body():
    room = Room(0, 170, stuck_waist=True)
    assert room.run("cái ghế sau lưng bạn")["status"] == "found" and room.world.looks[0] == 180


def test_a_plain_order_still_takes_the_chair_in_front_at_once():
    room = Room(0, 150)
    assert room.run("cái ghế")["status"] == "found" and room.world.looks == [0]


def test_a_box_in_front_never_reaches_the_verifier():
    import backends
    from search import in_place
    backend = backends.FrontGatePipelineBackend.__new__(backends.FrontGatePipelineBackend)
    backend.expected = None
    backend.directions = lambda *_: [(20., -10.), (100., -10.)]
    boxes = [{"bbox_px": 1, "score": .9}, {"bbox_px": 2, "score": .3}]
    assert backend.near_expected(None, None, None, boxes) == boxes
    backend.place = in_place(1, 0)
    assert backend.near_expected(None, None, None, boxes) == boxes[1:]
    backend.place = in_place(-1, 0)
    assert backend.near_expected(None, None, None, boxes) == []
