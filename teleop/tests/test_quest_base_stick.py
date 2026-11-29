"""Quest thumbstick -> normalized base command -> UTB1, bound to enabled H4 frames."""

from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path
import queue
import time
from types import SimpleNamespace

import pytest

from teleop.hardware import base_stick as bs

ROOT = Path(__file__).resolve().parents[1]
SIDECAR_PATH = ROOT / "src/teleop/hardware/high_level_sidecar.py"
RECEIVER = ROOT.parent / "controller/src/input/TeleopReceiver.hpp"


def _sidecar():
    spec = importlib.util.spec_from_file_location("h4_sidecar_base_test", SIDECAR_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_stick_mapping_follows_r3_convention() -> None:
    # Vendor: front = y -1, right = x +1. run_r1: +vx fwd, +vy left, +yaw left.
    assert bs.quest_base_stick([0.0, -1.0], [0.0, 0.0]) == {"vx": 1.0, "vy": 0.0, "yaw": 0.0}
    assert bs.quest_base_stick([-1.0, 0.0], [0.0, 0.0]) == {"vx": 0.0, "vy": 1.0, "yaw": 0.0}
    assert bs.quest_base_stick([0.0, 0.0], [1.0, 0.0]) == {"vx": 0.0, "vy": 0.0, "yaw": -1.0}
    # Right stick y is unused; out-of-range values are clamped.
    assert bs.quest_base_stick([0.0, 3.0], [0.0, 1.0]) == {"vx": -1.0, "vy": 0.0, "yaw": 0.0}


@pytest.mark.parametrize("left,right", [
    (None, [0.0, 0.0]), ([0.0], [0.0, 0.0]), ([math.nan, 0.0], [0.0, 0.0]),
    ([0.0, 0.0], [math.inf, 0.0]), (["x", 0.0], [0.0, 0.0]),
])
def test_malformed_sticks_are_zero(left, right) -> None:
    assert bs.quest_base_stick(left, right) == {"vx": 0.0, "vy": 0.0, "yaw": 0.0}


def test_wire_validation_is_strict() -> None:
    assert bs.parse_base_stick(None) is None
    assert bs.parse_base_stick({"vx": 0.5, "vy": -1, "yaw": 0.0}) == (0.5, -1.0, 0.0)
    for bad in ({"vx": 1.01, "vy": 0, "yaw": 0}, {"vx": math.nan, "vy": 0, "yaw": 0},
                {"vx": True, "vy": 0, "yaw": 0}, {"vx": 0, "vy": 0}, [0, 0, 0]):
        with pytest.raises((ValueError, KeyError)):
            bs.parse_base_stick(bad)


def test_utb1_abi_matches_receiver() -> None:
    packet = bs.encode_base(7, (0.25, -0.5, 1.0))
    assert len(packet) == 20
    assert bs.BASE_PACKET.unpack(packet) == (bs.BASE_MAGIC, 7, 0.25, -0.5, 1.0)
    receiver = RECEIVER.read_text(encoding="utf-8")
    assert f"kBaseMagic = 0x{bs.BASE_MAGIC:08X}u" in receiver
    assert "static_assert(sizeof(BasePacket) == 20" in receiver


def test_sidecar_rejects_target_with_invalid_stick() -> None:
    sidecar = _sidecar()
    payload = {"sequence_id": 4, "upstream_sequence_id": 9, "enabled": True,
               "joint_names": sidecar.JOINT_NAMES, "positions_rad": [0.1] * 12}
    assert sidecar.parse_h4_target(json.dumps(payload), 3).base_stick is None
    payload["base_stick"] = {"vx": 0.5, "vy": 0.0, "yaw": -0.25}
    assert sidecar.parse_h4_target(json.dumps(payload), 3).base_stick == (0.5, 0.0, -0.25)
    payload["base_stick"] = {"vx": 2.0, "vy": 0.0, "yaw": 0.0}
    assert sidecar.parse_h4_target(json.dumps(payload), 3) is None


def test_utb1_only_follows_enabled_frames_with_same_sequence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sidecar = _sidecar()
    packets: list[bytes] = []

    class FakeSocket:
        def connect(self, address): pass
        def send(self, packet): packets.append(packet)
        def close(self): pass

    monkeypatch.setattr(sidecar.socket, "socket", lambda *args: FakeSocket())
    state = SimpleNamespace(mode_machine=1, motor_state=[SimpleNamespace(q=0.0) for _ in range(35)])
    states = SimpleNamespace(snapshot=lambda: (state, time.monotonic()))
    lines: queue.Queue[str | None] = queue.Queue()
    lines.put(json.dumps({
        "sequence_id": 1, "upstream_sequence_id": 1, "enabled": True,
        "joint_names": sidecar.JOINT_NAMES, "positions_rad": [0.1] * 12,
        "base_stick": {"vx": 0.5, "vy": 0.0, "yaw": 0.0},
    }))
    args = SimpleNamespace(max_offset_rad=0.2, source_timeout_s=0.3, input_timeout_s=0.5,
                           head_yaw_max_rad=0.6, head_pitch_max_rad=0.35,
                           udp_host="127.0.0.1", udp_port=5560, send_hz=100.0,
                           duration_s=0.025, first_input_timeout_s=1.0,
                           state_timeout_s=0.2, expected_mode_machine=1)
    assert sidecar.run_h4_stream(args, states, lines, {}, tmp_path / "meta.json",
                                 tmp_path / "samples.jsonl") == 0
    previous = None
    bases = 0
    for packet in packets:
        if len(packet) == bs.BASE_PACKET.size:
            magic, seq, vx, vy, yaw = bs.BASE_PACKET.unpack(packet)
            assert magic == bs.BASE_MAGIC and (vx, vy, yaw) == (0.5, 0.0, 0.0)
            # Directly after an enabled UTL1 frame carrying the same sequence.
            assert previous is not None and previous[2] == 1 and previous[1] == seq
            bases += 1
        else:
            previous = sidecar.PACKET.unpack(packet)
    assert bases > 0
    assert sidecar.PACKET.unpack(packets[0])[2] == 0
    assert sidecar.PACKET.unpack(packets[-1])[2] == 0
