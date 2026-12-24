"""Why the leg controller refused a command: the stick, or only a command that came too late. No robot, no socket."""
import importlib
from pathlib import Path
import struct
import sys
import time

import pytest

APP = Path(__file__).resolve().parents[2] / "assistant/app"
for folder in (APP, APP / "experiments/r1_object_grounding/p6_robot_local"):
    sys.path.insert(0, str(folder))
runtime = importlib.import_module("runtime")
WIRE = struct.Struct("<IHHQQQff")


class Controller:
    """The receiver's reply to each packet; `refuse` is a status, or None to accept."""
    refuse, stamp_offset_us, nonce_offset = None, 0, 0

    def send(self, data):
        self.packet = WIRE.unpack(data)

    def recv(self, size):
        magic, version, kind, nonce, sequence, deadline, vx, wz = self.packet
        stamp = time.monotonic_ns() // 1000 + self.stamp_offset_us
        if self.refuse is None:
            return WIRE.pack(magic, 1, kind, nonce, sequence, stamp, vx, wz)
        return WIRE.pack(magic, 1, self.refuse, nonce + self.nonce_offset, sequence, stamp, 0., 0.)


def session():
    apv = runtime.APV.__new__(runtime.APV)
    apv.socket, apv.ready, apv.nonce, apv.sequence = Controller(), lambda: None, 7, 0
    return apv


def refusal(apv, status):
    apv.socket.refuse = status
    with pytest.raises(ValueError) as caught:
        apv.send(2, .1)
    assert str(caught.value).startswith("owner ACK rejected: status=%d requested=(0.100000,0.000000) echoed=(0.000000,0.000000)" % status)
    return str(caught.value).partition(" lease=")[2]


def test_a_lease_that_ended_before_its_time_was_taken():
    apv = session()
    apv.send(1), apv.send(2, .1)
    assert refusal(apv, 12) == "taken"


def test_a_command_after_the_end_of_the_lease_only_came_too_late():
    apv = session()
    apv.send(1), apv.send(2, .1)
    time.sleep(.11)
    assert refusal(apv, 12) == "ran_out"


def test_a_closed_gate_is_a_takeover_even_when_the_lease_is_over():
    apv = session()
    apv.send(1)
    time.sleep(.11)
    assert refusal(apv, 11) == "taken"


@pytest.mark.parametrize("status", [10, 13, 14, 15, 16])
def test_another_refusal_says_nothing_about_the_lease(status):
    apv = session()
    apv.send(1)
    assert refusal(apv, status) == ""


def test_a_reply_that_does_not_fit_says_nothing_about_the_lease():
    first = session()   # no lease was ever accepted
    assert refusal(first, 12) == ""
    for wrong in ({"stamp_offset_us": -10 ** 6}, {"stamp_offset_us": 10 ** 6}, {"nonce_offset": 1}):
        apv = session()
        apv.send(1)
        apv.socket.__dict__.update(wrong)
        assert refusal(apv, 12) == ""
