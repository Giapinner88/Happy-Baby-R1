"""How long a person with a quiet worn microphone waits. The numbers come from the robot test of 2026-12-23."""

import asyncio
import json
import time
import types
import unittest
from unittest.mock import patch

import numpy as np

from hb_voice.camera_consent import CameraConsent
from hb_voice.talk_over import Heard
from hb_voice.turn_taking import SERVER_RATE, STRUCTURES, TurnTaker
from hb_voice.turn_wire import NOT_HEARD, Turn, TurnWire, _Ask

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

    async def test_a_plain_yes_is_answered_sooner_and_a_hum_is_not(self):
        for words, sooner in (("Đúng rồi", True), ("ừ đúng", True), ("ừm", False), ("ok", False)):
            with self.subTest(words=words):
                await self.asyncSetUp()
                self.asked_at = self.ended_at = self.acts_at = None
                self.words = words
                await self.play(1000, 0.6)
                await self.play(0, 2.0)
                self.assertEqual(self.ended_at < 1.15, sooner)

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


class InterruptedOrderTest(unittest.IsolatedAsyncioTestCase):
    """On 2026-12-23 every order that began by interrupting the robot was refused, and the model made up a reason."""

    async def asyncSetUp(self):
        self.service = Service()
        self.outputs, self.lost = [], []

        async def output(call_id, value):
            self.outputs.append(value)
        self.service.send_tool_output = output
        self.service._pending_function_calls = {}
        self.service._get_enabled_modalities = lambda: ["text"]
        self.taker = TurnTaker(STRUCTURES["s3"], self.service, min_speech_peak=500, judge=Judge(), detector=Detector())
        self.addCleanup(self.taker.close)
        self.wire = self.taker.wire
        self.wire.on = True
        self.wire.local = types.SimpleNamespace(wiped=False, ready=lambda: None, note=lambda *_: None, heard=lambda *_: None, undo=lambda: None)
        self.wire.consent = types.SimpleNamespace(in_doubt=False, asked_where=False, expects_move=False, stops_body=lambda text, goes_on=False: False, body_runs=False, note_lost=lambda *a, **_: self.lost.append(a))

    async def order(self, text, tool="find_and_point", refused=False, **heard):
        await self.taker.interrupted(bytes(SERVER_RATE), Heard(0.5, 1, **heard))
        turn = self.wire.current
        turn.text, turn.confirmed, turn.final = text, True, not (turn.refused or refused)
        turn.refused |= refused
        self.wire.hearing = False
        await self.call(turn, tool)
        return turn

    async def call(self, turn, tool, call_id="c"):
        ask = _Ask(turn, "a", done=True, whole=True, names={call_id: tool})
        self.wire._asks.append(ask)
        await self.wire._call(json.dumps({"type": "x", "call_id": call_id, "arguments": '{"query": "ghế"}'}), ask, call_id)

    def handed_on(self):
        got = []
        while not self.wire._ready.empty():
            got.append(json.loads(self.wire._ready.get_nowait()[0]))
        return got

    async def test_its_order_to_point_runs(self):
        for intact in (True, False):
            with self.subTest(intact=intact):
                await self.asyncSetUp()
                turn = await self.order("hãy hãy chỉ vào ghế đi.", intact=intact)
                self.assertEqual([m["call_id"] for m in self.handed_on()], ["c"])
                self.assertEqual((self.outputs, turn.acted, self.wire.consent.in_doubt), ([], True, not intact))

    async def test_a_refusal_has_one_fixed_sentence(self):
        await self.order("hãy hãy chỉ vào ghế đi.", refused=True)
        self.assertEqual(self.outputs[0]["status"], "not_requested")
        self.assertEqual([m["delta"] for m in self.handed_on() if m["type"] == "response.output_text.delta"], [NOT_HEARD])
        self.assertFalse([e for e in self.service.sent if type(e).__name__ == "ResponseCreateEvent"])
        self.assertEqual(self.lost, [("find_and_point", "ghế")])

    async def test_the_sentence_waits_for_the_end_of_the_answer(self):
        turn = Turn(confirmed=True, refused=True, text="chỉ vào ghế đi")
        self.wire.current = turn
        ask = _Ask(turn, "a", names={"c": "find_and_point"})
        self.wire._asks = [ask]
        await self.wire._call(json.dumps({"call_id": "c"}), ask, "c")
        self.assertEqual(self.handed_on(), [])
        await self.wire._done("{}", ask, {"status": "completed"})
        self.assertIn(NOT_HEARD, [m.get("delta") for m in self.handed_on()])

    async def test_no_is_not_answered_with_i_did_not_hear(self):
        await self.order("đừng chỉ vào ghế")
        self.assertEqual((self.outputs[0]["status"], self.handed_on(), self.lost), ("declined", [], []))

    async def test_a_stop_and_another_order_in_one_sentence(self):
        for text, tool, runs in (("Không không tìm thùng giấy nữa mà tìm cái ghế đi.", "find_and_point", True),
                                 ("dừng lại", "find_and_point", False), ("không tìm ghế nữa mà đi tới bàn", "approach_object", False)):
            with self.subTest(text=text):
                await self.asyncSetUp()
                self.wire.current = turn = Turn(confirmed=True, refused=True, stopped=True, text=text)
                await self.call(turn, tool)
                self.assertEqual(len(self.handed_on()), int(runs))


class DirectionTest(unittest.IsolatedAsyncioTestCase):
    async def test_the_words_are_awaited_and_name_the_thing_again(self):
        """Within 20 s after a task the server used to answer alone, and lost the direction."""
        for text, tool, query in (("ở sau lưng bạn ấy", "find_and_point", "bình cứu hỏa sau lưng"), ("Thế thì mời chỉ vào ghế đi.", "find_and_point", None),
                                  ("đi tới ghế đi", "approach_object", None), ("kể chuyện đi", None, None)):
            with self.subTest(text=text):
                service = Service()
                service.has_function = lambda name: True
                consent = CameraConsent(local_turns=True)
                consent.note_lost("find_and_point", "bình cứu hỏa", ordered=True)
                wire = TurnWire(service)
                wire.on, wire.consent, wire._ran_at = True, consent, time.monotonic()
                wire.local = types.SimpleNamespace(ready=lambda: None)
                turn = Turn(confirmed=True)
                await wire.ask(turn)
                self.assertTrue(turn.trying)
                turn.text = text
                await asyncio.sleep(0)
                turn.words.set() if turn.words else None
                await turn.attempt
                [event] = [e.model_dump(exclude_none=True) for e in service.sent if type(e).__name__.endswith(("OrderEvent", "ResponseCreateEvent"))]
                self.assertEqual((event.get("response") or {}).get("tool_choice", {}).get("name"), tool)
                if query:
                    self.assertIn(f'"{query}"', event["response"]["instructions"])

    async def test_while_a_task_runs_nothing_waits_for_words(self):
        consent = CameraConsent(local_turns=True)
        consent.note_lost("find_and_point", "ghế", ordered=True)
        wire = TurnWire(Service())
        wire.on, wire.consent, wire.local, wire._running = True, consent, types.SimpleNamespace(), {"c": time.monotonic()}
        turn = Turn(confirmed=True)
        await wire.ask(turn)
        self.assertFalse(turn.trying)
