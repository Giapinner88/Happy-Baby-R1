"""The walk finds its camera open and its depth model loaded: the real camera worker with a stand-in SDK, no robot, no GPU."""
import importlib
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

BASE = Path(__file__).resolve().parents[2] / "assistant"
APP = BASE / "app"
for folder in (APP, APP / "experiments/r1_object_grounding/p6_robot_local", BASE / "runtime"):
    sys.path.insert(0, str(folder))
runtime = importlib.import_module("runtime")
from r1_assistant import backends  # noqa: E402

SDK = {
    "core/channel.py": """
import threading, time, types
def ChannelFactoryInitialize(domain, interface): time.sleep(.3)   # opening is the slow part
class ChannelSubscriber:
    def __init__(self, topic, kind): pass
    def Init(self):   # no callback: one per message loses pictures on the robot
        import os
        self.tick, self.silent = 0, os.path.exists(os.environ['FAKE'] + '/no_state')
        if not self.silent: open(os.environ['FAKE'] + '/state', 'a').write('x')
    def Read(self, timeout=None):
        if self.silent:
            time.sleep(timeout); return None
        time.sleep(.002)
        self.tick += 1
        motor = [types.SimpleNamespace(q=.01 * i, dq=0.) for i in range(35)]
        return types.SimpleNamespace(tick=self.tick, motor_state=motor, imu_state=types.SimpleNamespace(quaternion=[1., 0., 0., 0.], gyroscope=[0., 0., 0.]))
""",
    "go2/video/video_client.py": """
import os
class VideoClient:
    def SetTimeout(self, s): pass
    def Init(self): pass
    def GetImageSample(self):
        open(os.environ['FAKE'] + '/pictures', 'a').write('x')
        if os.path.exists(os.environ['FAKE'] + '/no_picture'): return 3104, None
        return 0, b'\\xff\\xd8picture\\xff\\xd9'
""",
    "idl/unitree_hg/msg/dds_.py": "LowState_ = None\n",
}


class OpenCamera(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        for name, text in SDK.items():
            path = self.dir / "unitree_sdk2py" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        for path in [self.dir / "unitree_sdk2py", *(p for p in (self.dir / "unitree_sdk2py").rglob("*") if p.is_dir())]:
            (path / "__init__.py").touch()
        environment = mock.patch.dict("os.environ", {"PYTHONPATH": str(self.dir), "FAKE": str(self.dir)})
        environment.start()
        self.addCleanup(environment.stop)
        self.config = {"sensor_worker": "sensor/camera_shadow_worker.py", "interface": "lo", "capture_rpc_timeout_s": .1, "camera_hz": 6., "rolling": {}}
        self.spare = runtime.SpareCamera()
        patch = mock.patch.object(runtime, "SPARE", self.spare)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.spare.close)
        self.cancel = threading.Event()

    def wait(self, condition, limit_s=5.):
        end = time.monotonic() + limit_s
        while not condition():
            self.assertLess(time.monotonic(), end)
            time.sleep(.01)

    def keep(self):
        self.spare.keep(runtime.sensor_command(self.config))
        self.wait(lambda: self.spare.child is not None)
        return self.spare.child

    def sensor(self):
        """A Sensor as the walk opens it, and one picture with its pose from it."""
        frames, poses = runtime.LatestSlot(1 << 20), runtime.LatestSlot(1 << 16)
        with (self.dir / "sensor.log").open("w") as log:
            began = time.monotonic()
            sensor = runtime.Sensor(self.config, frames, poses, self.cancel, log, None, threading.Event())
            opened = time.monotonic() - began
            try:
                header, jpeg = runtime.wait_seed_frame(frames, self.cancel)
                self.wait(lambda: "pose_sync" in runtime.attach_pose(header, json.loads((poses.read() or (0, "[]"))[1])))
                header = runtime.attach_pose(header, json.loads(poses.read()[1]))
            finally:
                child = sensor.child
                sensor.close()
        self.assertGreaterEqual(header["local_requested_monotonic_s"], began + opened - .01)   # asked after the opening, never an older picture
        self.assertLessEqual(header["local_requested_monotonic_s"], header["remote_requested_monotonic_s"])
        self.assertEqual(jpeg, b"\xff\xd8picture\xff\xd9")
        pose = header["pose_sync"]
        self.assertLessEqual(pose["state_before_rpc"]["received_monotonic_s"], header["remote_requested_monotonic_s"])
        self.assertLess(pose["state_rpc_proxy_gap_s"], .05)
        return child, opened

    def test_the_walk_takes_the_open_camera_and_the_next_one_opens(self):
        child = self.keep()
        used, opened = self.sensor()
        self.assertIs(used, child)
        self.assertLess(opened, .25)
        self.wait(lambda: self.spare.child is not None)
        self.assertIsNot(self.spare.child, child)
        self.assertIsNotNone(child.returncode)

    def test_an_idle_camera_takes_no_picture_and_reads_no_state(self):
        self.keep()
        time.sleep(.3)
        self.assertEqual([(self.dir / name).exists() for name in ("pictures", "state")], [False, False])

    def test_without_a_spare_the_walk_opens_its_own_as_before(self):
        self.assertGreater(self.sensor()[1], .3)
        self.assertIsNone(self.spare.child)

    def test_the_check_before_the_search_leaves_the_camera_open(self):
        child = self.keep()
        command = runtime.sensor_command(self.config)
        self.assertEqual(self.spare.look(command), b"\xff\xd8picture\xff\xd9")
        self.assertIs(self.spare.child, child)
        self.assertFalse((self.dir / "state").exists())   # it stays idle
        self.assertIsNone(self.spare.look([*command, "--other"]))
        used, opened = self.sensor()                        # and the walk takes the very same one
        self.assertIs(used, child)
        self.assertLess(opened, .25)

    def test_the_check_opens_its_own_camera_without_a_working_spare(self):
        command = runtime.sensor_command(self.config)
        self.assertIsNone(self.spare.look(command))
        child = self.keep()
        (self.dir / "no_picture").touch()
        self.assertIsNone(self.spare.look(command))
        self.assertIsNotNone(child.poll())
        (self.dir / "no_picture").unlink()
        self.wait(lambda: self.spare.child is not None and self.spare.child is not child)   # the next one opens

    def test_the_inputs_are_checked_with_the_spare_or_with_an_own_camera(self):
        import cv2
        import numpy as np
        model = self.dir / "model"
        model.mkdir()
        for name in ("geometry.npz", "dac.engine", "reference_input.npy"):
            (model / name).touch()
        config = dict(self.config, model_dir=str(model), camera_lock=str(self.dir / "camera.lock"))
        jpeg, sizes, probes = cv2.imencode(".jpg", np.zeros((72, 128, 3), "uint8"))[1].tobytes(), [], []
        with mock.patch.object(runtime, "check_calibration", lambda _, wh: sizes.append(wh)), \
                mock.patch.object(runtime, "InputProbe", lambda *a: probes.append(1) or types.SimpleNamespace(image_wh=lambda: (1, 2), close=lambda: None)):
            with mock.patch.object(self.spare, "look", lambda command: jpeg):
                runtime.check_inputs(config, self.cancel)
            with mock.patch.object(self.spare, "look", lambda command: None):
                runtime.check_inputs(config, self.cancel)
            lease = __import__("voice_tools").claim_camera(config["camera_lock"])   # somebody else has the camera
            with self.assertRaises(BlockingIOError):
                runtime.check_inputs(config, self.cancel)
            lease.close()
        self.assertEqual((sizes, len(probes)), ([(128, 72), (1, 2)], 1))

    def test_a_dead_spare_is_replaced_by_an_own_camera(self):
        child = self.keep()
        child.kill()
        child.wait()
        self.assertIsNot(self.sensor()[0], child)

    def test_a_spare_without_picture_or_state_is_never_handed_out(self):
        for missing in ("no_picture", "no_state"):
            child = self.keep()
            (self.dir / missing).touch()
            self.assertIsNone(self.spare.take(runtime.sensor_command(self.config)))
            self.assertIsNotNone(child.returncode)
            (self.dir / missing).unlink()
            self.wait(lambda: self.spare.child is not None and self.spare.child is not child)

    def test_a_spare_for_other_settings_is_not_used(self):
        child = self.keep()
        self.config["capture_rpc_timeout_s"] = .2
        self.assertIsNot(self.sensor()[0], child)

    def test_close_leaves_no_camera_and_opens_none(self):
        child = self.keep()
        self.spare.close()
        self.spare.refill()
        time.sleep(.1)
        self.assertIsNotNone(child.returncode)
        self.assertIsNone(self.spare.child)


def fake_perception(config, frames, poses, observations, cancel, seed_path, seed_box, ready, *rest):
    ready.set()
    cancel.wait(20)


class LoadedModel(unittest.TestCase):
    CONFIG = {"rolling": {"max_total_commanded_m": 3., "max_duration_s": 95., "max_v_mps": .3}, "tracker": {"a": 1}}

    def setUp(self):
        patch = mock.patch.object(runtime, "perception", fake_perception)
        patch.start()
        self.addCleanup(patch.stop)
        self.loaded = runtime.Perception(json.loads(json.dumps(self.CONFIG)), "/tmp")
        self.addCleanup(self.loaded.close)

    def test_only_the_budgets_may_differ(self):
        self.assertTrue(self.loaded.ready.wait(20))
        config = json.loads(json.dumps(self.CONFIG))
        config["rolling"].update(max_total_commanded_m=1.2, max_duration_s=40.)
        self.assertTrue(self.loaded.fits(dict(config, rolling_legs_used=2)))
        self.assertFalse(self.loaded.fits(dict(config, tracker={"a": 2})))
        config["rolling"]["max_v_mps"] = .2
        self.assertFalse(self.loaded.fits(config))

    def test_a_closed_one_is_not_used_and_its_process_is_gone(self):
        self.loaded.close()
        self.assertFalse(self.loaded.worker.is_alive())
        self.assertFalse(self.loaded.fits(self.CONFIG))

    def test_little_memory_loads_after_the_search(self):
        with mock.patch.object(runtime, "available_mb", return_value=runtime.PRELOAD_MIN_MB - 1):
            self.assertIsNone(runtime.preload({"runs_dir": "/tmp"}))


class Ownership(unittest.TestCase):
    """Whatever ends the task, the process that loaded for it is used or closed."""

    def robot(self, found):
        robot = object.__new__(backends.RobotBackends)
        robot.config = {"mode": "execute", "approach_config": str(BASE / "config/approach.json")}
        robot._search = lambda *_, **__: dict({"status": found}, **({"action": {"look": None}} if found == "found" else {}))
        return robot

    def run_approach(self, found, during=lambda robot, cancel: None):
        robot, loaded, cancel, used = self.robot(found), mock.Mock(), threading.Event(), []
        profile = json.loads((BASE / "config/approach.json").read_text())
        profile["execute"] = True
        with tempfile.NamedTemporaryFile("w", suffix=".json") as file:
            file.write(json.dumps(profile))
            file.flush()
            robot.config.update(approach_config=file.name, search={"approach_search": True}, poll_s=.01)
            search = robot._search
            robot._search = lambda *a, **k: (during(robot, cancel), search(*a, **k))[1]

            class Manager:
                loaded = None
                def __init__(self, config, admit): pass
                def submit(self, payload):
                    used.append(self.loaded)
                    return 409, {"status": "busy", "reason": "x"}
            module = types.SimpleNamespace(validate_config=lambda c: None, Manager=Manager, preload=lambda c: loaded)
            with mock.patch.object(backends.importlib, "import_module", return_value=module):
                robot.run({"action": "approach", "query": "x"}, cancel, lambda *_: None)
        self.assertIsNone(robot.loaded)
        return loaded, used

    def test_the_round_gets_it(self):
        loaded, used = self.run_approach("found")
        self.assertEqual(used, [loaded])
        loaded.close.assert_not_called()

    def test_not_found_closes_it(self):
        loaded, used = self.run_approach("not_found_in_observed_views")
        self.assertEqual(used, [])
        loaded.close.assert_called_once_with()

    def test_a_cancel_during_the_search_closes_it(self):
        loaded, used = self.run_approach("found", lambda robot, cancel: cancel.set())
        self.assertEqual(used, [])
        loaded.close.assert_called_once_with()


class PointingWhileTheCameraCloses(unittest.TestCase):
    """The arm may start as soon as the legs are released; the task ends only after the camera and the depth worker are gone."""

    def approach(self, point, closing_s=.3, ends=True, execute=True, cancelled=False):
        seen, cancel = {}, threading.Event()

        class Manager:
            loaded = None

            def __init__(self, config, admit):
                self.cancel, self.began, self.state = threading.Event(), None, {"active": True, "state": "WAITING"}

            def submit(self, payload):
                def run():
                    time.sleep(.05)
                    if cancelled:
                        cancel.set()
                    self.state = {"active": True, "arrived": True, "state": "DONE", "reason": "estimated_visual_goal", "arrival_look": {"stamp": 1.}}
                    time.sleep(closing_s)
                    if ends:
                        self.state = {"active": False, "state": "STOPPED", "reason": "estimated_visual_goal", "looks": [1]}
                threading.Thread(target=run, daemon=True).start()
                return 202, {}

            def snapshot(self):
                return dict(self.state)
        robot = object.__new__(backends.RobotBackends)
        profile = dict(json.loads((BASE / "config/approach.json").read_text()), execute=execute)
        with tempfile.NamedTemporaryFile("w", suffix=".json") as file:
            file.write(json.dumps(profile))
            file.flush()
            robot.config = {"mode": "execute" if execute else "shadow", "approach_config": file.name, "poll_s": .01, "search": {}}
            robot.approach = robot.search = None

            def pointing(state, *_):
                seen.update(active=robot.approach.snapshot()["active"], look=state["arrival_look"])
                return point()
            robot._point = pointing
            module = types.SimpleNamespace(validate_config=lambda c: None, Manager=Manager)
            with mock.patch.object(backends.importlib, "import_module", return_value=module):
                try:
                    result = robot._approach({"action": "approach", "query": "x"}, cancel, lambda *_: None)
                except RuntimeError as exc:
                    result = exc
        return result, seen, robot

    def test_the_arm_starts_first_and_the_task_ends_last(self):
        result, seen, robot = self.approach(lambda: {"status": "pointed"})
        self.assertEqual(seen, {"active": True, "look": {"stamp": 1.}})
        self.assertFalse(robot.approach.snapshot()["active"])
        self.assertEqual((result["status"], result["active"], result["looks"]), ("estimated_goal", False, [1]))
        self.assertNotIn("arrived", result)
        self.assertEqual(result["approach_rounds"][0]["reason"], "estimated_visual_goal")

    def test_a_pointing_that_fails_still_waits_for_the_camera(self):
        def broken():
            raise RuntimeError("arm still owned")
        result, _, robot = self.approach(broken)
        self.assertEqual(str(result), "arm still owned")
        self.assertFalse(robot.approach.snapshot()["active"])

    def test_a_cancel_or_a_shadow_run_at_the_arrival_also_waits_for_the_camera(self):
        for options, status in ((dict(cancelled=True), "cancelled"), (dict(execute=False), "shadow")):
            result, seen, robot = self.approach(lambda: {"status": "pointed"}, **options)
            self.assertEqual((result["status"], result["active"], seen), (status, False, {}))
            self.assertFalse(robot.approach.snapshot()["active"])

    def test_a_camera_that_never_closes_is_reported(self):
        with mock.patch.object(backends.RobotBackends, "CLOSE_TIMEOUT_S", .05):
            result, _, _ = self.approach(lambda: {"status": "pointed"}, ends=False)
        self.assertIn("did not close", str(result))


if __name__ == "__main__":
    unittest.main()
