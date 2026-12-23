"""Tests for TalkOver barge-in wiring (talk_over.py, TurnWire cut/restore/listen_in, camera consent cut_off)."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "voice"))

from hb_voice.camera_consent import CameraConsent  # noqa: E402
from hb_voice.talk_over import Heard, SpokenWords, TalkOver, nothing_said  # noqa: E402
from hb_voice.turn_taking import STRUCTURES, TurnTaker  # noqa: E402
from hb_voice import turn_wire  # noqa: E402


def test_nothing_said_distinguishes_backchannel_from_stop_and_answer():
    assert nothing_said("", "Xin chào bạn.", "Xin chào")
    assert nothing_said("ừm à dạ", "Tôi đang kể chuyện.", "Tôi đang kể")
    # Backchannel becomes a real answer after a question.
    assert not nothing_said("ừ", "Bạn có muốn chụp ảnh không?", "Bạn có muốn chụp ảnh không?")
    assert not nothing_said("dạ", "Bạn muốn đi tới đâu?", "Mình chụp nhé?")
    # Stop words are NEVER treated as nothing_said.
    for cmd in ("dừng", "dừng lại", "thôi", "thôi đừng", "khoan", "không phải"):
        assert not nothing_said(cmd, "Tôi đang đi tới cái ly.", "Tôi đang đi")
    # Echo of 3+ consecutive words from the robot's own sentence is ignored.
    assert not nothing_said("đang đi tới", "Tôi đang đi tới cái ly ở kia.", "Tôi đang đi")
    assert nothing_said("đang đi tới", "Tôi đang đi tới cái ly ở kia.", "Tôi đang đi tới")
    # Short genuine words not echoing the robot stay.
    assert not nothing_said("cái ly", "Tôi đang đi tới bàn.", "Tôi đang")


def test_camera_consent_cut_off_clears_unheard_question():
    gate = CameraConsent()
    gate.observe("xem giúp")
    gate.note_assistant("Bạn có muốn mình chụp ảnh không?")
    assert gate._next_reply == "yes"
    # Cut off before the question mark -> bare "ừ" must NOT grant consent.
    gate.cut_off("Bạn có muốn")
    assert gate._next_reply is None
    # The same offer in a later turn, cut off after the question mark -> stays open.
    gate.observe("sao cơ")
    gate.note_assistant("Bạn có muốn mình chụp ảnh không?")
    gate.cut_off("Bạn có muốn mình chụp ảnh không?")
    assert gate._next_reply == "yes"


class _FakeSpeaker:
    def __init__(self):
        self.calls = []
        self._cb = None
        self.seconds = 0.0

    def heard_s(self):
        return self.seconds

    def set_played_callback(self, cb):
        self._cb = cb

    async def hold(self):
        self.calls.append("hold")

    async def resume(self):
        self.calls.append("resume")

    async def stop_now(self):
        self.calls.append("stop_now")


class _FakeEar:
    def __init__(self, states):
        self.available = True
        self._states = list(states)
        self.resets = 0

    def reset(self):
        self.resets += 1

    def played(self, pcm, at):
        pass

    def hear(self, pcm, at):
        return self._states.pop(0) if self._states else "none"

    def take_audio(self):
        return b"\x00\x01" * 1600  # 0.1 s at 16 kHz


class _FakeGate:
    class _Snap:
        voice_speaking = True

    snapshot = _Snap()


def test_talk_over_maybe_resume_and_person_stop():
    async def go():
        speaker = _FakeSpeaker()
        spoken = SpokenWords(_FakeGate())
        ear = _FakeEar(["maybe", "none", "maybe", "person"])
        talk = TalkOver(speaker, spoken, make=lambda src: ear)
        try:
            await talk.use("external")
            assert talk.available
            block = b"\x00\x00" * 960  # 40 ms at 24 kHz
            st, speech, heard = await talk.hear(block)
            assert st == "maybe" and speech == b"" and heard is None
            assert speaker.calls == ["hold"]

            st, speech, heard = await talk.hear(block)
            assert st == "gone" and len(speech) > 0 and heard is None
            assert speaker.calls == ["hold", "resume"]

            st, _, _ = await talk.hear(block)
            assert st == "maybe"
            speaker.seconds = 0.5
            st, speech, heard = await talk.hear(block)
            assert st == "person" and len(speech) > 0 and isinstance(heard, Heard)
            assert speaker.calls[-1] == "stop_now"
        finally:
            talk.close()

    asyncio.run(go())


def test_talk_over_disables_cleanly_on_ear_failure():
    async def go():
        class _BrokenEar(_FakeEar):
            def hear(self, pcm, at):
                raise RuntimeError("boom")

        speaker = _FakeSpeaker()
        spoken = SpokenWords(_FakeGate())
        talk = TalkOver(speaker, spoken, make=lambda src: _BrokenEar([]))
        try:
            await talk.use("external")
            st, speech, heard = await talk.hear(b"\x00\x00" * 960)
            assert st == "none" and speech == b"" and heard is None
            assert not talk.available
            assert speaker.calls[-1] == "resume"
        finally:
            talk.close()

    asyncio.run(go())
