"""S4c: two warm perception workers inside one P4 search. Capture order, one provider call per view, reaping and fallback.

Offline. The pool tests use stand-in workers and need no image libraries. The search tests run the real P5 and P4 with a
fake robot agent and a fake OpenAI on loopback, under an interpreter that has cv2 (speed.bench_bbox.cv2_python).
"""
import importlib.util
import json
import os
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "assistant/app"
P4 = APP / "experiments/r1_object_grounding/p4_search"
sys.path[:0] = [str(ROOT / "test" / "ai_lab"), str(P4), str(ROOT / "assistant/runtime")]
from speed import bench_bbox, bench_search as bench  # noqa: E402
import perception_worker  # noqa: E402
from perception_worker import PoolNotReady, ViewPool  # noqa: E402

needs_cv2 = pytest.mark.skipif(bench_bbox.cv2_python() is None, reason="needs an interpreter with cv2, numpy and PIL")


# ---------------------------------------------------------------- stand-in workers (spawned by reference to this module)
def standin(connection, settings):
    """Logs each request it gets; query says what happens to it: ok, die, or sleep<seconds>."""
    time.sleep(settings.get("warm_s", 0))
    connection.send({"v": 1, "op": "ready", "pid": os.getpid(), "ready_ns": time.monotonic_ns()})
    while True:
        try:
            request = connection.recv()
        except EOFError:
            return
        started = time.monotonic_ns()
        with open(settings["log"], "a") as handle:
            handle.write("%d %d %s\n" % (os.getpid(), request["view_id"], "begin"))
        if request["query"] == "die":
            os._exit(3)
        if request["query"].startswith("sleep"):
            time.sleep(float(request["query"][5:]))
        with open(settings["log"], "a") as handle:
            handle.write("%d %d %s\n" % (os.getpid(), request["view_id"], "end"))
        connection.send({**{k: request[k] for k in ("v", "task_id", "view_id", "output_dir", "capture_sha256")},
                         "op": "view_result", "ok": True, "error_code": None, "log": "", "started_ns": started,
                         "finished_ns": time.monotonic_ns()})


def request(view, query="ok"):
    return {"v": 1, "op": "process_view", "task_id": "t", "view_id": view, "capture_dir": "c", "output_dir": "o%d" % view,
            "query": query, "capture_sha256": "s%d" % view, "captured_at_s": 1.0}


@pytest.fixture
def pools(tmp_path):
    made = []

    def make(count=2, settings=(), **options):
        pool = ViewPool(count, {"log": str(tmp_path / "log"), **dict(settings)}, target=standin, **options)
        made.append(pool)
        pool.start()
        return pool
    make.log = lambda: [line.split() for line in (tmp_path / "log").read_text().splitlines()] if (tmp_path / "log").exists() else []
    yield make
    for pool in made:
        pool.close()


def pids(pool):
    return [worker.process.pid for worker in pool.workers]


def alive(pool):
    return [pid for worker, pid in zip(pool.workers, pids(pool)) if worker.process.is_alive()]


def test_max_two_workers(pools):
    for count in (0, 3):
        with pytest.raises(ValueError):
            ViewPool(count, {})
    pool = pools(2)
    with ThreadPoolExecutor(2) as threads:
        replies = list(threads.map(lambda i: pool.process(request(i, "sleep0.3")), range(1, 7)))
    assert [r["view_id"] for r in replies] == list(range(1, 7))
    busy, most, per_worker = set(), 0, {}
    for pid, view, edge in pools.log():
        if edge == "begin":
            assert pid not in busy  # one view at a time per worker
            busy.add(pid)
        else:
            busy.discard(pid)
        most = max(most, len(busy))
        per_worker[pid] = per_worker.get(pid, 0) + 1
    assert most == 2 and len(per_worker) == 2 and len(pool.workers) == 2


def test_dead_worker_no_duplicate_request(pools):
    pool = pools(2)
    with pytest.raises(RuntimeError, match="vision pipeline failed"):
        pool.process(request(1, "die"))
    assert [(view, edge) for _, view, edge in pools.log()] == [("1", "begin")]  # not handed to the other worker
    with pytest.raises(RuntimeError):
        pool.process(request(2, "die"))
    with pytest.raises(RuntimeError):  # after a view was handed out there is no way back to the subprocess
        pool.process(request(3))
    assert [view for _, view, _ in pools.log()] == ["1", "2"] and alive(pool) == []


def test_view_timeout_reaps_that_worker(pools):
    pool = pools(1, view_timeout_s=.3)
    with pytest.raises(TimeoutError, match="vision pipeline timeout"):
        pool.process(request(1, "sleep30"))
    assert alive(pool) == []


def test_cancel_reaps_workers(pools):
    flag = threading.Event()
    pool = pools(2, cancelled=flag.is_set)
    with ThreadPoolExecutor(2) as threads:
        jobs = [threads.submit(pool.process, request(i, "sleep30")) for i in (1, 2)]
        while len(pools.log()) < 2:
            time.sleep(.01)
        flag.set()
        started = time.monotonic()
        for job in jobs:
            with pytest.raises(InterruptedError):
                job.result(10)
    assert time.monotonic() - started < 3 and alive(pool) == []
    with pytest.raises(InterruptedError):
        pool.process(request(3))


def test_not_ready_in_time_and_no_workers(pools):
    pool = pools(2, {"warm_s": 30}, ready_timeout_s=.3)
    started = time.monotonic()
    with pytest.raises(PoolNotReady):
        pool.process(request(1))
    assert .25 < time.monotonic() - started < 3 and pools.log() == []
    pool.close()
    assert alive(pool) == []
    with pytest.raises(PoolNotReady):  # the second thread of the round, after the first closed the pool
        pool.process(request(2))


def test_start_does_not_wait_for_warm(pools):
    started = time.monotonic()
    pools(2, {"warm_s": 30})
    assert time.monotonic() - started < 5


def test_no_worker_motion():
    """The worker module has no route to the agent or the camera, and warming calls nothing that sends."""
    source = Path(perception_worker.__file__).read_text()
    for word in ("local_bridge", "call_agent", "AgentBackend", "socket", "unitree", "capture_observation", "urlopen", "query_openai"):
        assert word not in source, word


# ---------------------------------------------------------------- off by default
def test_switch_defaults_off_and_bad_values_rejected(tmp_path):
    from r1_assistant import config
    base = json.loads((ROOT / "assistant/config/robot.json").read_text())
    assert base["search"]["worker_enabled"] is False and base["search"]["worker_count"] == 2
    path = tmp_path / "robot.json"
    path.write_text(json.dumps(base))
    assert config.load(path)["search"]["worker_enabled"] is False
    bad = {"worker_enabled": ["false", 0, None], "worker_count": [0, 3, 2.0, True],
           "worker_ready_timeout_s": [.5, 31, "10", True], "worker_view_timeout_s": [4, 121, None]}
    for key, values in bad.items():
        for value in values:
            path.write_text(json.dumps({**base, "search": {**base["search"], key: value}}))
            with pytest.raises(ValueError, match=key):
                config.load(path)


def test_runtime_passes_workers_only_when_enabled(tmp_path, monkeypatch):
    from r1_assistant import backends
    seen = []
    fake = SimpleNamespace(run_search=lambda query, **options: seen.append(options))
    monkeypatch.setattr(backends.importlib, "import_module", lambda name: fake)
    search = json.loads((ROOT / "assistant/config/robot.json").read_text())["search"]
    config = {"camera_lock": str(tmp_path / "camera.lock"), "hb_root": "/x", "runs_dir": "/x", "search_python": "p"}
    for enabled in (False, True):
        robot = backends.RobotBackends.__new__(backends.RobotBackends)
        robot.config = {**config, "search": {**search, "adapter_argv": "/a", "worker_enabled": enabled}}
        robot._search({"query": "q"}, threading.Event(), False)
    off, on = seen
    assert not [k for k in off if "worker" in k]
    assert {k: v for k, v in on.items() if "worker" in k} == {
        "perception_workers": 2, "worker_ready_timeout_s": 10, "worker_view_timeout_s": 120}


def test_server_command_unchanged_without_workers(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("s4c_server", APP / "experiments/r1_object_grounding/p5_voice_search/server.py")
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    commands = []

    def popen(command, **options):
        commands.append(command)
        raise RuntimeError("stop here")
    monkeypatch.setattr(server.subprocess, "Popen", popen)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-offline")
    for options in ({}, {"perception_workers": 0}, {"perception_workers": 2}):
        with pytest.raises(RuntimeError):
            server.run_search("cốc", adapter_argv="/a", output_root=tmp_path, **options)
    plain, zero, two = [[a for a in c if not a.startswith(str(tmp_path))] for c in commands]
    assert plain == zero and not [a for a in plain if "perception" in a]
    assert two == plain + ["--perception-workers", "2", "--perception-ready-timeout-s", "10", "--perception-view-timeout-s", "120"]


# ---------------------------------------------------------------- a whole search, P5 -> P4 -> workers
@pytest.fixture(scope="module")
def lab(tmp_path_factory):
    if bench_bbox.cv2_python() is None:
        pytest.skip("needs an interpreter with cv2")
    made = bench.Lab(tmp_path_factory.mktemp("s4c"), bench_bbox.cv2_python(), head_ms=100, body_ms=200)
    yield made
    made.close()


def ground(name):
    return next(c for c in bench_bbox.CASES if c["id"] == name)["ground"]


def clean(run):
    assert run["leftovers"] == []


def logs(run):
    return json.loads((run["run"] / "result.json").read_text())


def selected(run):
    return [e["observation_id"] for e in run["events"] if e["state"] == "LOOK_AND_POINT"]


def view_ids(run):
    found = {}
    for folder in sorted(run["run"].glob("view_???")):
        found[folder.name] = json.loads((folder / "bbox/observation.json").read_text())["observation_id"]
    return found


@needs_cv2
def test_pool_leaves_the_same_evidence_as_the_subprocess(lab):
    script = [(50, ground("not_found")), (50, ground("left"))]
    legacy, pool = lab.search("same_legacy", script, 0), lab.search("same_pool", script, 2)
    for key in ("status", "commands", "provider_calls"):
        assert legacy[key] == pool[key], key
    assert legacy["status"] == "found" and legacy["processes"] == 4 and pool["processes"] == 0
    assert pool["stats"]["not_ready"] == 0 and legacy["stats"] is None
    for view in ("view_001", "view_002"):
        a, b = legacy["run"] / view, pool["run"] / view
        replace = [(str(legacy["run"]), "<RUN>"), (str(pool["run"]), "<RUN>")]
        left, right = bench_bbox.snapshot(a, replace), bench_bbox.snapshot(b, replace)
        for files in (left, right):  # the capture directory is a new /tmp name on every capture
            files.pop("resolved_config.json", None)
            files.pop("bbox/resolved_config.json", None)
        for name in ("pipeline.json", "bbox/result.json", "bbox/observation.json", "geometry.json", "target.json", "camera_ray.json"):
            assert bench_bbox.differences(left.get(name), right.get(name)) == [], (view, name)
        assert set(left) == set(right)
    for run in (legacy, pool):
        clean(run)


@needs_cv2
def test_capture_order_beats_completion_order(lab):
    """Both views select; the first answers 1.5 s late, so the second finishes first. The first is still the one used."""
    run = lab.search("order", [(1500, ground("centre")), (20, ground("left"))], 2)
    assert run["status"] == "found" and run["provider_calls"] == 2
    finished = [v["view_id"] for v in sorted(run["stats"]["views"], key=lambda v: v["done_ms"])]
    assert finished == [2, 1]
    assert selected(run) == [view_ids(run)["view_001"]]
    head = [c for c in run["commands"] if c[0] == "move_head"]
    assert [c[1] for c in head][:2] == [25, -25]
    # no action before both answers are in
    assert [t for m, _, t in run["command_times"] if m == "execute_target"][0] >= max(end for _, end in run["spans"])
    clean(run)


@needs_cv2
def test_ask_precedes_selection(lab):
    run = lab.search("ask", [(800, ground("centre")), (20, ground("ask"))], 2)
    assert run["status"] == "needs_clarification" and run["provider_calls"] == 2
    assert not [c for c in run["commands"] if c[0] == "execute_target"]
    clean(run)


@needs_cv2
def test_cancel_reaps_workers_in_a_search(lab):
    cancel = threading.Event()
    real, out = lab.server.subprocess.Popen, []

    def popen(*args, **options):
        process = real(*args, **options)

        def watch():
            while len(lab.provider.spans) < 2 and process.poll() is None:
                time.sleep(.02)
            out.append(time.monotonic())
            lab.server.ACTIVE["cancel"].touch()
        threading.Thread(target=watch, daemon=True).start()
        return process
    lab.server.subprocess.Popen = popen
    try:
        run = lab.search("cancel", [(8000, ground("centre")), (8000, ground("centre"))], 2, cancel=cancel)
    finally:
        lab.server.subprocess.Popen = real
    assert run["status"] == "cancelled" and run["provider_calls"] == 2
    assert run["started_s"] + run["wall_ms"] / 1000 - out[0] < 4  # not the 8 s of the answers
    assert [c[0] for c in run["commands"]][-1] == "stop" and "execute_target" not in [c[0] for c in run["commands"]]
    assert run["events"][-1]["state"] == "STOP"
    clean(run)


@needs_cv2
@pytest.mark.parametrize("fault,reason", [("pose", "adapter pose differs from capture encoder"), ("hash", "")])
def test_staged_pose_and_hash_still_checked(lab, fault, reason):
    lab.agent.fault = fault
    try:
        run = lab.search("fault_" + fault, [(20, ground("centre"))], 2)
    finally:
        lab.agent.fault = None
    assert run["status"] == "failed" and reason in logs(run)["reason"]
    assert not [c for c in run["commands"] if c[0] == "execute_target"]
    if fault == "hash":  # the capture does not match its record: no paid request
        assert run["provider_calls"] == 0
    clean(run)


@needs_cv2
def test_provider_error_in_a_worker_is_not_retried(lab):
    run = lab.search("error", [(20, 500), (20, 500)], 2)
    assert run["status"] == "failed" and "vision pipeline failed" in logs(run)["reason"]
    assert run["provider_calls"] == 2 and run["processes"] == 0  # one per captured view, no subprocess retry
    assert "fake provider" not in (run["run"] / "view_001.log").read_text() and "Traceback" in (run["run"] / "view_001.log").read_text()
    clean(run)


@needs_cv2
def test_slow_warm_falls_back_to_the_subprocess(lab):
    lab.sim = (0, 0, 8000)
    try:
        run = lab.search("fallback", [(20, ground("not_found")), (20, ground("left"))], 2, worker_ready_timeout_s=1)
    finally:
        lab.sim = (0, 0, 0)
    assert run["status"] == "found" and run["provider_calls"] == 2 and run["processes"] == 4
    assert run["stats"]["not_ready"] >= 1 and run["stats"]["views"] == []
    clean(run)


@needs_cv2
def test_the_bench_runs_and_agrees(tmp_path):
    ctx = SimpleNamespace(variants=list(bench.VARIANTS), pairs=4, seed=3, out=tmp_path, guard=None, grounding_ms=100,
                          head_ms=100, sim_pipeline_ms=0, sim_bbox_ms=0)
    result = bench.run(ctx)
    checks = result["checks"]
    assert not result["unequal"] and checks["pairs_equal"] == 4
    assert checks["pipeline_and_bbox_processes"]["pool"] == 0 and checks["leftover_processes"] == 0
    assert checks["blocked_network_attempts"] == 0 and checks["fallbacks_to_subprocess"] == 0
