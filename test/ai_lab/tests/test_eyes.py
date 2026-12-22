"""T035: a real worker process with a fake reading, behind the dispatcher. The picture is a plain object, no cv2 is needed."""
import asyncio
import sys
from pathlib import Path

import pytest

LAB = Path(__file__).resolve().parents[1]
sys.path[:0] = [p for p in (str(LAB / "tests"), str(LAB / "router"), str(LAB)) if p not in sys.path]
from hybrid.eyes import Eyes  # noqa: E402
from hybrid.perception import Worker  # noqa: E402
from test_evidence_dispatch import World  # noqa: E402

FAKE = """
import os, socket, sys, time
sys.path.insert(0, %r)
from hybrid.perception import Reading, serve
def load():
    def run(kind, shape, payload, stop):
        n = payload[0]
        if n == 200: os._exit(1)
        while n == 201 and not stop(): time.sleep(.002)
        if n == 201: return Reading(None, "cancelled")
        return Reading(None, "too_dark") if n >= 199 else Reading(n if kind == "people" else 3, "fake")
    return run
serve(socket.socket(fileno=int(sys.argv[1])), load)
""" % str(LAB)


class Picture:
    shape, ndim, dtype, size = (2, 2, 3), 3, "uint8", 12

    def __init__(self, n):
        self.n = n

    def tobytes(self):
        return bytes([self.n]) * 12


@pytest.fixture
def seeing(monkeypatch):
    monkeypatch.setattr("hybrid.perception._is_frame", lambda frame: isinstance(frame, Picture))
    with Worker([sys.executable, "-c", FAKE]) as worker:
        assert worker.warm(10)

        def world(*pictures):
            w, shots = World(), list(pictures)

            async def capture():
                w.looks += 1
                return Picture(shots.pop(0)), w.now
            w.d.look, w.d.look_s = Eyes(worker, capture, budget_s=.5), 1
            return w
        yield world, worker


def test_two_questions_are_two_pictures(seeing):
    w = seeing[0](4, 9)
    said = w.ask("Có mấy người? Mình đang giơ mấy ngón tay?").said
    assert "4 người" in said[0] and "3 ngón" in said[1] and w.looks == 2


def test_unclear_dead_and_slow_are_told_and_the_next_look_works(seeing):
    world, worker = seeing
    w = world(199, 200, 201, 5)
    assert "rõ" in w.ask("Có mấy người?").said[0]
    assert "chưa nhìn được" in w.ask("Có mấy người?").said[0]  # it died
    assert worker.warm(10)
    assert "chưa nhìn được" in w.ask("Có mấy người?").said[0]  # it was too slow
    worker.warm(10)
    assert "5 người" in w.ask("Có mấy người?").said[0]


def test_an_interruption_ends_the_look(seeing):
    async def go(w):
        turn = asyncio.create_task(w.d.answer("Có mấy người?"))
        await asyncio.sleep(.05)
        w.d.cancel()
        return await asyncio.wait_for(turn, .1)
    w = seeing[0](201, 2)
    assert asyncio.run(go(w)).end == "cancelled" and w.spoken == []
    assert "2 người" in w.ask("Có mấy người?").said[0]


def test_no_picture_without_the_right(seeing):
    w = seeing[0](4)
    w.d.look_uses = ("process", "local")
    assert "chưa nhìn được" in w.ask("Có mấy người?").said[0] and w.looks == 0
