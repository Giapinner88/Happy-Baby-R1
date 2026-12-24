"""S4c: two warm perception workers inside one P4 search. One view after the other, one provider call per view, reaping and replacement.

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
from perception_worker import ViewPool  # noqa: E402

needs_cv2 = pytest.mark.skipif(bench_bbox.cv2_python() is None, reason="needs an interpreter with cv2, numpy and PIL")


# ---------------------------------------------------------------- stand-in workers (spawned by reference to this module)
def standin(connection, settings):
    """Logs each request it gets; query says what happens to it: ok, die, or sleep<seconds>. settings["stillborn"] is a
    directory of files: each start uses one up and dies before it is ready."""
    for token in sorted(Path(settings["stillborn"]).iterdir()) if "stillborn" in settings else ():
        try:
            token.unlink()
        except FileNotFoundError:  # the other worker took it
            continue
        os._exit(4)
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
    with pytest.raises(RuntimeError):  # a worker lost with a view is not replaced
        pool.process(request(3))
    assert pool.stats["replaced"] == 0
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


def test_workers_that_never_get_ready_give_a_clear_error_in_bounded_time(pools):
    pool = pools(2, {"warm_s": 30}, ready_timeout_s=.3, view_timeout_s=.5)
    first = pids(pool)
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="perception workers did not start"):
        pool.process(request(1))
    assert .75 < time.monotonic() - started < 4 and pools.log() == []
    assert pool.stats["replaced"] == 0 and pids(pool) == first  # living workers are never replaced
    pool.close()
    assert alive(pool) == []
    with pytest.raises(RuntimeError, match="perception pool is closed"):  # the second thread of the round
        pool.process(request(2))


def test_a_start_slower_than_the_ready_time_is_waited_for(pools):
    pool = pools(2, {"warm_s": 1.5}, ready_timeout_s=.3, view_timeout_s=20)
    first = pids(pool)
    assert pool.process(request(1))["ok"] and pool.stats["replaced"] == 0 and pids(pool) == first


@pytest.mark.parametrize("deaths", [1, 2, 3, 4])
def test_a_worker_that_dies_before_a_view_is_replaced_within_the_budget(pools, tmp_path, deaths):
    tokens = tmp_path / "stillborn"
    tokens.mkdir()
    for number in range(deaths):
        (tokens / str(number)).touch()
    pool = pools(2, {"stillborn": str(tokens)})
    if deaths == 4:  # two workers and two replacements
        with pytest.raises(RuntimeError, match="perception workers did not start"):
            pool.process(request(1))
        assert pools.log() == []
        return
    for view in (1, 2, 3):
        assert pool.process(request(view))["view_id"] == view
    assert [view for _, view, edge in pools.log() if edge == "begin"] == ["1", "2", "3"]


def test_an_idle_worker_that_dies_is_replaced_and_no_view_is_lost(pools):
    pool = pools(1)
    pool.process(request(1))
    pool.workers[0].process.kill()
    pool.workers[0].process.join(5)
    assert pool.process(request(2))["view_id"] == 2 and pool.stats["replaced"] == 1
    assert [view for _, view, edge in pools.log() if edge == "begin"] == ["1", "2"]


def test_a_worker_that_cannot_be_started_is_a_clear_error(monkeypatch, tmp_path):
    def refuse(name):
        raise OSError("no more processes")
    monkeypatch.setattr(perception_worker.multiprocessing, "get_context", refuse)
    pool = ViewPool(2, {"log": str(tmp_path / "log")}, target=standin)
    with pytest.raises(RuntimeError, match="perception workers did not start"):  # process() starts an unstarted pool
        pool.process(request(1))
    pool.close()


def test_start_does_not_wait_for_warm(pools):
    started = time.monotonic()
    pools(2, {"warm_s": 30})
    assert time.monotonic() - started < 5


def test_no_worker_motion():
    """The worker module has no route to the agent or the camera, and warming calls nothing that sends."""
    source = Path(perception_worker.__file__).read_text()
    for word in ("local_bridge", "call_agent", "AgentBackend", "socket", "unitree", "capture_observation", "urlopen", "query_openai"):
        assert word not in source, word


# ---------------------------------------------------------------- configuration
def test_worker_settings_are_checked(tmp_path):
    from r1_assistant import config
    base = json.loads((ROOT / "assistant/config/robot.json").read_text())
    assert base["search"]["worker_count"] == 2
    path = tmp_path / "robot.json"
    path.write_text(json.dumps(base))
    assert config.load(path)["search"] == base["search"]
    bad = {"worker_count": [0, 3, 2.0, True],
           "worker_ready_timeout_s": [.5, 31, "10", True], "worker_view_timeout_s": [4, 121, None]}
    for key, values in bad.items():
        for value in values:
            path.write_text(json.dumps({**base, "search": {**base["search"], key: value}}))
            with pytest.raises(ValueError, match=key):
                config.load(path)


def test_runtime_passes_the_worker_settings(tmp_path, monkeypatch):
    from r1_assistant import backends
    seen = []
    fake = SimpleNamespace(run_search=lambda query, **options: seen.append(options) or {})
    monkeypatch.setattr(backends.importlib, "import_module", lambda name: fake)
    search = json.loads((ROOT / "assistant/config/robot.json").read_text())["search"]
    config = {"camera_lock": str(tmp_path / "camera.lock"), "hb_root": "/x", "runs_dir": "/x", "search_python": "p"}
    old = {k: v for k, v in search.items() if not k.startswith("worker_")}  # a deployed file from before these keys
    for settings in ({**search, "worker_count": 1, "worker_ready_timeout_s": 20}, old):
        robot = backends.RobotBackends.__new__(backends.RobotBackends)
        robot.config = {**config, "search": {**settings, "adapter_argv": "/a"}}
        robot._search({"query": "q"}, threading.Event(), False)
    assert [{k: v for k, v in options.items() if "worker" in k} for options in seen] == [
        {"perception_workers": 1, "worker_ready_timeout_s": 20, "worker_view_timeout_s": 120},
        {"perception_workers": 2, "worker_ready_timeout_s": 10, "worker_view_timeout_s": 120}]


def test_server_command_always_names_the_workers(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("s4c_server", APP / "experiments/r1_object_grounding/p5_voice_search/server.py")
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    commands = []

    def popen(command, **options):
        commands.append(command)
        raise RuntimeError("stop here")
    monkeypatch.setattr(server.subprocess, "Popen", popen)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-offline")
    for options in ({}, {"perception_workers": 1, "worker_view_timeout_s": 60}):
        with pytest.raises(RuntimeError):
            server.run_search("cốc", adapter_argv="/a", output_root=tmp_path, **options)
    assert [c[c.index("--perception-workers"):][:6] for c in commands] == [
        ["--perception-workers", count, "--perception-ready-timeout-s", "10", "--perception-view-timeout-s", view]
        for count, view in (("2", "120"), ("1", "60"))]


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
def test_a_search_leaves_the_evidence_of_every_view(lab):
    run = lab.search("evidence", [(50, ground("not_found")), (50, ground("left"))])
    assert run["status"] == "found" and run["processes"] == 0 and run["provider_calls"] == 2
    assert run["stats"]["replaced"] == 0 and sorted(v["view_id"] for v in run["stats"]["views"]) == [1, 2]
    for view, names in (("view_001", ()), ("view_002", ("geometry.json", "target.json", "camera_ray.json"))):
        for name in ("pipeline.json", "stages.json", "command.txt", "bbox/result.json", "bbox/observation.json", *names):
            assert (run["run"] / view / name).exists(), (view, name)
        assert (run["run"] / (view + ".log")).exists()
        assert "--inline-bbox" not in (run["run"] / view / "command.txt").read_text()
    clean(run)


@needs_cv2
def test_the_first_view_with_the_object_ends_the_scan(lab):
    """Its answer takes 1.5 s. Meanwhile the robot stands still and takes no other picture; then it points from this view."""
    run = lab.search("order", [(1500, ground("centre")), (20, ground("left"))])
    assert run["status"] == "found" and run["provider_calls"] == 1
    assert selected(run) == [view_ids(run)["view_001"]] and len(view_ids(run)) == 1
    assert [c[0] for c in run["commands"]] == ["rest_arms", "capture", "execute_target", "stop"]
    # no action before the answer is in
    assert [t for m, _, t in run["command_times"] if m == "execute_target"][0] >= run["spans"][0][1]
    clean(run)


@needs_cv2
def test_a_view_without_the_object_is_answered_before_the_waist_turns(lab):
    """The front first, then the waist; the answers decide in the order of the pictures, each before the next motion."""
    run = lab.search("in_turn", [(600, ground("not_found")), (20, ground("left")), (20, ground("centre"))])
    assert run["status"] == "found" and run["provider_calls"] == 2
    assert selected(run) == [view_ids(run)["view_002"]]
    turns = [(value, t) for m, value, t in run["command_times"] if m == "move_waist"]
    assert turns[0][0] == 60 and turns[0][1] >= run["spans"][0][1]
    # the object is 82 deg to the side: the waist goes on to it and leaves the head 5 deg of room, without a step
    assert 60 < turns[1][0] < 65 and len(turns) == 2 and "move_body" not in [c[0] for c in run["commands"]]
    clean(run)


@needs_cv2
@pytest.mark.parametrize("before", [0, 1])
def test_a_question_ends_the_scan_without_a_gesture(lab, before):
    """The view that needs a question is the last one: a later view may not select one of the two by itself."""
    run = lab.search("ask%d" % before, [(20, ground("not_found"))] * before + [(20, ground("ask")), (20, ground("centre"))])
    assert run["status"] == "needs_clarification" and run["provider_calls"] == before + 1
    assert not [c for c in run["commands"] if c[0] == "execute_target"]
    clean(run)


@needs_cv2
def test_cancel_reaps_workers_in_a_search(lab):
    cancel = threading.Event()
    real, out = lab.server.subprocess.Popen, []

    def popen(*args, **options):
        process = real(*args, **options)

        def watch():
            while not lab.provider.spans and process.poll() is None:
                time.sleep(.02)
            out.append(time.monotonic())
            lab.server.ACTIVE["cancel"].touch()
        threading.Thread(target=watch, daemon=True).start()
        return process
    lab.server.subprocess.Popen = popen
    try:
        run = lab.search("cancel", [(8000, ground("centre")), (8000, ground("centre"))], cancel=cancel)
    finally:
        lab.server.subprocess.Popen = real
    assert run["status"] == "cancelled" and run["provider_calls"] == 1  # and no second view is asked for
    assert run["started_s"] + run["wall_ms"] / 1000 - out[0] < 4  # not the 8 s of the answers
    assert [c[0] for c in run["commands"]][-1] == "stop" and "execute_target" not in [c[0] for c in run["commands"]]
    assert run["events"][-1]["state"] == "STOP"
    clean(run)


@needs_cv2
@pytest.mark.parametrize("fault,reason", [("pose", "adapter pose differs from capture encoder"), ("hash", "")])
def test_staged_pose_and_hash_still_checked(lab, fault, reason):
    lab.agent.fault = fault
    try:
        run = lab.search("fault_" + fault, [(20, ground("centre"))])
    finally:
        lab.agent.fault = None
    assert run["status"] == "failed" and reason in logs(run)["reason"]
    assert not [c for c in run["commands"] if c[0] == "execute_target"]
    if fault == "hash":  # the capture does not match its record: no paid request
        assert run["provider_calls"] == 0
    clean(run)


@needs_cv2
def test_provider_error_in_a_worker_is_not_retried(lab):
    run = lab.search("error", [(20, 500), (20, 500)])
    assert run["status"] == "failed" and "vision pipeline failed" in logs(run)["reason"]
    assert run["provider_calls"] == 1 and run["processes"] == 0  # no retry, and no other view: the search says that it failed
    assert "fake provider" not in (run["run"] / "view_001.log").read_text() and "Traceback" in (run["run"] / "view_001.log").read_text()
    clean(run)


@needs_cv2
def test_a_worker_that_dies_while_warming_does_not_stop_the_search(lab):
    lab.worker_dies.touch()
    run = lab.search("one_dies", [(20, ground("not_found")), (20, ground("left"))])
    assert not lab.worker_dies.exists()
    assert run["status"] == "found" and run["provider_calls"] == 2 and run["processes"] == 0
    clean(run)


@needs_cv2
def test_workers_that_never_warm_fail_the_search_without_a_paid_request_or_a_gesture(lab):
    lab.sim_worker_ms = 20000
    try:
        run = lab.search("never_warm", [(20, ground("centre"))], worker_ready_timeout_s=1,
                         worker_view_timeout_s=5)
    finally:
        lab.sim_worker_ms = 0
    assert run["status"] == "failed" and "perception workers did not start" in logs(run)["reason"]
    assert run["provider_calls"] == 0 and run["wall_ms"] < 12000
    assert not [c for c in run["commands"] if c[0] == "execute_target"]
    clean(run)


@needs_cv2
def test_an_answer_to_a_question_uses_the_saved_view_without_workers_or_provider(lab):
    asked = lab.search("question", [(20, ground("ask"))])
    assert asked["status"] == "needs_clarification"
    run = lab.search("answer", [], query="bên trái", follow_up=True)
    assert run["status"] == "found", logs(run)
    assert run["provider_calls"] == 0 and (run["run"] / "cached_bbox.log").stat().st_size
    assert not [c for c in run["commands"] if c[0] == "capture"] and [c for c in run["commands"] if c[0] == "execute_target"]
    assert json.loads((run["run"] / "cached_bbox/result.json").read_text())["api"]["api_called"] is False
    assert run["processes"] == 1  # pipeline.py --bbox-run plans the target; the bbox stage is a call
    clean(run)


@needs_cv2
def test_the_bench_runs_and_agrees(tmp_path):
    ctx = SimpleNamespace(pairs=4, seed=3, out=tmp_path, guard=None, grounding_ms=100, head_ms=100, sim_worker_ms=0)
    result = bench.run(ctx)
    assert result["ok"] and not result["wrong"] and result["checks"]["runs"] == 4
