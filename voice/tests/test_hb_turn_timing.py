"""How long a person with a quiet worn microphone waits. The numbers come from the robot test of 2026-12-23."""

import asyncio
import json
import unittest
from unittest.mock import patch

import numpy as np

from hb_voice.turn_taking import SERVER_RATE, STRUCTURES, TurnTaker

STEP_S = 0.02


class Service:
    """The server writes the words down `transcript_s` of heard audio after the commit."""

    def __init__(self):
        self.sent = []

    async def send_client_event(self, event):
        self.sent.append(event)

    async def send_turn_audio(self, audio):
        pass

    async def send_results(self):
        return False

    async def user_started(self):
        pass

    user_stopped = user_started

    def __getattr__(self, name):
        return lambda *args, **kwargs: None


class Detector:
    """Speech from the loudness of the test sound: 1000 is the person, less is a faint sound."""

    failures = 0

    def reset(self):
        self.rest = np.zeros(0, np.int16)

    def close(self):
        pass

    async def __call__(self, pcm):
        self.rest = np.concatenate([self.rest, np.frombuffer(pcm, np.int16)])
        out = []
        while len(self.rest) >= 512:
            peak, self.rest = int(np.abs(self.rest[:512].astype(int)).max()), self.rest[512:]
            out.append((peak >= 600, peak >= 600, peak >= 30))
        return out


class Judge:
    threshold, after_s, is_duplex = 0.52, 0.5, True

    def complete(self, _):
        return 0.26  # what the model really said about a finished sentence


class QuietMicrophoneTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.taker = TurnTaker(STRUCTURES["s3"], Service(), min_speech_peak=500, judge=Judge(), detector=Detector())
        self.taker.worn = self.taker.wire.on = True
        self.addCleanup(self.taker.close)
        self.again = 0

        async def again(turn):
            self.again += 1
            turn.reheard = True
        self.taker._hear_again = again

    async def play(self, peak, seconds):
        for _ in range(round(seconds / STEP_S)):
            sound = np.full(round(SERVER_RATE * STEP_S), peak, np.int16)
            sound[::2] *= -1
            await self.taker.hear(sound.tobytes())
            await asyncio.sleep(0.001)
            self.silent_s = 0 if peak >= 600 else self.silent_s + STEP_S
            self.watch()

    silent_s = 0

    def watch(self):
        turn = self.taker.wire.current
        if turn is None:
            return
        if turn.prepared and self.asked_at is None:
            self.asked_at = self.silent_s
        if self.asked_at is not None and turn.text is None and self.silent_s >= self.asked_at + 0.6:
            turn.text = self.words
        if turn.confirmed and self.ended_at is None:
            self.ended_at = self.silent_s
        if turn.final and self.acts_at is None:
            self.acts_at = self.silent_s

    asked_at = ended_at = acts_at = None

    async def test_a_finished_sentence_is_answered_sooner(self):
        self.words = "Bạn hãy tìm và đi đến bình cứu hỏa đi."
        await self.play(1000, 1.0)
        await self.play(0, 2.6)
        self.assertLess(self.asked_at, 0.45)
        self.assertLess(self.ended_at, 1.15)
        self.assertLess(self.acts_at, 1.75)

    async def test_an_open_sentence_keeps_its_time(self):
        self.words = "Bạn hãy tìm cho mình cái"
        await self.play(1000, 1.0)
        await self.play(0, 2.9)
        self.assertGreater(self.ended_at, 1.2)
        self.assertGreater(self.acts_at, 2.4)

    async def test_the_room_is_no_reason_to_ask_again_but_a_faint_voice_is(self):
        for peak, doubt in ((40, False), (300, True)):
            with self.subTest(peak=peak):
                await self.asyncSetUp()
                self.asked_at = self.ended_at = self.acts_at = None
                self.words = "Tìm cái ghế đi."
                await self.play(1000, 1.0)
                await self.play(0, 0.6)
                await self.play(peak, 0.3)
                self.assertEqual(doubt, self.taker._doubt)

    async def test_noise_without_words_gets_no_answer(self):
        self.words = ""
        await self.play(1000, 0.4)
        await self.play(0, 2.0)
        turn = self.taker.wire.current
        self.assertTrue(turn.refused)
        self.assertFalse(turn.final or turn.held)


if __name__ == "__main__":
    unittest.main()
