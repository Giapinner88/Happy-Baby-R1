"""What went wrong between the person and the robot on 2026-12-24, 00:55 to 01:07. The sentences are the transcripts of that night."""

import asyncio
import json
import types
import unittest

import numpy as np

from hb_voice.barge_in import BargeIn
from hb_voice.camera_consent import CameraConsent, clear_order, lowers_arm, may_be_order, may_lower_arm
from hb_voice.hearing import KEYWORDS, MODEL, Transcriber, sounds_like_order
from hb_voice.local_talk import LocalTalk
from hb_voice.talk_over import Heard
from hb_voice.turn_taking import STRUCTURES, TurnTaker
from hb_voice.sayings import NOT_STOPPED
from hb_voice.turn_wire import STOPS, Turn, TurnWire, _Ask, order_event

ORDERS = """thì mình cứ hỏa đi
Ờ bạn này tìm chỉ ở Bình Cư Hòa đi.
tìm người gửi cho tôi đi.
ờ tìm mình cái hỏa đấy
ừ hãy tìm ở chữ bình cứu hỏa đi
hãy đi lại bình câu hỏi đi
tìm mà chỉ ở bênh nước đi.
team ơi chỉ ở bình nước đi.
Hãy tìm chìa khóa bình nước đi.
cái chỉ ở bình nước đi
ờ bạn hãy tìm địa chỉ của mình hỏa đi.
hãy tìm chiều cái cánh cửa đi
ờ hãy tìm và chỉ vào tờng giấy đi.
Bạn hãy tiến lại nó đi."""

CHAT = """Alo bạn nghe tôi nói rõ không?
Bạn hãy kể một câu chuyện cười đi.
Bạn biết làm toán không?
mười tám nhân mười tám
mười lăm nhân mười lăm bằng bao nhiêu?
làm toán mà.
đúng rồi
từa
bình nước đẹp quá
hôm nay trời đẹp nhỉ
con voi ăn gì
mình thích uống nước
bạn mấy tuổi rồi
cảm ơn bạn nhiều nhé
Xin chào bạn"""


class WordsTest(unittest.TestCase):
    def test_what_sounds_like_an_order_goes_to_the_model_that_heard_it(self):
        talk = LocalTalk()
        for text in ORDERS.splitlines():
            self.assertTrue(talk._at_once(text), text)

    def test_ordinary_talk_stays_with_kb002(self):
        talk = LocalTalk()
        for text in CHAT.splitlines():
            self.assertFalse(may_be_order(text), text)
            self.assertNotIn(talk._at_once(text), ("action", "sounds like an order"), text)

    def test_a_short_name_is_not_found_in_everything(self):
        for text in ("Xin chào bạn", "mình đi lại đây", "mình đi tới trường", "kiếm tiền khó quá", "tìm bạn Lan"):
            self.assertFalse(sounds_like_order(text), text)

    def test_a_thing_that_was_talked_about_counts(self):
        self.assertFalse(may_be_order("tìm còn khung lông xanh đi"))
        self.assertTrue(may_be_order("tìm còn khung lông xanh đi", ("con khủng long xanh",)))

    def test_a_misheard_lower_the_arm(self):
        self.assertFalse(lowers_arm("thu dây lại đi."))
        self.assertTrue(may_lower_arm("thu dây lại đi."))
        for text in ("đúng rồi", "thôi đi", "kể chuyện đi", "thua rồi", "từa", "ngồi", "bình nước đẹp quá"):
            self.assertFalse(may_lower_arm(text), text)

    def test_a_clear_wish_to_do_it_again_is_not_a_misheard_one(self):
        for text in ("mô tả lại đi", "Mô tả lại xung quanh đi.", "hát lại đi", "hát lại giúp mình", "chỉ tay lại đi", "vỗ tay lại lần nữa"):
            self.assertFalse(may_lower_arm(text), text)
        for text in ("thu tai lại", "tu tay lại đi", "thụ tay lại", "hạ thay xuống", "bỏ tai xuống đi"):
            self.assertTrue(may_lower_arm(text), text)


class TranscriberTest(unittest.TestCase):
    def payload(self):
        return {"type": "session.update", "event_id": "e", "session": {"audio": {"input": {"transcription": {"model": "old", "language": "vi"}}}}}

    def setUp(self):
        self.transcriber = Transcriber()
        self.transcriber.on = True

    def test_the_names_of_things_are_sent_and_no_order(self):
        sent = self.transcriber.fill(self.payload())["session"]["audio"]["input"]["transcription"]
        self.assertEqual((sent["model"], sent["languages"]), (MODEL, ["vi"]))
        for name in KEYWORDS:
            self.assertFalse(clear_order(name) or may_be_order(name) or lowers_arm(name), name)  # noise that is written down as a name

    def test_pipecat_can_read_the_answer(self):
        from pipecat.services.openai.realtime.events import parse_server_event
        event = {"type": "session.updated", "event_id": "s", "session": {"audio": {"input": {"transcription": {
            "model": MODEL, "languages": ["vi"], "keywords": ["bình nước"]}}}}}
        message, again = self.transcriber.read(json.dumps(event))
        self.assertFalse(again)
        self.assertEqual(parse_server_event(message).session.audio.input.transcription.model, MODEL)

    def test_a_refusal_brings_back_the_old_transcriber(self):
        for refusal in ({"type": "error", "error": {"event_id": "e", "message": "no"}},
                        {"type": "error", "error": {"param": "session.audio.input.transcription.keywords", "message": "no"}},
                        {"type": "conversation.item.input_audio_transcription.failed", "error": {"message": "no"}}):
            self.setUp()
            self.transcriber.fill(self.payload())
            self.assertTrue(self.transcriber.read(json.dumps(refusal))[1])
            self.assertEqual(self.transcriber.fill(self.payload()), self.payload())
        self.setUp()
        self.transcriber.fill(self.payload())
        other = json.dumps({"type": "error", "error": {"event_id": "x", "message": "no"}})
        self.assertEqual(self.transcriber.read(other), (other, False))

    def test_a_list_of_keywords_is_nobody(self):
        for text, kept in ((" ".join(KEYWORDS[:4]), ""), ("tìm bình nước đi", "tìm bình nước đi"), ("bình nước", "bình nước")):
            event = {"type": "conversation.item.input_audio_transcription.completed", "transcript": text}
            self.assertEqual(json.loads(self.transcriber.read(json.dumps(event))[0])["transcript"], kept)


class Server:
    """Stands for the Realtime service."""

    def __init__(self, stop="cancel_requested"):
        self.sent, self.stops, self.stop, self.outputs = [], 0, stop, []
        self._pending_function_calls = {}

    async def send_client_event(self, event):
        self.sent.append(event)

    async def run_stop_tool(self):
        self.stops += 1
        return {"status": self.stop}

    def can_stop(self):
        return True

    def has_function(self, name):
        return True

    async def say(self, text):
        self.outputs.append(text)

    def __getattr__(self, name):
        async def nothing(*args, **kwargs):
            return None
        return nothing


class WireTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self, **server):
        self.server = Server(**server)
        self.wire = TurnWire(self.server)
        self.wire.on = True
        self.turn = self.wire.current = Turn(confirmed=True, final=True, text="tìm bình cứu hỏa đi")

    async def ask(self, event=None):
        from pipecat.services.openai.realtime.events import ResponseCreateEvent
        self.wire._own = event or ResponseCreateEvent()
        self.assertTrue(self.wire.admit(self.wire._own))

    async def answers(self, *texts, tool=None, answer="r"):
        """One response of the server: text, and with `tool` a call behind it."""
        async def got(kind, **body):
            await self.wire._receive(json.dumps({"type": kind, **body}))
        output = [{"id": "m", "type": "message", "role": "assistant", "content": []}] if texts else []
        await got("response.created", response={"id": answer})
        for item in output:
            await got("conversation.item.added", item=item)
        for text in texts:
            await got("response.output_text.delta", response_id=answer, item_id="m", delta=text)
        heard_early = self.said()
        if tool:
            call = {"id": "f", "type": "function_call", "call_id": "c", "name": tool}
            output.append(call)
            await got("conversation.item.added", item=call)
            await got("response.function_call_arguments.done", response_id=answer, item_id="f", call_id="c", arguments='{"query": "cái ghế"}')
        await got("response.done", response={"id": answer, "status": "completed", "output": output})
        await asyncio.sleep(.02)
        return heard_early

    def said(self):
        self.passed = getattr(self, "passed", [])
        while not self.wire._ready.empty():
            message, owner = self.wire._ready.get_nowait()
            if owner is None or not owner.dead:
                self.passed.append(json.loads(message))
        return "".join(m["delta"] for m in self.passed if m["type"] == "response.output_text.delta")

    async def test_its_own_sentence_after_the_button(self):
        """Push-to-talk: the call has no turn of the turn taker, and "Ok, có liền nha!" was never heard."""
        wire = self.wire
        wire.on, wire.current, wire.spoken = False, None, []
        self.server.say = lambda text: asyncio.sleep(0, wire.spoken.append(text))
        self.assertFalse(await wire.aside("a"))  # nothing runs
        await self.answers(tool="find_and_point")
        for name in ("pressing", "speaking"):
            setattr(wire, name, lambda: True)
            self.assertFalse(await wire.aside(name))
            setattr(wire, name, lambda: False)
        self.assertTrue(await wire.aside("Ok, có liền nha!"))
        self.assertEqual(wire.spoken, ["Ok, có liền nha!"])
        self.assertTrue(wire.end_aside())
        self.assertFalse(wire.end_aside())

    async def test_not_after_a_sentence_of_the_model(self):
        self.wire.on, self.wire.current = False, None
        await self.answers("Mình tìm ngay nhé.", tool="find_and_point")
        self.assertFalse(await self.wire.aside("Ok, có liền nha!"))

    async def test_a_text_beside_the_call_of_a_search_is_not_said(self):
        """00:57:26 "Ok, mình sẽ tìm lại bình cứu hỏa cho bạn nhé.", 00:58:20, 01:00:36 and 01:04:10."""
        for event in (None, order_event("find_and_point", "tìm cái ghế đi")):
            await self.asyncSetUp()
            self.passed = []
            await self.ask(event)
            await self.answers("Ok, mình sẽ tìm ", "bình nước cho bạn nhé.", tool="find_and_point")
            self.assertEqual(self.said(), "")
            kinds = [m["type"] for m in self.passed]
            self.assertEqual(kinds[-2:], ["response.done", "response.function_call_arguments.done"])
            self.assertEqual(json.loads(self.passed[-1]["arguments"])["query"], "cái ghế")  # as the model heard it
            self.assertIn("m", [getattr(e, "item_id", None) for e in self.server.sent])  # it does not stay in the conversation

    async def test_an_answer_without_a_call_is_said(self):
        await self.ask()
        self.assertEqual(await self.answers("Ừ, mình ", "đây."), "")
        self.assertEqual(self.said(), "Ừ, mình đây.")

    async def test_a_long_answer_does_not_wait_for_its_end(self):
        await self.ask()
        self.assertTrue((await self.answers(*["một hai ba bốn năm "] * 8)).startswith("một hai"))
        self.assertEqual(self.said(), "một hai ba bốn năm " * 8)

    async def test_the_answer_to_a_result_streams(self):
        from pipecat.services.openai.realtime.events import ResponseCreateEvent
        self.wire.admit(ResponseCreateEvent())
        self.assertEqual(await self.answers("Thấy rồi."), "Thấy rồi.")

    async def test_a_gesture_keeps_its_text(self):
        await self.ask()
        await self.answers("Vẫy tay nè.", tool="perform_gesture")
        self.assertEqual(self.said(), "Vẫy tay nè.")

    async def test_i_stop_is_only_said_when_it_stops(self):
        """01:01:09: "Ok, mình dừng lại đây nhé." without any tool."""
        for confirmed in (True, False):
            for status, sentence in (("cancel_requested", STOPS["cancel_requested"]), ("idle", STOPS["idle"]), (None, (NOT_STOPPED,))):
                await self.asyncSetUp(stop=status)
                self.passed = []
                self.turn.confirmed, self.turn.text = confirmed, "thu dây lại đi."
                self.wire._ran_at = asyncio.get_running_loop().time()
                self.assertTrue(self.wire.acting)
                await self.ask()
                await self.answers("Ok, mình dừng lại đây nhé.")
                self.assertEqual(self.server.stops, int(confirmed))
                if not confirmed:
                    self.wire.confirm(self.turn)
                    await asyncio.sleep(.03)
                self.assertEqual(self.server.stops, 1)
                self.assertIn(self.said(), sentence)

    async def test_without_a_task_it_is_only_talk(self):
        await self.ask()
        await self.answers("Ok, mình dừng kể nhé.")
        self.assertEqual((self.server.stops, self.said()), (0, "Ok, mình dừng kể nhé."))

    async def test_the_misheard_stop_runs_the_tool(self):
        for acting, stops in ((True, 1), (False, 0)):
            await self.asyncSetUp()
            if acting:
                self.wire._running["c"] = asyncio.get_running_loop().time()
            from hb_voice.turn_wire import _Commit
            self.turn.text = None
            self.wire._commits.append(_Commit(self.turn, "e", item_id="u"))
            await self.wire._receive(json.dumps({"type": "conversation.item.input_audio_transcription.completed", "item_id": "u",
                                                 "transcript": "thu dây lại đi."}))
            await asyncio.sleep(.02)
            self.assertEqual(self.server.stops, stops)

    async def test_a_remark_after_the_result(self):
        self.wire._asks = [_Ask(self.turn, "a", done=True, whole=True, ran={"c"}), _Ask(self.turn, "b", done=True, whole=True, text="Thấy rồi.", voiced=True)]
        self.wire.speaking = lambda: True
        self.assertIs(await self.wire.remark("Ơ, mà mình chỉ tay chưa được.", "c"), False)
        self.wire.speaking = lambda: False
        self.assertIs(await self.wire.remark("Ơ, mà mình chỉ tay chưa được.", "c"), True)
        self.assertEqual(self.said(), "Ơ, mà mình chỉ tay chưa được.")
        self.wire.current = Turn(confirmed=True)
        self.assertIsNone(await self.wire.remark("Ơ.", "c"))


class WordlessSoundTest(unittest.IsolatedAsyncioTestCase):
    """01:04:29, 01:04:33 and 01:04:40: three sounds without words, and each time the robot began again."""

    async def test_the_robot_goes_on_once(self):
        answer = "Mình chưa tìm thấy bình cứu hỏa. Bạn thử nói rõ hơn vị trí, ví dụ bên phải."
        said = []

        async def say(text):
            said.append(text)
        service = Server()
        service.say = say
        service.send_results = service.send_turn_audio = lambda *a: asyncio.sleep(0, False)
        taker = TurnTaker(STRUCTURES["s3"], service, min_speech_peak=500, judge=None)
        self.addCleanup(taker.close)
        taker.wire.on = True
        turn = taker.wire.current = Turn(confirmed=True, final=True, text="tìm đi", acted=True)
        turn.spoken = True
        taker.wire._asks = [_Ask(turn, "a", done=True, whole=True, text=answer, voiced=True)]
        for number in range(3):
            await taker.interrupted(bytes(24000), Heard(2.0, 9 if number == 0 else 2))
            sound = taker._turn
            sound.text = ""
            taker._asked = True
            await taker._was_a_person(sound)
        self.assertEqual(said, ["Bạn thử nói rõ hơn vị trí, ví dụ bên phải."])


class FailedSearchTest(unittest.IsolatedAsyncioTestCase):
    async def deliver(self, result):
        got = []
        consent = CameraConsent(local_turns=True)
        consent.observe("tìm bình cứu hỏa đi", "i")

        async def handler(params):
            await params.result_callback(result)

        async def callback(value, **_):
            got.append(value)
        params = types.SimpleNamespace(arguments={"query": "bình cứu hỏa"}, result_callback=callback)
        await consent._gated(handler, tool="find_and_point")(params)
        return consent, got[0]["answer"]

    async def test_a_text_for_the_log_becomes_one_question(self):
        consent, answer = await self.deliver({"status": "failed", "answer": "Chưa hoàn tất tìm và chỉ vật; cần xem kết quả thử nghiệm."})
        self.assertEqual("Mình chưa tìm được bình cứu hỏa. Bạn muốn mình tìm lại không?", answer)
        self.assertNotIn("thử nghiệm", answer)
        consent.open_turn()
        consent.observe("ừ", "j")
        self.assertEqual(consent._judge(True, "find_and_point", "bình cứu hỏa"), "granted")

    async def test_a_result_keeps_its_words(self):
        self.assertEqual((await self.deliver({"status": "found", "answer": "Thấy rồi."}))[1], "Thấy rồi.")


class ColdEchoTest(unittest.TestCase):
    """A new process does not know the echo yet. Its own voice, 150 ms late with the echo of a room, is not a person."""

    def listen(self, seed, person_at=None, gain=.1, length=8000, truth=False):
        rng, rate = np.random.default_rng(seed), 16000
        count = 14 * rate
        parts, voice = 0, np.zeros(count)
        while parts < count:  # syllables of noise with pauses, like speech
            size = int(rng.uniform(.08, .3) * rate)
            piece = np.convolve(rng.normal(0, 1, size + 8), np.hanning(int(rng.integers(3, 9))), "same")[:size] * np.hanning(size)
            voice[parts:parts + size] += (piece * rng.uniform(4000, 12000) / np.abs(piece).max())[:count - parts]
            parts += size + int(rng.choice([.03, .08, .5]) * rate)
        mic = rng.normal(0, 20, count)
        room = rng.normal(0, .2, 8000) * np.exp(-np.arange(8000) / 1500)
        room[0] = 1
        echo = np.fft.irfft(np.fft.rfft(voice, 2 ** 18) * np.fft.rfft(room, 2 ** 18), 2 ** 18)
        mic[2400:] += echo[:count - 2400] * gain
        if person_at:
            at = int(person_at * rate)
            mic[at:at + length] += np.convolve(rng.normal(0, 1, length), np.hanning(5), "same") * 15000 * gain

        def loud(window, _):  # stands for the speech model, which takes an echo for speech
            return 1.0 if np.abs(window).max() * 32768 > 400 else 0.0
        loud.reset_states = lambda: None
        ear = BargeIn("external", vad=loud)
        found = []
        for at in range(0, count, 320):
            ear.played(voice[at:at + 320].astype(np.int16).tobytes(), 100 + at / rate)
            if ear.hear(np.clip(mic[at:at + 320], -32000, 32000).astype(np.int16).tobytes(), 100 + at / rate) == "person":
                found.append(round(at / rate, 1))
                ear.reset()
                if truth and hasattr(ear, "judged"):  # the transcript said that nobody had spoken
                    ear.judged(False)
        return found

    def test_its_own_voice_does_not_stop_it(self):
        found = [self.listen(seed) for seed in range(6)]
        self.assertLessEqual(sum(map(len, found)), 1, found)

    def test_a_loud_echo_does_not_break_a_sentence_again_and_again(self):
        """On 2026-12-24 one sentence was stopped three times in 11 s. Echo louder than -4 dB was never learned."""
        found = [self.listen(seed, gain=.5, truth=True) for seed in range(6)]
        self.assertLessEqual(max(map(len, found)), 3, found)
        self.assertLessEqual(sum(map(len, found)), 10, found)

    def test_after_a_wrong_stop_only_a_long_sound_stops_it(self):
        def loud(window, _):
            return 1.0 if np.abs(window).max() > .01 else 0.0
        loud.reset_states = lambda: None
        ear = BargeIn("external", vad=loud)
        noise = (np.random.default_rng(1).normal(0, 3000, 32000)).astype(np.int16)

        def states(seconds):
            ear.reset()
            sound = np.concatenate([noise[:int(seconds * 16000)], np.zeros(8000, np.int16)])
            return {ear.hear(sound[at:at + 320].tobytes(), 100 + at / 16000) for at in range(0, len(sound) - 319, 320)}
        self.assertIn("person", states(.35))
        ear.judged(False)
        self.assertEqual(states(.35), {"none", "maybe"})  # TalkOver has its words checked for "dừng"
        self.assertIn("person", states(1.3))
        ear.judged(True)
        self.assertIn("person", states(.35))

    def test_a_person_does(self):
        for seed in range(4):
            self.assertTrue(any(8 <= at <= 9.2 for at in self.listen(seed, person_at=8)), seed)


if __name__ == "__main__":
    unittest.main()
