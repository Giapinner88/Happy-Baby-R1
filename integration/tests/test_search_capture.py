"""Always-open search camera, blurry pictures and the "computer" class group. No robot: a fake unitree_sdk2py."""
import json
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

APP = Path(__file__).resolve().parents[2] / "assistant/app"
AGENT = APP / "agent"
sys.path.insert(0, str(APP / "experiments/r1_object_grounding/p4_search"))
linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="select on pipes and /proc need Linux")

FAKE_SDK = {
    "core/channel.py": '''
import os, sys, threading, time
from types import SimpleNamespace
def ChannelFactoryInitialize(domain, interface):
    sys.stdout.write("[SDK] a line that never ends "); sys.stdout.flush()
class ChannelSubscriber:
    def __init__(self, *args): pass
    def Init(self, callback=None, depth=0):
        self.tick = 0
        def run():
            while True: callback(self.Read(0)); time.sleep(.002)
        if callback: threading.Thread(target=run, daemon=True).start()          # capture_observation.py
    def Read(self, timeout):
        folder = os.environ["FAKE_DIR"]
        while os.path.exists(folder + "/no_lowstate") or os.path.exists(folder + "/stop"): time.sleep(.002)
        self.tick += 1
        motor = [SimpleNamespace(q=self.tick * 1e-6, dq=0.0) for _ in range(35)]
        imu = SimpleNamespace(quaternion=[1.0, 0.0, 0.0, 0.0], gyroscope=[0.0] * 3)
        return SimpleNamespace(motor_state=motor, tick=self.tick, imu_state=imu, wireless_remote=bytes(40))
''',
    "idl/unitree_hg/msg/dds_.py": "class LowState_: pass\n",
    "go2/video/video_client.py": '''
import os, time
from pathlib import Path
class VideoClient:
    def SetTimeout(self, seconds): pass
    def Init(self): pass
    def GetImageSample(self):
        with open(os.environ["FAKE_DIR"] + "/pictures", "a") as log: log.write(".")
        # one step per picture from the plan file; "ok" when the plan is used up
        plan = Path(os.environ["FAKE_DIR"], "plan")
        steps = plan.read_text().split() if plan.exists() else []
        step = steps[0] if steps else "ok"
        if steps and not step.endswith("*"): plan.write_text(" ".join(steps[1:]))
        step = step.rstrip("*")
        if step == "die": os._exit(3)
        if step == "hang": time.sleep(60)
        if step == "bad": return 3104, None
        time.sleep(.02)
        return 0, list(b"\\xff\\xd8" + str(time.monotonic_ns()).encode() + b"\\xff\\xd9")
''',
}


@pytest.fixture
def sdk(tmp_path, monkeypatch):
    for name, text in FAKE_SDK.items():
        path = tmp_path / "sdk/unitree_sdk2py" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        for folder in [path.parent, *path.parent.parents]:
            if folder == tmp_path / "sdk":
                break
            (folder / "__init__.py").touch()
        path.write_text(text)
    monkeypatch.setenv("FAKE_DIR", str(tmp_path))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "sdk"))
    monkeypatch.syspath_prepend(str(tmp_path / "sdk"))
    for name in [n for n in sys.modules if n.split(".")[0] == "unitree_sdk2py"]:
        monkeypatch.delitem(sys.modules, name)
    yield tmp_path
    (tmp_path / "stop").touch()
    for name in [n for n in sys.modules if n.split(".")[0] == "unitree_sdk2py"]:
        del sys.modules[name]


@pytest.fixture
def agent_module():
    sys.path.insert(0, str(AGENT))
    import robot_agent
    return robot_agent


@pytest.fixture
def camera(sdk, agent_module):
    cam, made = agent_module.Camera("lo"), []
    cam.PAUSE_MIN_S, cam.PAUSE_MAX_S = .1, .4
    take = cam.take

    def taking():
        directory, shot = take()
        made.append(directory)
        return directory, shot
    cam.take = taking
    yield cam
    cam.close()
    for directory in made:
        shutil.rmtree(directory, ignore_errors=True)


@pytest.fixture
def reader(sdk, agent_module):
    state = agent_module.RobotState("lo")
    end = time.monotonic() + 3
    while not state.samples and time.monotonic() < end:
        time.sleep(.01)
    return state


def plan(folder, steps):
    (folder / "plan").write_text(steps)


def pictures(folder):
    return len((folder / "pictures").read_text()) if (folder / "pictures").exists() else 0


def alive(pid):
    "A zombie counts: its /proc entry stays until it is reaped."
    return Path("/proc/%d" % pid).exists()


def running(pid):
    "False for a zombie that waits for its new parent to reap it."
    try:
        return Path("/proc/%d/stat" % pid).read_text().rsplit(") ", 1)[1][0] != "Z"
    except OSError:
        return False


def wait_for(condition, seconds=5.0):
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        time.sleep(.01)
    return condition()


def is_open(camera, not_pid=None):
    return wait_for(lambda: camera.up is True and camera.process is not None and camera.process.pid != not_pid)


@linux
def test_open_before_the_first_request(sdk, camera):
    began = time.monotonic()
    camera.keep_open()
    assert time.monotonic() - began < .1
    assert is_open(camera)
    pid = camera.process.pid
    assert pictures(sdk) == 0
    began = time.monotonic()
    camera.take()
    assert time.monotonic() - began < .3 and camera.process.pid == pid and pictures(sdk) == 1


@linux
def test_every_request_gets_a_new_picture_and_the_state_of_that_time(sdk, camera, reader):
    camera.keep_open()
    records, frames = [], []
    for _ in range(2):
        called = time.monotonic()
        directory, shot = camera.take()
        reader.write_observation(shot, "lo")
        record = json.loads(Path(directory, "capture.json").read_text())
        assert called <= record["rpc_start_monotonic_s"] <= record["rpc_end_monotonic_s"] <= time.monotonic()
        near = record["state_near_rpc_midpoint_proxy"]
        assert record["state_rpc_proxy_gap_s"] < .02
        assert near["q_rad"]["head_yaw_joint"] == pytest.approx(near["robot_tick"] * 1e-6)
        assert record["state_before_rpc"]["received_monotonic_s"] <= record["rpc_start_monotonic_s"]
        assert record["state_after_rpc"]["received_monotonic_s"] >= record["rpc_end_monotonic_s"]
        records.append(record)
        frames.append(Path(directory, "frame.jpg").read_bytes())
    assert frames[0] != frames[1]
    assert records[1]["state_near_rpc_midpoint_proxy"]["robot_tick"] > records[0]["state_near_rpc_midpoint_proxy"]["robot_tick"]
    # the same files as the one-shot script writes
    one = sdk / "one"
    done = subprocess.run([sys.executable, str(AGENT / "capture_observation.py"), "--interface", "lo",
                           "--output-dir", str(one)], capture_output=True, text=True, timeout=20)
    assert done.returncode == 0, done.stderr
    expected = json.loads((one / "capture.json").read_text())
    assert set(records[0]) == set(expected)
    for key in ("state_near_rpc_midpoint_proxy", "state_before_rpc", "state_after_rpc"):
        assert set(records[0][key]) == set(expected[key])
        assert set(records[0][key]["q_rad"]) == set(expected[key]["q_rad"])


@linux
def test_no_fresh_lowstate_gives_no_record_with_an_old_state(sdk, camera, reader):
    (sdk / "no_lowstate").touch()
    time.sleep(.4)
    directory, shot = camera.take()
    with pytest.raises(RuntimeError, match="no LowState"):
        reader.write_observation(shot, "lo")
    assert not Path(directory, "capture.json").exists()


@linux
def test_bad_jpeg_is_retried_on_the_same_worker(sdk, camera):
    camera.keep_open()
    assert is_open(camera)
    pid = camera.process.pid
    plan(sdk, "bad bad ok")
    camera.take()
    assert camera.process.pid == pid


@linux
def test_five_bad_jpegs_end_the_worker_and_the_next_one_is_opened_at_once(sdk, camera):
    camera.keep_open()
    assert is_open(camera)
    pid = camera.process.pid
    plan(sdk, "bad bad bad bad bad")
    with pytest.raises(RuntimeError, match="complete JPEG"):
        camera.take()
    assert not alive(pid) and is_open(camera, not_pid=pid)
    camera.take()


@linux
def test_a_crash_while_idle_is_reopened_before_the_next_request(sdk, camera):
    camera.keep_open()
    assert is_open(camera)
    for _ in range(2):
        pid = camera.process.pid
        os.kill(pid, 9)
        assert wait_for(lambda: not alive(pid), 1), "zombie"
        assert is_open(camera, not_pid=pid)
    pid = camera.process.pid
    camera.take()
    assert camera.process.pid == pid


@linux
def test_a_hang_while_idle_is_noticed_and_the_camera_reopened(camera):
    camera.PING_S, camera.TAKE_S = .1, .5
    camera.keep_open()
    assert is_open(camera)
    pid = camera.process.pid
    os.kill(pid, signal.SIGSTOP)
    assert wait_for(lambda: not alive(pid)) and is_open(camera, not_pid=pid)


@linux
def test_a_long_idle_time_keeps_one_worker_and_takes_no_picture(sdk, camera):
    camera.PING_S = .02
    camera.keep_open()
    assert is_open(camera)
    pid = camera.process.pid

    def cpu_s():
        fields = Path("/proc/%d/stat" % pid).read_text().rsplit(") ", 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
    before = cpu_s()
    time.sleep(3)   # 150 pings, far more than the old idle limit would need in scale
    assert camera.process.pid == pid and running(pid) and pictures(sdk) == 0
    assert cpu_s() - before < .3
    camera.take()
    assert camera.process.pid == pid


@linux
def test_a_missing_camera_is_logged_once_and_comes_back(camera, capsys):
    good = camera.argv
    camera.argv = [sys.executable, "-c", "raise SystemExit(1)"]
    camera.keep_open()
    assert wait_for(lambda: camera.up is False)
    began = time.monotonic()
    with pytest.raises(RuntimeError, match="not open"):
        camera.take()
    assert time.monotonic() - began < .5
    time.sleep(1.2)   # several more attempts
    camera.argv = good
    assert is_open(camera)
    log = capsys.readouterr().err
    assert log.count("camera down") == 1 and log.count("camera open") == 1
    camera.take()


@linux
def test_the_log_says_why_the_camera_cannot_open(sdk, camera, capsys):
    (sdk / "sdk/unitree_sdk2py/go2/video/video_client.py").write_text("raise ImportError('no videohub')\n")
    camera.keep_open()
    assert wait_for(lambda: camera.up is False)
    assert "no videohub" in capsys.readouterr().err


@linux
def test_a_hanging_picture_keeps_the_deadline(sdk, camera):
    camera.TAKE_S = .5
    camera.take()
    pid = camera.process.pid
    plan(sdk, "hang")
    began = time.monotonic()
    with pytest.raises(TimeoutError):
        camera.take()
    assert time.monotonic() - began < 1.5 and not alive(pid)


@linux
def test_half_a_line_does_not_block_past_the_deadline(camera):
    camera.argv = [sys.executable, "-c", "import sys,time;sys.stdout.write('[SDK] half');sys.stdout.flush();time.sleep(60)"]
    camera.READY_S = .5
    began = time.monotonic()
    with pytest.raises(TimeoutError):
        camera.take()
    assert time.monotonic() - began < 1.5


@linux
def test_close_ends_a_running_picture_the_worker_and_the_keeper(sdk, camera):
    camera.keep_open()
    assert is_open(camera)
    pid = camera.process.pid
    plan(sdk, "hang")
    errors = []

    def take():
        try:
            camera.take()
        except Exception as exc:
            errors.append(exc)
    thread = threading.Thread(target=take)
    thread.start()
    time.sleep(.3)
    camera.close()
    thread.join(2)
    time.sleep(.5)
    assert not thread.is_alive() and errors and not alive(pid) and camera.process is None


@linux
@pytest.mark.parametrize("busy", ["idle", "hanging picture", "starting"])
def test_the_worker_ends_with_an_agent_that_was_killed(sdk, busy):
    code = '''
import os, sys, threading, time
sys.path.insert(0, %r)
import robot_agent
camera = robot_agent.Camera("lo")
camera.keep_open()
busy = %r
if busy == "starting":
    while camera.process is None: time.sleep(.001)
else:
    while camera.up is not True: time.sleep(.01)
if busy == "hanging picture":
    open(os.environ["FAKE_DIR"] + "/plan", "w").write("hang")
    threading.Thread(target=camera.take, daemon=True).start()
    time.sleep(.3)
print(camera.process.pid, flush=True)
os.kill(os.getpid(), 9)
''' % (str(AGENT), busy)
    done = subprocess.run([sys.executable, "-c", code], stdout=subprocess.PIPE, universal_newlines=True, timeout=20)
    assert done.returncode == -9
    assert wait_for(lambda: not running(int(done.stdout)), 3)


def make_agent(module, camera, reader, monkeypatch):
    monkeypatch.setattr(module, "require_walk_search_mode", lambda *a, **k: {})
    agent = object.__new__(module.Agent)
    agent.a = SimpleNamespace(interface="lo")
    agent.camera, agent.reader = camera, reader
    agent.stops, agent.last_error, agent.pointing = 0, None, None
    agent.release = lambda: None
    return agent


@linux
@pytest.mark.parametrize("open_camera", [True, False])
def test_capture_rpc_with_the_open_camera_and_with_one_picture_per_process(camera, reader, agent_module, monkeypatch,
                                                                           open_camera):
    if not open_camera:
        camera.argv = [sys.executable, "-c", "raise SystemExit(1)"]
    result = make_agent(agent_module, camera, reader, monkeypatch).request("capture", {})
    try:
        record = json.loads(Path(result["capture_dir"], "capture.json").read_text())
        assert result["captured_at_s"] == record["rpc_midpoint_proxy_monotonic_s"]
        assert math.isfinite(result["pose"]["head_yaw_deg"]) and Path(result["capture_dir"], "frame.jpg").is_file()
    finally:
        shutil.rmtree(result["capture_dir"])


@linux
def test_stop_is_not_blocked_by_the_camera_and_ends_the_retries(sdk, camera, reader, agent_module, monkeypatch):
    camera.TAKE_S = 1.0
    camera.take()
    agent = make_agent(agent_module, camera, reader, monkeypatch)
    plan(sdk, "hang")
    errors = []

    def capture():
        try:
            agent.request("capture", {})
        except Exception as exc:
            errors.append(exc)
    thread = threading.Thread(target=capture)
    thread.start()
    time.sleep(.3)
    began = time.monotonic()
    agent.request("release", {})
    assert time.monotonic() - began < .1
    thread.join(5)
    assert not thread.is_alive() and isinstance(errors[0], agent_module.Superseded)


# ---- blurry pictures and the class group ----

def picture(kind):
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    level = {"flat": 90, "black": 0, "dark": 6, "white": 255}[kind]
    return np.full((480, 640, 3), level, np.uint8)


def gate(verdict="selected", detections=1, grounder_boxes=None, detector_error=False):
    import front_gate as fg
    calls = {"detector": 0, "verifier": 0, "grounder": 0}

    def boxes(image_id, turn_id, n):
        return [fg._candidate((100 + 200 * i, 100, 200 + 200 * i, 200), "chair", .9, (640, 480), image_id, turn_id, i + 1)
                for i in range(n)]

    def detect(image, target, *, image_id, turn_id, **kwargs):
        calls["detector"] += 1
        if detector_error:
            raise ValueError("broken")
        return boxes(image_id, turn_id, detections)

    def ground(image, query, *, image_id, turn_id, timeout_s):
        calls["grounder"] += 1
        return boxes(image_id, turn_id, grounder_boxes)

    def verify(*, candidates, image_id, turn_id, **kwargs):
        calls["verifier"] += 1
        chosen = candidates[0]["candidate_id"] if verdict == "selected" else None
        return {"verdict": verdict, "selected_id": chosen, "candidate_ids": [], "clarification": None,
                "image_id": image_id, "turn_id": turn_id, "reason": ""}

    pipe = fg.FrontGatePipeline({"verifier_backend": "none"}, detector=SimpleNamespace(detect=detect), verifier=verify,
                                grounder=None if grounder_boxes is None else ground)
    return pipe, calls


def look(pipe, image, query="Tìm ghế", **kwargs):
    return pipe.evaluate_view(image, query, image_id="img1", turn_id="t1", **kwargs)


@pytest.mark.parametrize("kind,reason", [("black", "too_dark"), ("dark", "too_dark"), ("white", "too_bright")])
def test_dark_and_burnt_out_pictures_stay_rejected(kind, reason):
    pipe, calls = gate(grounder_boxes=1)
    for query in ("Tìm ghế", "Tìm bình cứu hỏa"):
        out = look(pipe, picture(kind), query)
        assert (out["gate_status"], out["fallback_reason"]) == ("unassessable", reason)
    assert calls == {"detector": 0, "verifier": 0, "grounder": 0}


def test_corrupt_picture_stays_rejected():
    pytest.importorskip("cv2")
    pipe, calls = gate()
    assert look(pipe, None)["fallback_reason"] == "bad_image" and calls["detector"] == 0


@pytest.mark.parametrize("path", ["yolo", "grounder"])
def test_blurry_picture_counts_only_a_verified_find(path):
    query = "Tìm ghế" if path == "yolo" else "Tìm bình cứu hỏa"
    make = lambda **kw: gate(grounder_boxes=None if path == "yolo" else kw.pop("n", 1), **kw)

    pipe, calls = make()
    assert look(pipe, picture("flat"), query)["decision"] == "selected"

    pipe, calls = make(verdict="reject")
    out = look(pipe, picture("flat"), query)
    assert (out["decision"], out["gate_status"], out["fallback_reason"], out["verifier_status"]) == \
        ("not_found", "unassessable", "blurry_image", "rejected")
    assert out["verifier_called"] and "chưa đủ rõ" in out["reason"]

    pipe, calls = make(**({"detections": 0} if path == "yolo" else {"n": 0}))
    out = look(pipe, picture("flat"), query)
    assert (out["gate_status"], out["fallback_reason"], calls["verifier"]) == ("unassessable", "blurry_image", 0)

    pipe, calls = make()
    out = look(pipe, picture("flat"), query, candidate_filter=lambda found: [])
    assert (out["gate_status"], out["fallback_reason"], calls["verifier"]) == ("unassessable", "blurry_image", 0)


def test_detector_error_on_a_blurry_picture_is_reported():
    pipe, _ = gate(detector_error=True)
    out = look(pipe, picture("flat"))
    assert (out["gate_status"], out["fallback_reason"]) == ("unassessable", "detector_error:ValueError")


def test_computer_means_laptop_and_monitor():
    import front_gate as fg
    assert fg.parse_query("tìm máy tính").target_class == "computer"
    assert fg.parse_query("tìm chuột máy tính").target_class == "mouse"
    assert fg.parse_query("tìm bàn phím máy tính").target_class == "keyboard"
    assert fg.parse_query("tìm máy tính xách tay").target_class == "laptop"
    assert not fg.parse_query("tìm máy tính bảng").class_supported


@pytest.mark.parametrize("found,kept", [
    ([(.9, (0, 0, 300, 300), "tv"), (.8, (50, 150, 200, 280), "laptop")], ["tv", "laptop"]),   # laptop before a monitor
    ([(.9, (0, 0, 300, 300), "tv"), (.8, (5, 5, 295, 300), "laptop")], ["tv"]),                 # one screen, two labels
    ([(.9, (0, 0, 300, 300), "laptop"), (.8, (50, 150, 200, 280), "laptop")], ["laptop"]),      # part of one object
])
def test_one_box_per_object_in_the_class_group(found, kept, monkeypatch):
    np = pytest.importorskip("numpy")
    import front_gate as fg
    detector = fg.Yolo26Detector("unused.onnx")
    monkeypatch.setattr(detector, "_boxes", lambda *a: [(*box, None, None, (0., "")) for box in found])
    out = detector.detect(np.zeros((480, 640, 3), np.uint8), "computer", image_id="img1", turn_id="t1")
    assert [c["class_name"] for c in out] == kept


# ---- the picture in the answer, for YOLO that looks all the time ----
@linux
def test_glance_answers_with_the_picture_and_its_state_and_leaves_everything_alone(sdk, camera, reader, agent_module, monkeypatch):
    agent = object.__new__(agent_module.Agent)
    agent.a, agent.camera, agent.reader, agent.last_rpc, agent.stops = SimpleNamespace(interface="lo"), camera, reader, 5., 0
    monkeypatch.setattr(agent, "release", lambda: pytest.fail("released"), raising=False)
    assert "unavailable" in agent.request("glance", {})             # not open yet: no waiting, no exception
    camera.keep_open()
    end = time.monotonic() + 5
    while camera.up is not True and time.monotonic() < end:
        time.sleep(.01)
    import base64
    before = set(Path("/tmp").glob("r1_p4_capture_*"))
    first, second = (agent.request("glance", {}) for _ in range(2))
    assert base64.b64decode(first["jpeg"]).startswith(b"\xff\xd8") and first["jpeg"] != second["jpeg"]
    assert first["record"]["rpc_start_monotonic_s"] <= first["record"]["rpc_midpoint_proxy_monotonic_s"] and abs(first["body_heading_deg"]) < 1
    assert first["stick_s"] == -1. and agent.last_rpc == 5. and set(Path("/tmp").glob("r1_p4_capture_*")) == before
    json.dumps(first, allow_nan=False)
    with camera.lock:                                               # a search takes its picture right now
        began = time.monotonic()
        assert "unavailable" in agent.request("glance", {}) and time.monotonic() - began < .1
    worker = camera.process
    plan(sdk, "bad")
    assert "unavailable" in agent.request("glance", {}) and camera.process is worker
    assert camera.take()[1]["capture"] == "done"


@linux
def test_the_newest_state_is_polled_not_every_message(reader):
    time.sleep(.5)
    gaps = [b[0] - a[0] for a, b in zip(list(reader.samples), list(reader.samples)[1:])]
    assert .004 <= sorted(gaps)[len(gaps) // 2] <= .02
