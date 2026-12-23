"""Regression tests for the 6 verified review findings on local/hb-HF2."""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "voice"))

from hb_voice import output as voice_output  # noqa: E402
from hb_voice import turn_wire  # noqa: E402
from hb_voice.app import ServerTurnRealtimeLLMService  # noqa: E402
from hb_voice.talk_over import Heard  # noqa: E402
from hb_voice.turn_judge import TurnJudge  # noqa: E402
from hb_voice.turn_taking import STRUCTURES, TurnTaker  # noqa: E402

DUPLEX = Path.home() / "workspace/hb-assets/models/duplexturn-nano/duplexturn_nano_eou_int8.onnx"


def test_fix1_false_interruption_resume_clears_cut_text():
    """When _was_a_person() resumes the sentence, on_cut(None) clears stale cut_text."""
    cuts = []
    said = []

    class FakeService:
        async def send_turn_audio(self, pcm):
            pass

        async def say(self, text):
            said.append(text)

        async def user_started(self):
            pass

        async def user_stopped(self):
            pass

    async def go():
        turns = TurnTaker(STRUCTURES["s3"], FakeService(), on_cut=cuts.append)
        turns.wire.on = False
        answer = turn_wire._Ask(turn=turn_wire.Turn(), event_id="e1", text="Bạn có muốn mình chụp ảnh không?")
        answer.from_word = 0
        answer.whole = True
        answer.voiced = True
        turn = turn_wire.Turn(text="ừm")
        turns._turn = turn
        turns._asked = True
        turns._cut = (answer, "Bạn có muốn")
        turns._on_cut("Bạn có muốn")
        resumed = await turns._was_a_person(turn)
        assert resumed is False
        assert said == ["Bạn có muốn mình chụp ảnh không?"]
        assert cuts == ["Bạn có muốn", None]
        turns.close()

    asyncio.run(go())


def test_fix2_cancel_dead_skips_stop_tools():
    """_cancel_dead() must never send ResponseCancelEvent for a STOP_TOOLS response."""
    sent = []

    class FakeService:
        async def send_client_event(self, event):
            sent.append(event)

    async def go():
        wire = turn_wire.TurnWire(FakeService())
        wire._waiting = SimpleNamespace(event_id="next")
        stop_ask = turn_wire._Ask(
            turn=turn_wire.Turn(),
            event_id="a1",
            dead=True,
            done=False,
            items={"item1": "call1"},
            names={"call1": "cancel_task"},
        )
        normal_ask = turn_wire._Ask(
            turn=turn_wire.Turn(),
            event_id="a2",
            dead=True,
            done=False,
            items={"item2": "call2"},
            names={"call2": "approach_object"},
        )
        empty_ask = turn_wire._Ask(
            turn=turn_wire.Turn(),
            event_id="a3",
            dead=True,
            done=False,
        )
        wire._asks = [stop_ask, normal_ask, empty_ask]
        await wire._cancel_dead()
        assert not stop_ask.cancelled
        assert not empty_ask.cancelled
        assert normal_ask.cancelled
        assert len(sent) == 1

    asyncio.run(go())


def test_fix3_interrupted_skips_cancel_when_no_active_response(monkeypatch):
    """interrupted() must not send ResponseCancelEvent when no response is active."""
    sent = []
    interrupted = []

    async def fake_send(self, event):
        sent.append(event)

    async def fake_broadcast():
        interrupted.append(True)

    svc = object.__new__(ServerTurnRealtimeLLMService)
    svc._current_assistant_response = None
    svc._current_audio_response = None
    monkeypatch.setattr(
        ServerTurnRealtimeLLMService.__mro__[2], "send_client_event", fake_send
    )
    monkeypatch.setattr(svc, "broadcast_interruption", fake_broadcast)

    async def go():
        await svc.interrupted()
        assert sent == [] and interrupted == [True]
        svc._current_assistant_response = "resp_1"
        await svc.interrupted()
        assert len(sent) == 1 and len(interrupted) == 2

    asyncio.run(go())


def test_fix4_stop_now_ignores_process_lookup_error():
    """stop_now() must not crash if r1_bridge exits between returncode check and send_signal."""

    class DyingProcess:
        returncode = None

        def send_signal(self, sig):
            raise ProcessLookupError("already exited")

    bridge = object.__new__(voice_output.UnitreeSpeakerBridge)
    bridge._drop_until_next_tts = False
    bridge._deferred_audio = []
    bridge._clear_deferred_audio = lambda: None
    bridge._held_until = 1.0
    bridge._written = 100
    bridge._unplayed_bytes = lambda: 0
    bridge._playback_deadline = 0.0
    bridge._drop_queue = lambda: None
    bridge._process = DyingProcess()
    bridge._stopped = asyncio.Event()
    bridge._stopping = None
    bridge._voice_idle_task = None
    bridge._gate = None

    async def noop():
        pass

    bridge._mark_bot_stopped = noop
    asyncio.run(bridge.stop_now())
    assert bridge._drop_until_next_tts is True
    assert bridge._stopping is None


def test_fix5_turn_wire_does_not_double_count_dual_delta_streams():
    """If the server emits both text and audio transcript deltas, only the first stream is appended."""

    class FakeService:
        async def send_client_event(self, event):
            pass

    async def go():
        wire = turn_wire.TurnWire(FakeService())
        ask = turn_wire._Ask(turn=turn_wire.Turn(confirmed=True), event_id="a1", response_id="r1")
        wire._asks = [ask]
        for msg in (
            {"type": "response.output_text.delta", "response_id": "r1", "delta": "Xin chào "},
            {"type": "response.output_audio_transcript.delta", "response_id": "r1", "delta": "Xin chào "},
            {"type": "response.output_text.delta", "response_id": "r1", "delta": "bạn."},
            {"type": "response.output_audio_transcript.delta", "response_id": "r1", "delta": "bạn."},
        ):
            await wire._receive(json.dumps(msg))
        assert ask.text == "Xin chào bạn."

    asyncio.run(go())


@pytest.mark.skipif(not DUPLEX.is_file(), reason="DuplexTurn-Nano v1.0 model not installed")
def test_fix6_renamed_duplex_model_without_sha256_is_refused(tmp_path):
    """A renamed DuplexTurn ONNX without a sidecar sha256 must be rejected."""
    renamed = tmp_path / "custom_turn_model.onnx"
    shutil.copy2(DUPLEX, renamed)
    with pytest.raises(ValueError, match="no pinned SHA-256"):
        TurnJudge(str(renamed))
