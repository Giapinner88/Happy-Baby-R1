"""YOLO uses the GPU engine only when it belongs to the model, and the CPU otherwise."""
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "assistant/app/experiments/r1_object_grounding/p4_search"))
import front_gate  # noqa: E402
import yolo_engine  # noqa: E402


@pytest.fixture
def model(tmp_path):
    (tmp_path / "yolo.onnx").write_bytes(b"model")
    (tmp_path / "yolo.engine").write_bytes(b"engine")
    record = {"onnx_sha256": yolo_engine.digest(tmp_path / "yolo.onnx"), "sha256": yolo_engine.digest(tmp_path / "yolo.engine")}
    (tmp_path / "yolo.engine.json").write_text(json.dumps(record))
    return tmp_path / "yolo.onnx"


class FakeEngine:
    def __init__(self, path):
        self.name = path.name

    def run(self, names, feed):
        return []


@pytest.fixture(autouse=True)
def no_sessions(monkeypatch):
    monkeypatch.setattr(front_gate, "_SESSION_CACHE", {})
    monkeypatch.setattr(yolo_engine, "SOCKET", Path("/nonexistent/yolo.sock"))


def session(detector):
    detector.warm_gpu().join()
    return front_gate._SESSION_CACHE.get((detector.model_path, "gpu"))


def test_engine_is_used_when_it_matches(model, monkeypatch):
    monkeypatch.setattr(yolo_engine, "EngineSession", FakeEngine)
    detector = front_gate.Yolo26Detector(model)
    engine = session(detector)
    assert engine.name == "yolo.engine"
    assert detector._get_session() is engine


@pytest.mark.parametrize("change", ["other model", "other engine", "engine fails", "no engine", "no record"])
def test_cpu_otherwise(model, monkeypatch, change):
    def fails(path):
        raise RuntimeError("CUDA error 2")
    monkeypatch.setattr(yolo_engine, "EngineSession", fails if change == "engine fails" else FakeEngine)
    if change == "other model":
        model.write_bytes(b"new model")
    elif change == "other engine":
        model.with_suffix(".engine").write_bytes(b"cut")
    elif change == "no engine":
        model.with_suffix(".engine").unlink()
    elif change == "no record":
        Path(str(model.with_suffix(".engine")) + ".json").unlink()
    assert session(front_gate.Yolo26Detector(model)) is None


SERVER = """
import sys
sys.path.insert(0, sys.argv[1])
import numpy as np
import yolo_engine
class Engine:
    def __init__(self, path): pass
    def run(self, names, feed):
        x = feed["pixel_values"]
        return [np.full((1, 300, 80), x.sum(), np.float32), x[:, :1, :300, :4].copy().reshape(1, 300, 4)]
yolo_engine.EngineSession = Engine
yolo_engine.serve(sys.argv[2], sys.argv[3])
"""


@pytest.fixture
def server(model, monkeypatch):
    path = model.parent / "yolo.sock"
    process = subprocess.Popen([sys.executable, "-c", SERVER, str(Path(yolo_engine.__file__).parent), str(model), str(path)],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert process.stdout.readline().startswith(b"YOLO is ready")
    monkeypatch.setattr(yolo_engine, "SOCKET", path)
    yield process
    process.kill()
    process.wait()
    process.stdin.close()
    process.stdout.close()


def test_search_uses_the_waiting_process(model, server):
    x = np.random.default_rng(0).random(yolo_engine.INPUT, np.float32)
    first, second = yolo_engine.RemoteSession(model), session(front_gate.Yolo26Detector(model))
    assert isinstance(second, yolo_engine.RemoteSession)
    for remote in (first, second, first):
        scores, boxes = remote.run(None, {"pixel_values": x})
        assert scores.shape == (1, 300, 80) and np.allclose(scores, x.sum())
        assert np.array_equal(boxes[0], x[0, 0, :300, :4])


def test_the_process_ends_with_its_parent(server):
    server.stdin.close()
    server.wait(5)
    assert not yolo_engine.SOCKET.exists()


HANGS = SERVER.replace("        x = feed", """        import threading, time
        self.lock = getattr(self, "lock", None) or threading.Lock()
        with self.lock:
            if yolo_engine.Path(sys.argv[2]).with_name("hang").exists():
                time.sleep(60)
            if yolo_engine.Path(sys.argv[2]).with_name("fail").exists():
                raise RuntimeError("CUDA error 999")
        x = feed""").replace("yolo_engine.serve(", "yolo_engine.BEAT_S = .1; yolo_engine.serve(")


@pytest.mark.parametrize("trouble", ["hang", "fail"])
def test_the_real_process_shows_that_its_engine_works_and_is_replaced_when_it_does_not(model, monkeypatch, trouble):
    """The real server with a fake engine: it still takes connections when the engine hangs, so only a picture proves anything."""
    sys.path.insert(0, str(ROOT / "assistant/runtime"))
    import time
    from r1_assistant import cli
    from test_waist_scan import wait_for
    path = model.with_name("yolo.sock")
    assert cli.Yolo.BEAT == Path("/run/hb-approach/yolo.sock").with_suffix(".beat")
    for name, value in (("BEAT", path.with_suffix(".beat")), ("HUNG_S", 1.), ("RESTART_S", 0.)):
        monkeypatch.setattr(cli.Yolo, name, value)
    started = []

    def start(config):
        started.append(subprocess.Popen([sys.executable, "-c", HANGS, str(Path(yolo_engine.__file__).parent), str(model), str(path)], stdin=subprocess.PIPE))
        return started[-1]

    def works():
        try:
            return yolo_engine.RemoteSession(model, path).run(None, {"pixel_values": np.zeros(yolo_engine.INPUT, np.float32)})
        except OSError:
            return None
    yolo = cli.Yolo({}, start)
    try:
        assert wait_for(lambda: yolo.tick(None) or yolo.beat, 10) and works()
        end = time.monotonic() + 1.5
        while time.monotonic() < end:
            yolo.tick("approach")
            time.sleep(.02)
        assert len(started) == 1
        model.with_name(trouble).touch()
        assert wait_for(lambda: yolo.tick(None) or started[0].poll() is not None, 5)
        model.with_name(trouble).unlink()
        assert wait_for(lambda: yolo.tick(None) or len(started) == 2 and yolo.beat, 10) and works()     # the socket of the dead one is no hindrance
        assert started[1].poll() is None
    finally:
        yolo.close()
        for process in started:
            process.kill()
            process.wait()


def test_another_model_is_not_used(model, server):
    model.write_bytes(b"new model")
    assert session(front_gate.Yolo26Detector(model)) is None


def test_cpu_takes_over_when_the_process_dies(model, server):
    detector = front_gate.Yolo26Detector(model)
    assert session(detector) is not None
    server.kill()
    server.wait()

    class Cpu:
        def run(self, names, feed):
            return [np.zeros((1, 300, 80), np.float32), np.zeros((1, 300, 4), np.float32)]
    front_gate._SESSION_CACHE[(detector.model_path, detector.threads)] = Cpu()
    assert detector.detect(np.zeros((640, 640, 3), np.uint8), "cup", image_id="i", turn_id="t") == []
    assert (detector.model_path, "gpu") not in front_gate._SESSION_CACHE
