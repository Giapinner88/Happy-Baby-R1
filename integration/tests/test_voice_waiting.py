"""Prepared tales, and the sentences while the robot looks for something."""
import asyncio
import json
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "voice"), str(ROOT / "assistant/runtime")]
from hb_voice import local_talk, tales, turn_wire  # noqa: E402
from hb_voice.camera_consent import authorized_call, clear_order  # noqa: E402
from hb_voice import sayings, waiting  # noqa: E402
from r1_assistant import backends, service, voice  # noqa: E402


def ask(talk, text):
    async def run():
        over = asyncio.Event()
        over.set()
        return await talk.answer(text, over)
    return asyncio.run(run())


class TalesTest(unittest.TestCase):
    def test_all_are_told_before_one_comes_again(self):
        box = tales.Tales()
        for question, kind in (("Kể một câu chuyện cười đi", "jokes"), ("Kể cho bé nghe một câu chuyện ngắn đi.", "stories")):
            told = [box.pick(question) for _ in box._all[kind]]
            self.assertEqual(len({text for text in box._all[kind] if any(t.endswith(text) for t in told)}), len(told))

    def test_what_is_a_request(self):
        box = tales.Tales()
        for text in ("Kể chuyện về khủng long đi", "Kể chuyện cho con nghe với", "Bạn kể chuyện cho mình nghe được không?", "Robot ơi đọc truyện cổ tích đi",
                     "Chọc mình cười đi", "Kể nữa đi", "Thêm một chuyện nữa đi"):
            self.assertTrue(box.pick(text), text)
        for text in ("Kể chuyện về tàu vũ trụ đi", "Bạn có biết kể chuyện không?", "Ở đây có giờ kể chuyện không?", "Đừng kể chuyện nữa",
                     "Hôm nay mình có chuyện buồn", "Có chuyện gì thế?", "Kể nữa đi"):
            self.assertIsNone(box.pick(text), text)

    def test_the_topic_is_kept(self):
        self.assertIn("khủng long", tales.Tales().pick("Kể chuyện khủng long đi"))

    def test_kb002_tells_them_without_a_model(self):
        talk = local_talk.LocalTalk()
        first, why = ask(talk, "Kể một câu chuyện cười đi.")
        self.assertEqual(why, "story")
        second, _ = ask(talk, "Kể thêm câu nữa đi")
        self.assertTrue(first and second and first != second)


class Search:
    """The assistant service: `stages` is [(seconds after the order, stage)], None ends the task."""

    def __init__(self, stages, say_at=None, result=None):
        self.stages, self.say_at = stages, say_at
        self.result = {"status": "found", "answer": "Đây nè.", **(result or {})}

    def call(self, path, payload):
        if path == "/tasks":
            self.began = time.monotonic()
            return {"status": "accepted", "task_id": "t"}
        end = time.monotonic() + payload.get("wait_ms", 0) / 1000
        while True:
            now = time.monotonic() - self.began
            stage = [name for at, name in self.stages if at <= now][-1]
            if stage is None or self.say_at is not None and now >= self.say_at:
                return {"task_id": "t", "active": stage is not None, "status": "found", "result": self.result,
                        **({"say": {"status": "found", "answer": "Đây nè."}} if stage else {})}
            if time.monotonic() >= end or payload.get("stage") != stage:
                return {"task_id": "t", "active": True, "status": "running", "stage": stage}
            time.sleep(.01)


class WaitingTest(unittest.TestCase):
    """2026-12-24: a sentence about looking came by the clock, 1.2 s after the order. YOLO found the thing after 1.1 to 2.8 s, so the
    sentence was cut in the middle ten times. Now the events of the search decide."""

    def run_task(self, stages, action="find_and_point", may=lambda: True, taken_s=0., **times):
        events = []

        async def aside(text):
            if may():
                events.append(text)
            return bool(may())

        async def unheard():
            events.append("dropped")

        async def over():
            events.append("over")

        async def result(value):
            events.append(value["answer"])
        params = types.SimpleNamespace(arguments={"query": "cái ghế đỏ"}, tool_call_id="c", result_callback=result,
                                       llm=types.SimpleNamespace(aside=aside, aside_unheard=unheard, aside_over=over))
        with patch.object(voice, "call", Search(stages, **times).call), patch.object(waiting, "LOOK_S", .35), patch.object(waiting, "AGAIN_S", .5), \
                patch.object(waiting, "TAKEN_S", taken_s):
            asyncio.run(voice.invoke(params, action))
        return [event for event in events if event not in ("dropped", "over")][:-1], events

    def test_a_thing_in_front_is_not_announced(self):
        said, events = self.run_task([(0, "looking"), (.25, "seen"), (.8, None)], say_at=.6)
        self.assertEqual((said, events), ([], ["dropped", "over", "Đây nè."]))

    def test_looking_elsewhere_is_said_once(self):
        said, _ = self.run_task([(0, "looking"), (.1, "scanning"), (.55, "seen"), (1.6, None)])
        self.assertEqual(len(said), 1)

    def test_a_long_look_in_front_is_said(self):
        self.assertEqual(len(self.run_task([(0, "looking"), (.6, "seen"), (.7, None)])[0]), 1)

    def test_a_long_search_is_not_silent(self):
        said, _ = self.run_task([(0, "looking"), (.05, "scanning"), (2.8, None)])
        self.assertEqual((len(said), len(set(said))), (waiting.MOST, waiting.MOST))

    def test_a_walk_speaks_only_when_it_has_to_search_again(self):
        self.assertEqual(self.run_task([(0, "checking"), (.1, "seen"), (.2, "walking"), (1.2, None)], "approach")[0], [])
        said, _ = self.run_task([(0, "seen"), (.1, "walking"), (.6, "looking"), (.7, "scanning"), (.9, "walking"), (1.3, None)], "approach")
        self.assertEqual(len(said), 1)

    def test_an_order_is_confirmed_at_once(self):
        """Also when the thing is found before the first sound: the confirmation is not dropped."""
        for action in sayings.TAKEN:
            said, events = self.run_task([(0, "looking"), (.1, "seen"), (.4, None)], action, taken_s=1.5, say_at=.3)
            self.assertEqual((len(said), events[1:]), (1, ["over", "Đây nè."]))
            self.assertIn(said[0], sayings.TAKEN[action])

    def test_after_the_confirmation_a_long_search_is_not_silent(self):
        said, _ = self.run_task([(0, "looking"), (.05, "scanning"), (2.8, None)], taken_s=.2)
        self.assertEqual((len(said), len(set(said))), (waiting.MOST, waiting.MOST))

    def test_a_confirmation_waits_for_the_person_but_not_long(self):
        for quiet_after, confirmed in ((.3, True), (.9, False)):
            began = time.monotonic()
            with patch.object(voice, "STATUS_WAIT_MS", 200):
                said, _ = self.run_task([(0, "scanning"), (1.6, None)], may=lambda: time.monotonic() - began > quiet_after, taken_s=.6)
            self.assertEqual(said[0] in sayings.TAKEN["find_and_point"], confirmed, said)

    def test_the_confirmations_differ(self):
        for action, lines in sayings.TAKEN.items():
            said = [sayings.pick(lines) for _ in range(60)]
            self.assertEqual(set(said), set(lines))
            self.assertTrue(all(len(set(said[at:at + 5])) == 5 for at in range(56)), said)
            for line in lines:
                self.assertNotRegex(line, r"thấy|tới nơi|đang|\?")
                self.assertLessEqual(len(line.split()), 7, line)

    def test_a_question_about_the_picture_is_confirmed_before_the_picture(self):
        for name, texts in (("inspect_camera", 1), ("find_and_point", 0)):  # a search confirms after it was accepted
            done = []

            async def aside(text):
                done.append(text)
                return True

            async def handler(params):
                done.append("picture")
            params = types.SimpleNamespace(function_name=name, tool_call_id="c", llm=types.SimpleNamespace(aside=aside))
            allowed = authorized_call.set("c")
            asyncio.run(voice.gated(handler)(params))
            authorized_call.reset(allowed)
            self.assertEqual((len(done) - 1, done[-1]), (texts, "picture"))

    def test_while_the_person_speaks_it_waits(self):
        began = time.monotonic()
        with patch.object(voice, "STATUS_WAIT_MS", 100):
            self.assertEqual(len(self.run_task([(0, "scanning"), (.9, None)], may=lambda: time.monotonic() - began > .4)[0]), 1)

    def test_a_refused_task_is_not_announced(self):
        said = []

        async def result(value):
            said.append(value["answer"])
        params = types.SimpleNamespace(arguments={"query": "ghế"}, tool_call_id="c", llm=types.SimpleNamespace(aside=None), result_callback=result)
        with patch.object(voice, "call", lambda *_: {"status": "busy", "answer": "Đợi mình xíu."}):
            asyncio.run(voice.invoke(params, "find_and_point"))
        self.assertEqual(said, ["Đợi mình xíu."])

    def test_no_line_claims_a_result(self):
        for line in (line for group in sayings.SEARCHING for line in group):
            self.assertNotRegex(line, r"thấy rồi|đã thấy|tới nơi|đang đi")


# The searches of 2026-12-24, 00:56 to 01:04: events of search/<run>/events.jsonl with their seconds, and the seconds between
# the call and its result. A pair (state, decision) where the event has a decision.
LEFT, PICKED = ("FRONT_GATE_DECISION", "not_found"), ("FRONT_GATE_DECISION", "selected")
FACED_NOT, FACED_YES = ("CONFIRM_FACED", "not_found"), ("CONFIRM_FACED", "selected")
NIGHT = {
    "00:56:09": (3.5, [(2.7, PICKED), (2.7, "LOOK_AND_POINT")]),
    "00:56:22": (8.7, [(.4, LEFT), (.4, "SCAN_VIEW"), (4.4, "SCAN_VIEW"), (7.5, "CENTER_WAIST"), (9.2, ("SCAN_ROUND_RESULT", "not_found"))]),
    "00:56:42": (8.8, [(.4, LEFT), (.4, "SCAN_VIEW"), (3.2, "SCAN_VIEW"), (6.3, "CENTER_WAIST"), (8.1, ("SCAN_ROUND_RESULT", "not_found"))]),
    "00:57:22": (7.6, [(1.3, LEFT), (1.3, "SCAN_ORDER"), (1.3, "SCAN_VIEW"), (5.3, "LOOK_AND_POINT")]),
    "00:57:53": (13.8, [(1.3, LEFT), (1.3, "SCAN_VIEW"), (4.2, "LOOK_AND_POINT"), (4.3, "TARGET_NEEDS_STEPS"), (6.1, "BODY_TURN_COMMAND"),
                        (12.1, FACED_NOT), (13.2, FACED_NOT), (13.2, "STOP")]),
    "00:58:18": (2., [(1.5, PICKED), (1.5, "LOOK_AND_POINT")]),
    "00:58:35": (4.8, [(2.3, PICKED), (2.3, "LOOK_AND_POINT")]),
    "00:58:49": (3.1, [(1.5, PICKED), (1.5, "LOOK_AND_POINT")]),
    "00:59:01": (5.1, [(2.1, PICKED), (2.1, "LOOK_AND_POINT")]),
    "01:00:20": (2., [(1.5, PICKED), (1.5, "LOOK_AND_POINT")]),
    "01:00:33": (3.5, [(1.1, PICKED), (1.1, "LOOK_AND_POINT")]),
    "01:00:45": (14.5, [(1.1, LEFT), (1.1, "SCAN_VIEW"), (5., "LOOK_AND_POINT"), (5., "TARGET_NEEDS_STEPS"), (7.1, "BODY_TURN_COMMAND"),
                        (14.1, FACED_YES), (14.1, "LOOK_AND_POINT")]),
    "01:01:19": (6.7, [(1., LEFT), (1., "SCAN_ORDER"), (1., "SCAN_VIEW"), (4.2, "LOOK_AND_POINT")]),
    "01:04:09": (12.3, [(.4, LEFT), (.4, "SCAN_VIEW"), (2.1, "SCAN_VIEW"), (11.8, "STOP")]),
}
LONG = {"00:56:22": [0, 5], "00:56:42": [0, 5], "00:57:22": [0, 5], "01:04:09": [0, 5, 10]}  # sentences at these seconds
FIRST_SOUND_S, SAYING_S, TAKING_S = 1.1, 2.6, 1.9  # the slower of the two voices, the longest sentence and the longest confirmation


class NightTest(unittest.TestCase):
    def replay(self, result_s, events):
        search, said, now = waiting.Search(0.), [], 0.
        while now < result_s:
            seen = [{"state": e} if isinstance(e, str) else dict(zip(("state", "decision"), e)) for at, e in events if at <= now]
            if search.left_s({"stage": service.search_stage(seen)}, now) == 0.:
                said.append(round(now))
                search.said_at, search.count = now, search.count + 1
            now += .1
        return said

    def test_every_search_of_that_night(self):
        for name, (result_s, events) in NIGHT.items():
            said = self.replay(result_s, events)
            print("%s result after %4.1fs, waiting sentences at %s" % (name, result_s, said))
            self.assertEqual(said, LONG.get(name, [0]), name)  # confirmed at once, more only in a long search
            for at in said:  # it is over, or nearly (FINISH_S of the app), before the result: it is not cut
                self.assertLess(at + FIRST_SOUND_S + (SAYING_S if at else TAKING_S) - 1.5, result_s, name)

    def test_the_walk_of_that_night(self):
        """00:59:16: "chờ mình tìm", "Mình chưa xong", "chờ mình thêm chút" and "Mình vẫn đang làm" on the way to a known thing."""
        first = [(0, "KNOWN_TARGET"), (0, "FACE_TARGET"), (.3, "BODY_TURN_COMMAND"), (3.4, "FACED"), (5., FACED_NOT), (6.1, FACED_NOT),
                 (6.1, "KNOWN_TARGET_GONE"), (8.4, PICKED), (8.4, "FACE_TARGET"), (10.1, "STOP")]
        again = [(1.6, PICKED), (1.6, "FACE_TARGET"), (1.9, "BODY_TURN_COMMAND"), (4.8, FACED_YES), (4.9, "STOP")]
        self.assertEqual((self.replay(10.1, first), self.replay(4.9, again)), ([0, 8], [0]))  # it looks again for 2 s; found at 8.4, so step() drops that one unheard


class StageTest(unittest.TestCase):
    """The service reads the events that the running search writes."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        root = Path(self.folder.name)
        self.events, self.ends = root / "events.jsonl", threading.Event()
        self.backends = types.SimpleNamespace(search=types.SimpleNamespace(ACTIVE=None), run=self.run_search,
                                              cancel=lambda task: self.ends.set())
        self.service = service.Coordinator({"runs_dir": str(root / "runs"), "mode": "execute"}, self.backends)
        self.service._start_refusal = lambda *_: None
        self.addCleanup(self.stop)

    def stop(self):
        self.ends.set()
        for _ in range(100):
            if self.service.active is None:
                return
            time.sleep(.02)

    def run_search(self, task, cancel, progress, admit=None):
        self.backends.search.ACTIVE = {"output": self.events.parent}
        self.ends.wait(10)
        self.backends.search.ACTIVE = None
        return {"status": "found", "answer": "Đây nè."}

    def write(self, *states, tail=""):
        with self.events.open("a", encoding="utf-8") as log:
            log.write("".join(json.dumps({"state": state}) + "\n" for state in states) + tail)

    def test_a_new_stage_answers_at_once(self):
        _, reply = self.service.submit({"action": "find_and_point", "query": "ghế", "request_id": "r"})
        task = reply["task_id"]
        self.assertEqual(self.service.snapshot(task)["stage"], "looking")
        self.write("ALREADY_STILL", tail='{"state": "SCAN_')
        self.assertEqual(self.service.snapshot(task)["stage"], "looking")
        threading.Timer(.3, lambda: self.write(tail='VIEW"}\n')).start()
        began = time.monotonic()
        code, state = self.service.route("/status/wait", {"task_id": task, "wait_ms": 1500, "stage": "looking"})
        self.assertEqual((code, state["stage"]), (200, "scanning"))
        self.assertLess(time.monotonic() - began, .9)
        self.write("LOOK_AND_POINT")
        self.assertEqual(self.service.route("/status/wait", {"task_id": task, "wait_ms": 500, "stage": "scanning"})[1]["stage"], "seen")
        self.ends.set()
        state = self.service.route("/status/wait", {"task_id": task, "wait_ms": 1500, "stage": "seen"})[1]
        self.assertEqual((state["active"], "stage" in state), (False, False))

    def test_a_caller_without_stages_waits_as_before(self):
        _, reply = self.service.submit({"action": "find_and_point", "query": "ghế", "request_id": "r"})
        began = time.monotonic()
        self.service.route("/status/wait", {"task_id": reply["task_id"], "wait_ms": 400})
        self.assertGreaterEqual(time.monotonic() - began, .39)


class CorrectionTest(unittest.TestCase):
    """The early sentence was "thấy rồi", and then the arm did not follow: the end of the task brings one more sentence."""

    def run_task(self, result, answers=(True,), newer=False):
        said, results, answers = [], [], list(answers)

        async def remark(text, call_id):
            said.append((text, call_id))
            return answers.pop(0)

        async def got(value):
            results.append(value["answer"])

        async def run():
            params = types.SimpleNamespace(arguments={"query": "ghế"}, tool_call_id="c", result_callback=got, llm=types.SimpleNamespace(remark=remark))
            await voice.invoke(params, "find_and_point")
            if newer:
                voice._newest[0] = "d"
            await asyncio.gather(*voice._after)
        with (patch.object(voice, "call", Search([(0, "seen"), (.3, None)], say_at=.1, result=result).call),
              patch.object(voice, "AFTER_POLL_S", .05)):
            asyncio.run(run())
        self.assertEqual((results, voice._after), (["Đây nè."], set()))
        return said

    def test_once_after_an_arm_that_did_not_follow(self):
        sentence = {"correction": "Ơ, mà mình chỉ tay chưa được."}
        self.assertEqual(self.run_task(sentence), [(sentence["correction"], "c")])
        self.assertEqual(len(self.run_task(sentence, answers=(False, False, True))), 3)  # the robot still speaks
        self.assertEqual(len(self.run_task(sentence, answers=(None,))), 1)               # the person has begun something new

    def test_silent_otherwise(self):
        self.assertEqual(self.run_task({}), [])
        self.assertEqual(self.run_task({"correction": "Ơ."}, newer=True), [])

    def test_after_a_turn_say_after_is_delivered_once_while_holding(self):
        remarks, polls = [], [
            {"task_id": "t", "active": True, "status": "running"},
            {"task_id": "t", "active": True, "status": "running", "say_after": {"status": "found", "answer": "Đây nè."}},
            {"task_id": "t", "active": True, "status": "running", "say_after": {"status": "found", "answer": "Đây nè."}},
            {"task_id": "t", "active": False, "status": "found", "result": {"status": "found", "answer": "Đây nè."}},
        ]

        async def remark(text, call_id):
            remarks.append((text, call_id))
            return True
        params = types.SimpleNamespace(tool_call_id="c", llm=types.SimpleNamespace(remark=remark))
        with patch.object(voice, "AFTER_POLL_S", .01), patch.object(voice, "call", lambda *_: polls.pop(0) if polls else {"task_id": "t", "active": False}):
            asyncio.run(voice.correct(params, "t"))
        self.assertEqual(remarks, [("Đây nè.", "c")])

    def test_early_say_marks_task_running_until_inactive(self):
        seen_busy = []
        polls = [
            {"task_id": "t", "active": True, "status": "running"},
            {"task_id": "t", "active": False, "status": "found", "result": {"status": "found", "answer": "Đây nè."}},
        ]

        async def got(value):
            seen_busy.append(await voice.task_runs())

        async def remark(text, call_id):
            return True

        def fake_call(path, payload):
            if path == "/tasks":
                return {"status": "accepted", "task_id": "t"}
            if path == "/status/wait":
                return {"task_id": "t", "active": True, "status": "running", "say": {"status": "found", "answer": "Đang quay nè."}}
            return polls.pop(0) if polls else {"task_id": "t", "active": False}

        async def run():
            params = types.SimpleNamespace(arguments={"query": "ghế"}, tool_call_id="c", result_callback=got, llm=types.SimpleNamespace(remark=remark))
            await voice.invoke(params, "find_and_point")
            seen_busy.append(await voice.task_runs())
            await asyncio.gather(*voice._after)
            seen_busy.append(await voice.task_runs())
        with patch.object(voice, "AFTER_POLL_S", .01), patch.object(voice, "call", fake_call):
            asyncio.run(run())
        self.assertEqual(seen_busy, [True, True, False])
        self.assertEqual(voice._running_after, set())


class AsideTest(unittest.TestCase):
    def wire(self):
        said = []

        async def say(text):
            said.append(text)
        wire = turn_wire.TurnWire(types.SimpleNamespace(say=say))
        turn = turn_wire.Turn(confirmed=True, final=True)
        wire.current, wire._running = turn, {"call": 0.0}
        wire._asks = [turn_wire._Ask(turn, "a", done=True, text="Câu trước đó.", voiced=True)]
        return wire, said

    def test_a_person_who_cuts_in_cuts_this_sentence(self):
        wire, said = self.wire()
        self.assertTrue(asyncio.run(wire.aside("Để mình tìm nhé.")))
        self.assertEqual(said, ["Để mình tìm nhé."])
        self.assertEqual(wire.saying("Để mình").text, "Để mình tìm nhé.")
        self.assertEqual(wire.saying("").text, "Để mình tìm nhé.")

    def test_it_stays_silent_when_somebody_speaks(self):
        for change in ({"hearing": True}, {"checking": turn_wire.Turn()}, {"current": turn_wire.Turn()}, {"_running": {}}, {"speaking": lambda: True}):
            wire, said = self.wire()
            for name, value in change.items():
                setattr(wire, name, value)
            self.assertFalse(asyncio.run(wire.aside("Để mình tìm nhé.")))
            self.assertEqual(said, [])

    def test_the_result_ends_it_while_it_is_queued_or_playing(self):
        for speaking, age, ends in ((True, 6, True), (False, .5, True), (False, 6, False)):
            wire, _ = self.wire()
            asyncio.run(wire.aside("Đợi mình tí nha."))
            wire.speaking = lambda: speaking
            wire._asks[-1].voiced_at -= age
            self.assertEqual(wire.end_aside(), ends, (speaking, age))
            self.assertFalse(wire.end_aside() and ends)

    def test_the_service_stops_the_speaker_first(self):
        from hb_voice.app import ServerTurnRealtimeLLMService
        for ends, left, cut in ((True, 0., True), (True, 2.4, True), (True, .8, False), (False, 2.4, False)):
            done = []

            async def silence():
                done.append("speaker")

            async def push_frame(frame):
                done.append(type(frame).__name__)
            service = types.SimpleNamespace(silence=silence, push_frame=push_frame, left_to_say=lambda: left,
                                            _turns=types.SimpleNamespace(wire=types.SimpleNamespace(end_aside=lambda: ends)))
            asyncio.run(ServerTurnRealtimeLLMService.aside_over(service))
            self.assertEqual(done, ["speaker", "InterruptionFrame"] if cut else [], (ends, left))

    def test_the_result_does_not_end_an_answer(self):
        wire, _ = self.wire()
        wire.speaking = lambda: True
        self.assertFalse(wire.end_aside())
        wire._asks[0].names, wire._asks[0].ran = {"c": "find_and_point"}, {"c"}  # "Mình sẽ tìm ghế nhé" came with the call
        self.assertTrue(wire.end_aside())
        wire._asks[0].names = {"c": "perform_gesture"}
        self.assertFalse(wire.end_aside())


class NarrationTest(unittest.TestCase):
    """"Thấy rồi" was said when the arm had arrived, 3.6 s after it had started (2026-12-23)."""

    def setUp(self):
        self.arm, self.asked, self.said, self.clock, self.talking = {"phase": None}, [], [], 100., False

        def agent(method, **params):
            if method == "pointing":
                return dict(self.arm)
            self.asked.append((method, params.get("seconds")))
        self.narration = backends.Narration(agent, lambda: self.said.append(self.clock), "/nowhere")
        self.narration.speaking = lambda: self.talking
        clock = patch.object(backends.time, "monotonic", lambda: self.clock)
        clock.start()
        self.addCleanup(clock.stop)

    def step(self, phase=None, talking=None, error=3., after=.1):
        self.clock += after
        self.arm = {"phase": phase, "max_joint_error_deg": error if phase == "holding" else None}
        self.talking = self.talking if talking is None else talking
        self.narration.step()

    def test_it_speaks_when_the_arm_starts(self):
        self.step(None)
        self.assertEqual(self.said, [])
        self.step("moving")
        self.assertEqual(len(self.said), 1)

    def test_the_arm_stays_until_the_sentence_is_over(self):
        self.step("moving")
        self.step("moving", talking=True, after=1.3)
        self.step("holding", after=3)
        self.assertEqual(self.asked, [("hold", 10.)])
        self.step("holding")
        self.assertFalse(self.narration.done)
        self.step("holding", talking=False)
        self.assertEqual((self.asked[-1], self.narration.done, self.narration.heard, len(self.said)), (("hold", 0), True, True, 1))

    def test_a_sentence_that_ends_on_the_way_does_not_lower_the_arm(self):
        self.step("moving")
        self.step("moving", talking=True)
        self.step("moving", talking=False)
        self.step("moving", after=6)
        self.assertEqual((self.asked, self.narration.done), ([], False))
        self.step("holding")
        self.step("holding")
        self.assertTrue(self.narration.done and self.narration.heard)

    def test_an_arm_that_does_not_follow_is_released(self):
        self.step("moving")
        self.step("holding", error=40.)
        self.assertEqual((self.asked, self.narration.refused, self.narration.done), ([("release", None)], 40., True))

    def test_waist_turn_speaks_found_once_and_never_triggers_on_point(self):
        after, turns = [], []
        self.narration.on_point = lambda: after.append(self.clock)
        self.narration.turning(self.narration.say, final=True)
        self.narration.turning(lambda: turns.append(self.clock), final=False)
        self.step("moving", talking=True)
        self.step("holding", talking=False)
        self.assertEqual((len(self.said), after, turns), (1, [], []))
        self.assertEqual((self.narration.stage, self.narration.turned, self.narration.done), ("pointing", True, True))
        self.assertIn("correction", self.narration.correction(ended={"status": "target_lost_after_recenter"}))

    def test_body_turn_resets_heard_and_holds_until_on_point_finishes(self):
        after, turns = [], []
        self.narration.on_point = lambda: after.append(self.clock)
        self.narration.turning(lambda: turns.append(self.clock), final=False)
        self.step(None, talking=True)
        self.step(None, talking=False)
        self.assertTrue(self.narration.heard)
        self.step("holding", talking=False)
        self.assertEqual((len(turns), len(after), self.narration.stage, self.narration.heard), (1, 1, "pointing", False))
        self.assertEqual(self.asked, [("hold", 10.)])
        self.step("holding", talking=False, after=.2)
        self.assertFalse(self.narration.done)
        self.step("holding", talking=True, after=.3)
        self.step("holding", talking=False, after=1.5)
        self.assertEqual((self.asked[-1], self.narration.done, self.narration.heard), (("hold", 0), True, True))

    def test_body_turn_while_still_speaking_waits_for_earlier_then_on_point(self):
        after = []
        self.narration.on_point = lambda: after.append(self.clock)
        self.narration.turning(lambda: None, final=False)
        self.step("holding", talking=True)
        self.assertEqual((len(after), self.narration.earlier, self.narration.heard), (1, True, False))
        self.step("holding", talking=False, after=6.)
        self.assertFalse(self.narration.done)  # START_S restarts once the earlier sentence ends
        self.step("holding", talking=False, after=1.)
        self.assertFalse(self.narration.done)
        self.step("holding", talking=True, after=.2)
        self.step("holding", talking=False, after=1.)
        self.assertTrue(self.narration.done and self.narration.heard)


class ResultBehindSpeechTest(unittest.IsolatedAsyncioTestCase):
    async def test_an_interruption_lets_the_result_through(self):
        """Pipecat's own TTS base: while it speaks, a tool result waits behind it."""
        from pipecat.frames.frames import (FunctionCallResultFrame, InterruptionFrame, LLMFullResponseEndFrame, LLMFullResponseStartFrame,
                                           LLMTextFrame, TTSAudioRawFrame)
        from pipecat.pipeline.pipeline import Pipeline
        from pipecat.processors.frame_processor import FrameProcessor
        from pipecat.services.tts_service import TTSService
        passed = asyncio.Event()

        class Speech(TTSService):
            async def run_tts(self, text, context_id):
                yield TTSAudioRawFrame(bytes(3200), 16000, 1, context_id=context_id)

        class End(FrameProcessor):
            async def process_frame(self, frame, direction):
                await super().process_frame(frame, direction)
                if isinstance(frame, FunctionCallResultFrame):
                    passed.set()
                await self.push_frame(frame, direction)
        try:
            from pipecat.pipeline.worker import PipelineWorker as Task
            from pipecat.workers.runner import WorkerRunner as Runner
        except ImportError:
            from pipecat.pipeline.runner import PipelineRunner as Runner
            from pipecat.pipeline.task import PipelineTask as Task
        task = Task(Pipeline([Speech(pause_frame_processing=True, sample_rate=16000), End()]))
        runner = asyncio.create_task(Runner(handle_sigint=False).run(task))
        try:
            await asyncio.sleep(.5)
            result = FunctionCallResultFrame(function_name="find_and_point", tool_call_id="c", arguments={}, result={"status": "found"})
            await task.queue_frames([LLMFullResponseStartFrame(), LLMTextFrame("Đợi mình tí nha."), LLMFullResponseEndFrame(), result])
            await asyncio.sleep(1)
            self.assertFalse(passed.is_set())
            await task.queue_frames([InterruptionFrame()])
            await asyncio.wait_for(passed.wait(), 2)
        finally:
            await task.cancel()
            await asyncio.wait([runner], timeout=3)


class ClearOrderTest(unittest.TestCase):
    """2026-12-23: "tìm bình cứu hỏa đi" was transcribed correctly, but the Realtime model listened again and talked about drawing."""

    def test_which_words_are_an_order(self):
        for text, tool in (
            ("tìm bình cứu hỏa đi.", "find_and_point"), ("Tìm mình cứu hỏa đi.", "find_and_point"), ("tim bình cứu hỏa đi.", "find_and_point"),
            ("hãy tìm và chỉ ở bình cứu hỏa đi.", "find_and_point"), ("Bạn tìm đi.", "find_and_point"), ("chỉ vào cái ghế", "find_and_point"),
            ("Ờ thế bạn tìm cho mình cái ghế được không", "find_and_point"), ("đi tới binh cứu hỏa ba trí.", "approach_object"),
            ("tìm và đi tới bình cứu hỏa", "approach_object"), ("bạn đi tới gần, đi tới gần", "approach_object"),
        ):
            self.assertEqual(clear_order(text), tool, text)
        for text in ("chỉ cho mình cách làm bánh", "mình chỉ muốn nghe chuyện", "chỉ cần nói thôi", "tìm hiểu về robot đi", "đừng tìm bình cứu hỏa",
                     "tìm bình cứu hỏa thôi khỏi", "nếu tìm thấy thì sao", "hôm qua mình tìm cái ghế", "đi ra ngoài chơi đi", "dừng lại dừng lại",
                     "tìm bài hát cho bé đi", "bạn thích con gì", "kể chuyện đi tìm kho báu", "bỏ đi", ""):
            self.assertIsNone(clear_order(text), text)
        self.assertEqual(clear_order("đi tới hai bước"), "walk_straight")  # asks back before it walks, see movement.py

    def test_kb002_hands_them_over_as_an_action(self):
        talk = local_talk.LocalTalk()
        for text in ("tìm bình cứu hỏa đi.", "tim bình cứu hỏa đi.", "đi tới bình cứu hoả"):
            self.assertEqual(ask(talk, text), (None, "action"), text)
        self.assertEqual(talk._at_once("cứu mình với, có cháy"), "harm")
        self.assertEqual(talk._at_once("cháy rồi, gọi cấp cứu"), "harm")

    def hand_over(self, text, why, tools=("find_and_point", "approach_object"), call=None):
        sent = []

        async def run():
            async def send(event):
                sent.append(event.model_dump(exclude_none=True))

            async def answer(text, over):
                return None, why
            wire = turn_wire.TurnWire(types.SimpleNamespace(send_client_event=send, has_function=lambda name: name in tools))
            wire.local = types.SimpleNamespace(answer=answer, ready=lambda: None, call=call, gesture=local_talk.LocalTalk.gesture)
            wire.current = turn = turn_wire.Turn(confirmed=True, final=True)
            turn.text = text
            wire._try_local(turn)
            await turn.attempt
        asyncio.run(run())
        return sent

    def test_a_gesture_goes_out_as_the_one_that_was_understood(self):
        for call in (("perform_gesture", {"gesture_id": "heart"}), ("perform_gesture", {"gesture_id": "cool_pose"})):
            [event] = self.hand_over("làm cho tôi xem đi", "action", ("perform_gesture",), call)
            self.assertEqual(event["response"]["tool_choice"], {"type": "function", "name": "perform_gesture"})
            self.assertIn('"gesture_id": "%s"' % call[1]["gesture_id"], event["response"]["instructions"])
        [event] = self.hand_over("vẫy tay đi", "action", (), ("perform_gesture", {"gesture_id": "wave"}))
        self.assertNotIn("response", event)  # the gestures are switched off: the model says so

    def test_kb002_knows_the_gesture_by_rule_or_by_its_model(self):
        asked = []

        def model(messages, **_):
            asked.append(messages[-1]["content"])
            return "wave"
        talk = local_talk.LocalTalk(model)
        for text, gesture, by_model in (("bắt tay với tôi nào", "handshake", False), ("giơ tay chào đi", "wave", True), ("chào khách đi bạn", "wave", True),
                                        ("bạn vẫy tay đẹp thế", None, False), ("ai bắt tay bạn thế", None, False), ("bạn vừa vẫy tay à", None, False),
                                        ("mẹ bảo vẫy tay đi", None, False), ("đừng vẫy tay", None, False), ("tìm cái ghế đi", None, False)):
            asked.clear()
            said, _ = ask(talk, text)
            self.assertEqual((said, talk.call), (None, gesture and ("perform_gesture", {"gesture_id": gesture})), text)
            self.assertEqual(bool(asked), by_model, text)
        self.assertEqual(ask(local_talk.LocalTalk(), "giơ tay chào đi"), (None, "action"))  # without its model the Realtime model decides

    def test_the_words_go_out_with_the_tool(self):
        [event] = self.hand_over("Tìm mình cứu hỏa đi.", "action")
        self.assertEqual((event["type"], event["response"]["tool_choice"]), ("response.create", {"type": "function", "name": "find_and_point"}))
        self.assertIn("Tìm mình cứu hỏa đi.", event["response"]["instructions"])
        for text, why, tools in (("vẫy tay đi", "action", ("find_and_point",)), ("dừng lại", "stop", ("find_and_point",)), ("tìm cái ghế", "action", ())):
            [event] = self.hand_over(text, why, tools)
            self.assertNotIn("response", event, text)


if __name__ == "__main__":
    unittest.main()
