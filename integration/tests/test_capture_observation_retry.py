"""capture_observation.py retries the VideoHub RPC in-process (2026-12-14 fix).

Robot evidence: GetImageSample returned code 3104 (RPC timeout at 0.5 s) in
2/24 fresh processes that also subscribed to rt/lowstate, 0/52 without it; six
voice searches since 2026-12-08 failed on three back-to-back captures. These tests
use a fake unitree_sdk2py; they check the retry contract, not robot timing.
"""
import importlib.util
import json
from pathlib import Path
import sys
import threading
import time
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = [ROOT / 'object_search/agent/capture_observation.py',
           ROOT / 'assistant/app/agent/capture_observation.py']
JPEG = b'\xff\xd8' + b'x' * 64 + b'\xff\xd9'


class FakeMotor:
    q = 0.01
    dq = 0.0


class FakeMessage:
    tick = 1
    motor_state = [FakeMotor() for _ in range(35)]
    imu_state = types.SimpleNamespace(quaternion=[1., 0., 0., 0.], gyroscope=[0., 0., 0.])


def fake_sdk(replies):
    """Install fake SDK modules; replies is a list of (code, bytes) per RPC."""
    stop = threading.Event()
    calls = []

    class ChannelSubscriber:
        def __init__(self, topic, kind):
            self.topic = topic

        def Init(self, callback, depth):
            def run():
                while not stop.is_set():
                    callback(FakeMessage())
                    time.sleep(.002)
            threading.Thread(target=run, daemon=True).start()

    class VideoClient:
        def SetTimeout(self, value):
            self.timeout = value

        def Init(self):
            pass

        def GetImageSample(self):
            calls.append(self.timeout)
            code, data = replies[min(len(calls) - 1, len(replies) - 1)]
            return code, list(data)

    channel = types.ModuleType('unitree_sdk2py.core.channel')
    channel.ChannelFactoryInitialize = lambda domain, interface: None
    channel.ChannelSubscriber = ChannelSubscriber
    dds = types.ModuleType('unitree_sdk2py.idl.unitree_hg.msg.dds_')
    dds.LowState_ = object
    video = types.ModuleType('unitree_sdk2py.go2.video.video_client')
    video.VideoClient = VideoClient
    modules = {'unitree_sdk2py': types.ModuleType('unitree_sdk2py'),
               'unitree_sdk2py.core': types.ModuleType('unitree_sdk2py.core'),
               'unitree_sdk2py.core.channel': channel,
               'unitree_sdk2py.idl': types.ModuleType('unitree_sdk2py.idl'),
               'unitree_sdk2py.idl.unitree_hg': types.ModuleType('unitree_sdk2py.idl.unitree_hg'),
               'unitree_sdk2py.idl.unitree_hg.msg': types.ModuleType('unitree_sdk2py.idl.unitree_hg.msg'),
               'unitree_sdk2py.idl.unitree_hg.msg.dds_': dds,
               'unitree_sdk2py.go2': types.ModuleType('unitree_sdk2py.go2'),
               'unitree_sdk2py.go2.video': types.ModuleType('unitree_sdk2py.go2.video'),
               'unitree_sdk2py.go2.video.video_client': video}
    return modules, calls, stop


def load(path):
    spec = importlib.util.spec_from_file_location('capture_observation_under_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CaptureRetryTest(unittest.TestCase):
    def run_capture(self, path, replies, out, extra=()):
        modules, calls, stop = fake_sdk(replies)
        argv = ['capture_observation.py', '--output-dir', str(out),
                '--rpc-retry-gap-s', '0', *extra]
        try:
            with mock.patch.dict(sys.modules, modules), mock.patch.object(sys, 'argv', argv), \
                    mock.patch('sys.stdout'):
                load(path).main()
        finally:
            stop.set()
        return calls

    def test_mirrors_are_identical(self):
        self.assertEqual(SCRIPTS[0].read_text(), SCRIPTS[1].read_text())

    def test_timeout_then_jpeg_succeeds_and_records_attempts(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'cap'
            calls = self.run_capture(SCRIPTS[0], [(3104, b''), (0, JPEG)], out)
            record = json.loads((out / 'capture.json').read_text())
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], 1.5)  # default RPC timeout raised from 0.5 s
        self.assertEqual([a['code'] for a in record['rpc_attempts']], [3104, 0])
        self.assertTrue(record['rpc_attempts'][-1]['complete_jpeg'])
        # State bracketing must still hold for the successful attempt.
        self.assertIsNotNone(record['state_before_rpc'])
        self.assertIsNotNone(record['state_after_rpc'])
        self.assertLessEqual(record['state_before_rpc']['received_monotonic_s'], record['rpc_start_monotonic_s'])
        self.assertGreaterEqual(record['state_after_rpc']['received_monotonic_s'], record['rpc_end_monotonic_s'])

    def test_all_attempts_fail_with_codes_and_agent_marker(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'cap'
            with self.assertRaises(RuntimeError) as ctx:
                self.run_capture(SCRIPTS[0], [(3104, b''), (0, b'\xff\xd8trunc'), (3104, b'')], out)
            self.assertFalse(out.exists())
        message = str(ctx.exception)
        # robot_agent.py retries only on this marker text.
        self.assertIn('camera did not return a complete JPEG', message)
        self.assertIn('3 RPC attempt', message)
        self.assertIn('3104', message)

    def test_invalid_retry_settings_rejected(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit):
                self.run_capture(SCRIPTS[0], [(0, JPEG)], Path(tmp) / 'cap', ('--rpc-attempts', '0'))

    def test_agent_marker_and_spaced_retries(self):
        for base in ('object_search/agent', 'assistant/app/agent'):
            text = (ROOT / base / 'robot_agent.py').read_text()
            self.assertIn("'camera did not return a complete JPEG' not in process.stderr", text)
            self.assertIn('if attempt:time.sleep(1.)', text)

    def test_voice_answer_names_camera(self):
        text = (ROOT / 'assistant/app/experiments/r1_object_grounding/p5_voice_search/server.py').read_text()
        self.assertIn("if 'camera did not return a complete JPEG' in reason:", text)


if __name__ == '__main__':
    unittest.main()
