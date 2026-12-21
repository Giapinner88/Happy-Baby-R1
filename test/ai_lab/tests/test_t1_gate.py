"""Hands-free mic gate: digital silence until the server commits, then closed again. Fake clock, no provider."""
import asyncio
import json
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "voice"))
from hb_voice import input as mic_input  # noqa: E402
from hb_voice.app import ServerTurnRealtimeLLMService, _ServerEventTap  # noqa: E402
from pipecat.frames.frames import InputAudioRawFrame  # noqa: E402

RATE, FLOOR, STEP = 24000, 500, 0.128
SAMPLES = int(RATE * STEP)


def pcm(level: int, seed: int = 0) -> bytes:
    return struct.pack(f"<{SAMPLES}h", *[level if (i + seed) % 2 else -level for i in range(SAMPLES)])


def make_mic():
    return mic_input.UnitreeMicBridge(bridge_path=Path("unused"), network_interface="lo",
                                      target_sample_rate=RATE, min_speech_peak=FLOOR)


class Stream:
    """Feeds 128 ms chunks to the gate on a fake clock; remembers what came out."""

    def __init__(self, mic):
        self.mic, self.now, self.sent, self.fed = mic, 0.0, [], []

    def feed(self, level: int):
        self.now += STEP
        audio = pcm(level, len(self.fed))
        frame = InputAudioRawFrame(audio, RATE, 1)
        self.fed.append(frame)
        out = self.mic._hands_free_frames(frame, audio, now=self.now)
        self.sent.extend(out)
        return out

    def seconds(self, level: int, duration: float):
        return [self.feed(level) for _ in range(round(duration / STEP))]


def is_zero(frame) -> bool:
    return not any(frame.audio) and len(frame.audio) == SAMPLES * 2 and frame.sample_rate == RATE


def test_zero_tail_until_commit():
    stream = Stream(make_mic())
    stream.seconds(3000, 1.0)
    loud_end = stream.now
    sent_before_quiet = len(stream.sent)
    outs = stream.seconds(100, 9.0)  # sub-floor noise, server never commits
    frames = [f for out in outs for f in out]
    hangover = [f for f in frames if not is_zero(f)]
    zeros = [f for f in frames if is_zero(f)]
    assert all(max(map(abs, struct.unpack(f"<{SAMPLES}h", f.audio))) == 100 for f in hangover)
    # one frame out per frame in until 6 s after the last loud chunk, none after
    assert len(frames) == pytest.approx(6.0 / STEP, abs=1)
    assert len(hangover) == pytest.approx(mic_input.HANDS_FREE_HANGOVER_S / STEP, abs=1)
    assert len(zeros) == len(frames) - len(hangover)
    assert all(not any(f.audio) for f in zeros)
    assert stream.sent[sent_before_quiet:] == frames
    assert outs[-1] == [] and outs[-2] == []
    assert loud_end + 6.0 - stream.now < 3.2  # tail stopped well before the end of the feed


def test_commit_rearms_noise_gate():
    stream = Stream(make_mic())
    stream.seconds(3000, 1.0)
    stream.seconds(100, 2.0)
    stream.mic.note_speech_stopped()
    stream.mic.note_turn_committed()
    count = len(stream.sent)
    stream.seconds(300, 600.0)  # 10 minutes of servo whine under the floor
    assert len(stream.sent) == count
    # a second turn opens, tails and closes the same way
    stream.seconds(3000, 0.5)
    outs = stream.seconds(100, 3.0)
    assert any(is_zero(f) for out in outs for f in out)
    stream.mic.note_speech_stopped()
    stream.mic.note_turn_committed()
    count = len(stream.sent)
    stream.seconds(300, 600.0)
    assert len(stream.sent) == count


def test_ten_minutes_of_noise_alone_never_opens():
    stream = Stream(make_mic())
    stream.seconds(499, 600.0)
    assert stream.sent == []


def test_late_commit_does_not_close_next_turn():
    stream = Stream(make_mic())
    stream.seconds(3000, 1.0)
    stream.seconds(100, 2.0)
    stream.mic.note_speech_stopped()
    stream.seconds(3000, 0.5)  # the person speaks again before the old commit arrives
    stream.mic.note_turn_committed()
    out = stream.feed(100)
    assert out and not is_zero(out[0])  # still inside the hangover of the new speech
    outs = stream.seconds(100, 3.0)
    assert any(is_zero(f) for o in outs for f in o)
    # this turn's own events close it
    stream.mic.note_speech_stopped()
    stream.mic.note_turn_committed()
    assert stream.feed(100) == []


def test_commit_without_speech_stopped_closes():
    stream = Stream(make_mic())
    stream.seconds(3000, 1.0)
    stream.seconds(100, 2.0)
    stream.mic.note_turn_committed()
    assert stream.feed(100) == []


def test_resume_and_mute():
    stream = Stream(make_mic())
    stream.seconds(3000, 1.0)
    stream.seconds(100, 2.5)  # hangover over, zeros flowing
    mark = len(stream.sent)
    stream.seconds(150, 3 * STEP)  # soft onset, still under the floor
    assert all(is_zero(f) for f in stream.sent[mark:])
    out = stream.feed(3000)
    assert out == stream.fed[-4:]  # the three soft chunks, then the loud one, each real frame once
    assert not any(is_zero(f) for f in out)
    real = [f for f in stream.sent if not is_zero(f)]
    assert len({id(f) for f in real}) == len(real)  # no real frame is sent twice
    # the hangover and zero tail restart from the new loud chunk
    outs = stream.seconds(100, 2.0)
    assert any(is_zero(f) for o in outs for f in o)
    # mute (the robot is speaking): nothing leaks afterwards
    stream.mic._reset_hands_free_gate()
    assert stream.seconds(100, 7.0) == [[]] * round(7.0 / STEP)


@pytest.mark.parametrize("reset", ["reset_hands_free_gate", "_reset_hands_free_gate"])
def test_reset_closes_everything(reset):
    stream = Stream(make_mic())
    stream.seconds(3000, 0.5)
    getattr(stream.mic, reset)()
    assert stream.feed(100) == []


def test_zero_tail_can_be_disabled(monkeypatch):
    monkeypatch.setattr(mic_input, "HANDS_FREE_ZERO_TAIL_S", 0.0)
    stream = Stream(make_mic())
    stream.seconds(3000, 1.0)
    outs = stream.seconds(100, 5.0)
    assert sum(len(o) for o in outs) == pytest.approx(1.5 / STEP, abs=1)
    assert all(not is_zero(f) for o in outs for f in o)


class FakeSocket:
    def __init__(self, messages):
        self.messages, self.closed = messages, False

    def __aiter__(self):
        return self._iter()

    async def _iter(self):
        for message in self.messages:
            yield message

    async def close(self):
        self.closed = True


class Recorder:
    def __init__(self):
        self.calls = []

    def note_speech_stopped(self):
        self.calls.append("stopped")

    def note_turn_committed(self):
        self.calls.append("committed")

    def reset_hands_free_gate(self):
        self.calls.append("reset")


def event(kind, **body):
    return json.dumps({"type": kind, "event_id": "e", **body})


def test_service_reports_commit_and_speech_stopped():
    service = ServerTurnRealtimeLLMService(api_key="sk-test", guard_gesture_text=False)
    listener = Recorder()
    service.set_input_turn_listener(listener)
    messages = [
        event("input_audio_buffer.speech_started", audio_start_ms=1, item_id="a"),
        event("input_audio_buffer.speech_stopped", audio_end_ms=2, item_id="a"),
        event("input_audio_buffer.committed", item_id="a", previous_item_id=None),
        event("response.output_text.delta", delta="input_audio_buffer.committed"),
        b"\x00\x01 not json input_audio_buffer.committed",
    ]

    async def run():
        tap = _ServerEventTap(FakeSocket(messages), service._observe_server_message)
        seen = [m async for m in tap]
        assert seen == messages  # untouched, in order
        assert (await tap.close()) is None and tap._websocket.closed

    asyncio.run(run())
    assert listener.calls == ["stopped", "committed"]


def test_service_disconnect_resets_the_gate():
    service = ServerTurnRealtimeLLMService(api_key="sk-test", guard_gesture_text=False)
    listener = Recorder()
    service.set_input_turn_listener(listener)
    asyncio.run(service._disconnect())
    assert listener.calls == ["reset"]


def test_ptt_path_is_untouched():
    """Without a speech floor the gate passes every frame, as before; PTT never calls it."""
    mic = mic_input.UnitreeMicBridge(bridge_path=Path("unused"), network_interface="lo",
                                     target_sample_rate=RATE, min_speech_peak=0)
    frame = InputAudioRawFrame(pcm(10), RATE, 1)
    assert mic._hands_free_frames(frame, frame.audio, now=1.0) == [frame]
