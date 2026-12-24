"""The sidecar takes the newest state at the H4 rate; a silent DDS topic still ends in the state watchdog."""

import importlib.util
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest

PATH = Path(__file__).resolve().parents[1] / "src/teleop/hardware/high_level_sidecar.py"
spec = importlib.util.spec_from_file_location("h4_sidecar_poll_test", PATH)
sidecar = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sidecar)


class Subscriber:
    """KeepLast(1) reader at 1000 messages per second: it returns the newest one, or None after the timeout."""

    def __init__(self):
        self.reads, self.silent, self.closed = [], False, threading.Event()

    def Read(self, timeout=None):
        while self.closed.is_set():
            time.sleep(60)   # the daemon thread of a finished test
        if self.silent:
            time.sleep(min(timeout, .02))
            return None
        self.reads.append(time.monotonic())
        return SimpleNamespace(tick=int(time.monotonic() * 1000), mode_machine=3)


@pytest.fixture
def polled():
    subscriber, states = Subscriber(), sidecar.LatestLowState()
    threading.Thread(target=sidecar.poll_state, args=(subscriber, states), daemon=True).start()
    yield subscriber, states
    subscriber.closed.set()


def test_newest_state_at_the_send_rate(polled) -> None:
    subscriber, states = polled
    sidecar.wait_for_state(states, 1.0)
    time.sleep(.5)
    state, received_at = states.snapshot()
    assert time.monotonic() * 1000 - state.tick < 100
    assert time.monotonic() - received_at < .1
    assert 10 <= len(subscriber.reads) <= 60   # never more than about 100 per second, whatever DDS delivers


def test_an_invalid_sample_is_no_state() -> None:
    """cyclonedds hands over an InvalidSample when a writer goes away; it has a key and an info, but no fields of a state."""
    samples = [SimpleNamespace(key_sample=None, sample_info=None), SimpleNamespace(tick=5, mode_machine=3)]
    states = sidecar.LatestLowState()

    class Two:
        def Read(self, timeout=None):
            while not samples:
                time.sleep(60)
            return samples.pop(0)
    threading.Thread(target=sidecar.poll_state, args=(Two(), states), daemon=True).start()
    sidecar.wait_for_state(states, 1.0)
    assert states.snapshot()[0].tick == 5


def test_silence_does_not_extend_freshness(polled) -> None:
    subscriber, states = polled
    sidecar.wait_for_state(states, 1.0)
    subscriber.silent = True
    time.sleep(.05)
    _, before = states.snapshot()
    time.sleep(.25)
    state, received_at = states.snapshot()
    assert state is not None and received_at == before
    assert time.monotonic() - received_at > .2   # state_timeout_s of the sidecar: lowstate_watchdog
