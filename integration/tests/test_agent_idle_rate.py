"""The agent reads fewer robot states while nothing is asked of it, and at once the full rate again."""
import importlib
import math
from pathlib import Path
import sys
import threading
import time
import types

import pytest

APP = Path(__file__).resolve().parents[2] / "assistant/app"
sys.path[:0] = [str(APP / "agent"), str(APP / "agent/target_control"), str(APP)]
agent_module = importlib.import_module("robot_agent")


@pytest.fixture
def reader(monkeypatch):
    reads, stop = [], threading.Event()

    class Subscriber:
        def __init__(self, *_): pass
        def Init(self, *a): assert not a   # never a callback
        def Read(self, timeout=None):
            while stop.is_set(): time.sleep(60)   # the daemon thread of a finished test
            now = time.monotonic()
            reads.append(now)
            return types.SimpleNamespace(tick=len(reads), wireless_remote=[0] * 40,
                motor_state=[types.SimpleNamespace(q=0., dq=0.) for _ in range(35)],
                imu_state=types.SimpleNamespace(quaternion=[1., 0., 0., 0.], gyroscope=[0., 0., 0.]))

    channel = types.SimpleNamespace(ChannelFactoryInitialize=lambda *_: None, ChannelSubscriber=Subscriber)
    for name in ("unitree_sdk2py", "unitree_sdk2py.core", "unitree_sdk2py.idl", "unitree_sdk2py.idl.unitree_hg", "unitree_sdk2py.idl.unitree_hg.msg"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setitem(sys.modules, "unitree_sdk2py.core.channel", channel)
    monkeypatch.setitem(sys.modules, "unitree_sdk2py.idl.unitree_hg.msg.dds_", types.SimpleNamespace(LowState_=None))
    state = agent_module.RobotState("lo")
    state.reads = reads
    yield state
    stop.set()


def rate(reader, seconds=.6):
    before = len(reader.reads)
    time.sleep(seconds)
    return (len(reader.reads) - before) / seconds


def test_slow_only_while_idle(reader):
    assert rate(reader) > 60
    reader.idle = lambda: True
    time.sleep(.05)
    slow = rate(reader)
    assert 20 < slow <= 50   # latest() accepts a state of 0.2 s: at least four in that time
    assert time.monotonic() - reader.latest()["time_s"] < .1
    now = time.monotonic()
    reader.observation({"start": now - .05, "end": now, "utc": "", "sha256": "", "directory": ""}, "lo", .1)
    assert rate(reader) > 60   # a picture wants states close to its time


def test_idle_needs_no_goal_and_no_request():
    agent = object.__new__(agent_module.Agent)
    agent.goal = agent.body_goal = agent.waist_goal = agent.pointing = None
    agent.last_rpc = time.monotonic() - 2
    assert agent.idle()
    for name in ("goal", "body_goal", "waist_goal", "pointing"):
        setattr(agent, name, (0., 1.))
        assert not agent.idle()
        setattr(agent, name, None)
    agent.last_rpc = time.monotonic()
    assert not agent.idle()
