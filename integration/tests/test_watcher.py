"""YOLO that looks all the time: what it remembers, when it steps aside, and what a search does with it."""
import base64
import json
import math
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
P4 = ROOT / "assistant/app/experiments/r1_object_grounding/p4_search"
sys.path[:0] = [str(P4), str(ROOT / "assistant/runtime")]
import backends  # noqa: E402
import front_gate  # noqa: E402
import search as search_module  # noqa: E402
import watcher  # noqa: E402
from test_waist_scan import wait_for  # noqa: E402

linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Unix sockets")
SEARCH = json.loads((P4 / "config.json").read_text(encoding="utf-8"))
CONFIG = front_gate.validate_front_gate_config({"enabled": True, "watch": {"enabled": True}})
MIDDLE = (.45, .4, .55, .6)


def view(stamp, body=0., waist=0., head=0.):
    return {"captured_at_s": stamp, "body_deg": body, "waist_deg": waist, "head_deg": head}


# ---- memory ----
def test_the_same_direction_is_one_object_and_the_newest_look_counts():
    m = watcher.Memory()
    m.add(view(1., body=170.), [(.5, MIDDLE, "chair")])
    m.add(view(2., body=-190., head=3.), [(.4, MIDDLE, "chair"), (.9, MIDDLE, "bottle")])   # 170 and -187 deg are 3 deg apart
    (entry,) = m.recall({"chair": .3}, 2.)
    assert entry["captured_at_s"] == 2. and entry["score"] == .4 and "missed" not in entry
    m.add(view(2.1, body=170., head=30.), [(.6, MIDDLE, "chair")])
    assert [e["captured_at_s"] for e in m.recall({"chair": .3}, 3.)] == [2.1, 2.]
    assert m.recall({"chair": .7}, 3.) == [] and m.recall({"dog": .1}, 3.) == []


def test_the_left_of_the_picture_is_the_left_of_the_robot():
    m = watcher.Memory()
    m.add(view(1., body=10., waist=20., head=5.), [(.5, (0., .4, .2, .6), "chair")])
    assert m.recall({"chair": .1}, 1.)[0]["heading_deg"] == pytest.approx(35 + .4 * watcher.HFOV_DEG)


def test_it_forgets_with_time_after_a_step_and_when_the_object_has_gone():
    m = watcher.Memory(remember_s=60)
    m.add(view(1.), [(.5, MIDDLE, "chair")])
    assert m.recall({"chair": .1}, 60.) and not m.recall({"chair": .1}, 62.)
    m.add(view(70.), [(.5, MIDDLE, "chair")])
    m.forget(71.)
    m.add(view(70.5), [(.5, MIDDLE, "chair")])      # a picture from before the step that arrives late
    assert not m.recall({"chair": .1}, 71.)
    m.add(view(72.), [(.5, MIDDLE, "chair")])
    for i in range(10):
        m.add(view(73. + i), [], sharp=False)       # smeared pictures prove nothing
        m.add(view(73.5 + i, waist=95.), [])        # and neither does another direction
    assert m.recall({"chair": .1}, 84.)
    for i in range(watcher.MISSES):
        m.add(view(85. + i), [])
    assert not m.recall({"chair": .1}, 90.)


def test_an_old_picture_never_replaces_a_newer_one():
    m = watcher.Memory()
    m.add(view(5.), [(.5, MIDDLE, "chair")])
    m.add(view(4.), [(.9, MIDDLE, "chair")])
    assert m.recall({"chair": .1}, 5.)[0]["score"] == .5


# ---- one turn of the watcher ----
def record(stamp, head=0., waist=0., speed=0., yaw=0., pitch_speed=0.):
    return {"rpc_midpoint_proxy_monotonic_s": stamp, "state_near_rpc_midpoint_proxy": {
        "q_rad": {"head_yaw_joint": math.radians(head), "waist_yaw_joint": math.radians(waist)},
        "dq_rad_s": {"head_yaw_joint": 0., "head_pitch_joint": math.radians(pitch_speed), "waist_yaw_joint": math.radians(speed)},
        "imu_quaternion_wxyz": [math.cos(math.radians(yaw) / 2), 0, 0, math.sin(math.radians(yaw) / 2)], "imu_gyroscope_rad_s": [0, 0, 0]}}


JPEG = cv2.imencode(".jpg", np.random.default_rng(0).integers(0, 255, (72, 128, 3), np.uint8))[1].tobytes()


class Eye:
    names = ("chair",)

    def __init__(self):
        self.looks = 0

    def everything(self, image, floors, tiles=(), stop=lambda: False):
        self.looks += 1
        return [] if stop() else [(.8, (57.6, 28.8, 70.4, 43.2), "chair")]


@pytest.fixture
def eye(monkeypatch):
    state = SimpleNamespace(asked=[], glance={}, clients=0, free=2000, standing=True, teleop=False)

    def ask(payload):
        state.asked.append(payload["method"])
        return {"jpeg": base64.b64encode(JPEG).decode(), "record": record(time.monotonic()), "body_heading_deg": 0., "stick_s": -1., **state.glance}
    w = watcher.Watcher(Eye(), CONFIG, clients=lambda: state.clients, ask=ask, standing=lambda: state.standing, free_mb=lambda: state.free, teleop_on=lambda: state.teleop)
    monkeypatch.setattr(w, "qwen_works", lambda: getattr(state, "qwen", False))
    return w, state


def seen(w):
    return w.answer({"op": "recall", "words": {"chair": .1}})["entries"]


def test_a_look_is_remembered_and_only_asks_for_a_glance(eye):
    w, state = eye
    assert w.step() and len(seen(w)) == 1 and state.asked == ["glance"]


@pytest.mark.parametrize("cause", ["search", "task", "memory", "qwen"])
def test_it_steps_aside(eye, cause):
    w, state = eye
    if cause == "search":
        state.clients = 1
    elif cause == "task":
        w.note("find_and_point\n")
    elif cause == "memory":
        state.free = 300
    else:
        state.qwen = True
    assert not w.step() and not state.asked and not w.detector.looks
    w.answer({"op": "follow", "seconds": 5})        # the search asks for it while the waist turns
    assert w.step() is (cause != "memory")
    w.answer({"op": "follow", "seconds": 0})
    assert not w.step()
    state.clients, state.free, state.qwen = 0, 2000, False
    w.note("\n")
    assert w.step()


def test_a_fast_turn_is_only_looked_at_while_following(eye):
    w, state = eye
    state.glance = {"record": record(time.monotonic(), speed=60)}
    assert w.step() and not w.detector.looks
    w.answer({"op": "follow", "seconds": 5})
    assert w.step() and w.detector.looks == 1


def test_a_fast_pitch_nod_is_only_looked_at_while_following(eye):
    w, state = eye
    state.glance = {"record": record(time.monotonic(), pitch_speed=40)}
    assert w.step() and not w.detector.looks
    w.answer({"op": "follow", "seconds": 5})
    assert w.step() and w.detector.looks == 1


def test_a_walk_the_stick_and_a_robot_that_can_be_carried_clear_the_memory(eye):
    w, state = eye
    w.step()
    w.note("find_and_point")
    w.note("")
    assert seen(w)
    w.note("approach")
    w.note("")
    assert not seen(w)
    w.step()
    state.glance = {"stick_s": time.monotonic(), "record": record(time.monotonic() - .1)}
    w.step()
    assert not seen(w)
    state.glance, state.standing = {}, False
    w.step()
    assert len(seen(w)) == 1        # only what is in front of it right now


def test_a_camera_that_is_asked_by_somebody_else_only_costs_this_turn(eye, capsys):
    w, state = eye
    state.glance = {"unavailable": "the camera is not free"}
    assert w.step() is False and capsys.readouterr().err == ""
    state.glance = {"unavailable": "the camera is not open"}
    with pytest.raises(RuntimeError):
        w.step()


def test_it_tells_the_voice_where_people_stand(eye):
    w, state = eye
    assert w.answer({"op": "people"}) == {}
    assert w.step()
    told = w.answer({"op": "people"})
    assert set(told) == {"captured_at_s", "yaw_rad", "pitch_rad", "people"} and told["people"] == []
    everything = w.detector.everything
    w.detector.everything = lambda *a, **k: [*everything(*a, **k), (.8, (12.8, 7.2, 25.6, 72.), "person")]
    assert w.step()
    told = w.answer({"op": "people"})
    (score, box), = told["people"]
    assert score == .8 and 0 <= min(box) and max(box) <= 1.01 and time.monotonic() - told["captured_at_s"] < 2


def test_it_takes_no_picture_while_quest_moves_the_robot(eye, tmp_path):
    w, state = eye
    state.glance = {"must": "not be asked"}
    state.teleop = True
    asked = len(state.asked)
    assert w.step() is False and len(state.asked) == asked and not seen(w)
    status = tmp_path / "status.env"
    for text, on in (("high_armed=1\nhigh_teleop=1\n", True), ("high_teleop=0\n", False), ("high_teleop=unknown\n", False)):
        status.write_text(text)
        assert watcher.teleop_on(status) is on
    assert watcher.teleop_on(tmp_path / "none") is False


def test_the_pictures_of_a_search_are_learned_when_it_is_over(eye, tmp_path, monkeypatch):
    w, state = eye
    monkeypatch.setattr(watcher, "CAPTURE", watcher.re.compile(watcher.re.escape(str(tmp_path)) + "/capture_[0-9]"))
    folder = tmp_path / "capture_1"
    folder.mkdir()
    (folder / "frame.jpg").write_bytes(JPEG)
    (folder / "capture.json").write_text(json.dumps(record(time.monotonic(), head=25, waist=90, yaw=20)))
    state.clients = 1
    assert w.answer({"op": "learn", "captures": [str(folder), "/etc/passwd", str(folder) + "/../x"]}) == {"queued": 1}
    assert not w.step()
    state.clients = 0
    assert w.step() and not state.asked
    assert seen(w)[0]["heading_deg"] == pytest.approx(135, abs=1)
    assert sorted(p.name for p in folder.iterdir()) == ["capture.json", "frame.jpg"]


def test_without_a_watcher_a_search_gets_nothing(tmp_path):
    path = tmp_path / "none.sock"
    assert watcher.recall({"chair": .1}, path) == [] and watcher.learn(["/tmp/x"], path) == 0 and watcher.follow(5, path) is False


SERVER = """
import sys, time
sys.path.insert(0, sys.argv[1])
import numpy as np
import watcher, yolo_engine
class Engine:
    def __init__(self, path): pass
    def run(self, names, feed):
        scores = np.full((1, 8, 80), -9, np.float32); scores[0, 3, 56] = 2       # column 56: chair
        boxes = np.zeros((1, 8, 4), np.float32); boxes[0, 3] = .5, .5, .1, .1
        return [scores, boxes]
yolo_engine.EngineSession = Engine
watcher.SOCKET = yolo_engine.Path(sys.argv[4]); watcher.AGENT = ("127.0.0.1", int(sys.argv[5])); watcher.standing = lambda: True
watcher.Watcher.__init__.__defaults__ = (*watcher.Watcher.__init__.__defaults__[:2], lambda: True, lambda: 9999, lambda: False)
yolo_engine.serve(sys.argv[2], sys.argv[3], sys.argv[6])
"""


@linux
def test_the_engine_process_watches_and_serves_searches(tmp_path):
    """The real processes and sockets with a fake engine and a fake agent, which dies in between."""
    import yolo_engine
    model = tmp_path / "yolo.onnx"
    model.write_bytes(b"model")
    model.with_suffix(".engine").write_bytes(b"engine")
    (tmp_path / "yolo.engine.json").write_text(json.dumps({"onnx_sha256": yolo_engine.digest(model), "sha256": yolo_engine.digest(tmp_path / "yolo.engine")}))
    (tmp_path / "gate.json").write_text(json.dumps({"enabled": True, "qwen_url": "http://127.0.0.1:9/v1/x", "watch": {"enabled": True, "rate_hz": 5}}))
    asked, up = [], [True]
    agent = socket.create_server(("127.0.0.1", 0))

    def serve():
        while True:
            try:
                connection, _ = agent.accept()
            except OSError:
                return
            with connection:
                asked.append(connection.makefile().readline())
                result = {"jpeg": base64.b64encode(JPEG).decode(), "record": record(time.monotonic()), "body_heading_deg": 0., "stick_s": -1.}
                connection.sendall((json.dumps({"result": result if up[0] else {"unavailable": "down"}}) + "\n").encode())
    threading.Thread(target=serve, daemon=True).start()
    seen_path = tmp_path / "seen.sock"
    process = subprocess.Popen([sys.executable, "-c", SERVER, str(P4), str(model), str(tmp_path / "yolo.sock"), str(seen_path),
                                str(agent.getsockname()[1]), str(tmp_path / "gate.json")], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert process.stdout.readline().startswith(b"YOLO is ready")
        assert wait_for(lambda: watcher.recall({"chair": .25}, seen_path))
        session = yolo_engine.RemoteSession(model, tmp_path / "yolo.sock")          # a search begins
        time.sleep(.4)
        count = len(asked)
        assert session.run(None, {"pixel_values": np.zeros(yolo_engine.INPUT, np.float32)})[0].shape == (1, 8, 80)
        time.sleep(.6)
        assert len(asked) == count
        assert watcher.follow(1, seen_path) and wait_for(lambda: len(asked) > count + 5)
        session.stream.close()
        session.socket.close()
        up[0] = False
        count = len(asked)
        assert wait_for(lambda: len(asked) > count, 6)
        assert watcher.recall({"chair": .25}, seen_path) and process.poll() is None     # the memory and the engine stay
        assert not [p for p in tmp_path.rglob("*.jpg")]
        process.stdin.close()
        process.wait(5)
    finally:
        process.kill()
        process.wait()
        process.stdout.close()
        agent.close()


def test_the_assistant_tells_the_process_and_starts_it_again(monkeypatch):
    from r1_assistant import cli
    started = []

    def start(config):
        started.append(subprocess.Popen([sys.executable, "-c", "import sys\nfor line in sys.stdin: print(repr(line), flush=True)\n"],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE))
        return started[-1]
    yolo = cli.Yolo({}, start)
    for action in (None, "approach", "approach", None):
        yolo.tick(action)
    assert [started[0].stdout.readline().strip() for _ in range(2)] == [b"'approach\\n'", b"'\\n'"]
    started[0].kill()
    started[0].wait()
    yolo.tick("gesture")
    assert len(started) == 1        # not at once
    yolo.began -= 60
    yolo.tick("gesture")
    assert len(started) == 2 and started[1].stdout.readline().strip() == b"'gesture\\n'"
    yolo.close()
    for process in started:
        process.wait(5)
        process.stdout.close()
    cli.Yolo({}, lambda config: None).tick("gesture")


@pytest.fixture
def kept(tmp_path, monkeypatch):
    """cli.Yolo with sleeping processes and a clock that the test turns."""
    from r1_assistant import cli
    clock, started = [1000.], []
    monkeypatch.setattr(cli, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(cli.Yolo, "BEAT", tmp_path / "yolo.beat")

    def start(config):
        started.append(subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdin=subprocess.PIPE))
        return started[-1]
    yolo = cli.Yolo({}, start)

    def after(seconds, beat=False, action=None):
        for _ in range(int(seconds)):
            clock[0] += 1.
            if beat:
                yolo.BEAT.write_text(repr(clock[0]))
            yolo.tick(action)
        return len(started)
    yield SimpleNamespace(yolo=yolo, started=started, after=after, clock=clock)
    for process in started:
        process.kill()
        process.wait()
        process.stdin.close()


def test_a_hung_yolo_process_is_ended_and_started_again(kept, capfd):
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        kept.after(5)                                               # it loads
        kept.after(20, beat=True, action="approach")
        assert kept.after(kept.yolo.HUNG_S - 1) == 1 and kept.started[0].poll() is None
        kept.yolo.tick(None)
        kept.after(2)
        assert kept.started[0].wait(5) == -9 and other.poll() is None    # only its own
        kept.yolo.tick("walk")
        assert len(kept.started) == 2 and kept.started[1].poll() is None and kept.yolo.told == "walk"
        assert capfd.readouterr().err.count("the YOLO process hangs") == 1
        assert kept.after(100) == 2 and kept.started[1].poll() is None   # the beat of the first one says nothing about the second: it loads
    finally:
        other.kill()
        other.wait()


def test_a_slow_a_busy_and_a_loading_yolo_process_are_left_alone(kept):
    kept.after(kept.yolo.LOAD_S - 1)                                # a cold start beside Qwen
    kept.after(1, beat=True)
    for _ in range(20):
        kept.after(kept.yolo.HUNG_S - 5, action="approach")         # a picture takes 25 s, in the middle of a walk
        kept.after(1, beat=True, action="approach")
    assert len(kept.started) == 1 and kept.started[0].poll() is None


def test_a_process_that_never_works_is_not_started_in_a_tight_loop(kept):
    def end():
        for process in kept.started:
            if process is not kept.started[-1] or kept.yolo.ending:
                process.wait(5)
    for _ in range(1000):
        kept.after(1)
        end()
    assert 4 <= len(kept.started) <= 1000 // kept.yolo.LOAD_S + 1


def test_one_that_the_driver_does_not_let_go_gets_no_second_one_beside_it(kept, capfd):
    held = SimpleNamespace(poll=lambda: None, kills=0, stdin=kept.started[0].stdin)
    held.kill = lambda: setattr(held, "kills", held.kills + 1)
    kept.yolo.process = held
    assert kept.after(600) == 1 and held.kills == 1 and capfd.readouterr().err.count("hangs") == 1


# ---- the words ----
def test_words_and_floors_are_those_of_the_search():
    names = ("chair", "fire extinguisher", "tv", "laptop")
    config = front_gate.validate_front_gate_config({"open_score_threshold": .05, "word_thresholds": {"tv": .4}})
    assert front_gate.watched_words("cái ghế đỏ", config, names) == ({"chair": .05}, None)
    assert front_gate.watched_words("bình cứu hỏa", config, names) == ({"fire extinguisher": .05}, "fire extinguisher")
    assert front_gate.watched_words("con khủng long", config, names)[0] == {}
    assert set(front_gate.watched_words("máy tính", config, names)[0]) == {"tv", "laptop"}
    assert front_gate.watch_floors(config, names) == [.05, .05, .4, .05]


def test_everything_finds_what_detect_finds(monkeypatch):
    class Session:
        def run(self, names, feed):
            rng = np.random.default_rng(int(feed["pixel_values"].sum()) % 1000)
            boxes = np.concatenate([rng.uniform(.2, .8, (1, 40, 2)), rng.uniform(.05, .2, (1, 40, 2))], axis=2).astype(np.float32)
            return [rng.normal(-3, 2, (1, 40, 80)).astype(np.float32), boxes]
    detector = front_gate.Yolo26Detector("none.onnx")
    monkeypatch.setitem(front_gate._SESSION_CACHE, (detector.model_path, "gpu"), Session())
    detector.open_vocabulary = True
    image = np.random.default_rng(1).integers(0, 255, (720, 1280, 3), np.uint8)
    found = detector.everything(image, [.25] * 80, range(3), most=10000)
    for word in ("chair", "dog", "bottle"):
        boxes = [c["bbox_px"] for c in detector.detect(image, word, image_id="i", turn_id="t", max_candidates=1000)]
        assert [[round(v) for v in box] for _, box, name in found if name == word] == boxes and boxes
    assert detector.everything(image, [.25] * 80, range(3), stop=lambda: True) == []


# ---- what a search does with it ----
def backend(tmp_path, seen, **pose):
    pipeline = SimpleNamespace(config=CONFIG)
    b = backends.FrontGatePipelineBackend(SimpleNamespace(), tmp_path, pipeline)
    b.seen = seen
    captured = {"captured_at_s": 10., "image_sha256": "a" * 64, "pose": {"body_heading_deg": 0., "head_yaw_deg": 0., "waist_yaw_deg": 0., **pose}}
    return b.remembered(captured, (720, 1280, 3))


def test_a_remembered_box_is_a_candidate_only_from_the_same_pose(tmp_path):
    entry = {"word": "chair", "score": .5, "box": list(MIDDLE), **view(9., body=360.)}
    (candidate,) = backend(tmp_path, [entry])
    assert candidate["bbox_px"] == [576, 288, 704, 432] and candidate["class_name"] == "chair" and candidate["remembered"]
    for changed in ({"body_heading_deg": 3.}, {"head_yaw_deg": 3.}, {"waist_yaw_deg": 3.}):
        assert backend(tmp_path, [entry], **changed) == []
    assert backend(tmp_path, [{**entry, "captured_at_s": 3.}]) == []


class Robot(backends.FeedbackReplay):
    """Time runs only in sleep(). follow() works like the watcher: it sees `thing` in the pictures of a turn."""
    def __init__(self, thing=None, decoys=(), hints=(), found=True):
        super().__init__({})
        self.calls, self.thing, self.decoys, self.hint_list, self.found = [], thing, decoys, list(hints), found
        self.hgoal = 0.

    def capture(self):
        return {"captured_at_s": self.t, "image_sha256": "%064d" % len(self.calls),
                "pose": {"time_s": self.t, "head_yaw_deg": self.head, "body_heading_deg": self.body, "waist_yaw_deg": self.waist}}

    def release(self): self.calls.append("release")
    def rest_arms(self): self.calls.append("rest")
    def hints(self): return self.hint_list
    def capture_view(self): self.calls.append("picture"); return self.capture()
    def act_with_waist(self, o, limit): self.calls.append("point"); return {"status": "command_completed"}

    def process_view(self, query, c):
        self.calls.append("look %.0f" % (c["pose"]["waist_yaw_deg"] + c["pose"]["head_yaw_deg"]))
        axis = c["pose"]["waist_yaw_deg"] + c["pose"]["head_yaw_deg"]
        hit = self.thing is not None and abs(self.thing - axis) < 50
        return {"observation_id": str(len(self.calls)), "decision": "selected" if hit else "not_found", "bbox": [.1, .1, .2, .2],
                "identity_key": "x", **{k: c[k] for k in ("captured_at_s", "image_sha256", "pose")}}


def run(robot, query="cái ghế", **config):
    events = []
    result = search_module.Search(robot, {**SEARCH, "front_gate": True, **config}, events.append).run(query)
    return result, [e["state"] for e in events]


def test_the_first_picture_comes_before_the_arms_move():
    robot = Robot(thing=0)
    result, states = run(robot)
    assert result["status"] == "found" and robot.calls == ["release", "picture", "rest", "look 0", "point"] and "ALREADY_STILL" in states


@pytest.mark.parametrize("cause", ["head", "moving", "refused"])
def test_otherwise_the_arms_rest_first_as_before(cause):
    robot = Robot(thing=0)
    if cause == "head":
        robot.head = 10.
    elif cause == "moving":
        robot.scenario["waist_unstable_until_s"] = .3
    else:
        def refuse():
            raise RuntimeError("the search RPC lease expired")
        robot.release = refuse
    result, states = run(robot)
    assert result["status"] == "found" and "ALREADY_STILL" not in states
    assert robot.calls.index("rest") < robot.calls.index("picture")


def test_the_side_where_it_was_seen_comes_first_unless_a_side_is_named():
    def order(query, hints):
        robot = Robot(hints=hints)
        assert run(robot, query)[0]["status"] == "not_found_in_observed_views"
        return [c.replace("-0", "0") if c == "look -0" else c for c in robot.calls if c.startswith("look")]
    left, right = [["look 0", *("look %d" % a for a in side)] for side in ((60, 120, -60, -120), (-60, -120, 60, 120))]
    seen = ["look 0", "look -120", "look -60", "look 120", "look 60"]   # the nearest direction first
    assert order("cái ghế", []) == left and order("cái ghế", [-100.]) == seen and order("cái ghế", [260.]) == seen
    assert order("cái ghế", [20.]) == left                      # the front picture has just shown that direction
    # Told where it is, the robot turns there before it looks ahead (the user, 2026-12-24).
    assert order("cái ghế bên trái", [-100.]) == [*left[1:3], "look 0", *left[3:]]
    assert order("cái ghế bên phải", [100.]) == [*right[1:3], "look 0", *right[3:]]
