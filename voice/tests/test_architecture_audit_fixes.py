"""Regression tests for the 2026-12-26 end-to-end voice/vision architecture audit (Items #1-#5)."""
from __future__ import annotations

import asyncio
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pipecat.adapters.schemas.function_schema import FunctionSchema

from hb_voice import local_talk, movement, turn_wire
from hb_voice.camera_consent import CameraConsent, clear_order, destination, requests_look
from hb_voice.kb002 import router
from hb_voice.kb002.person_identity import FaceSample, MatchResult, PersonStore
from hb_voice.vision_reply import VisionReplyCoordinator, events
from hb_voice.vision_tools import CameraCapture, VisionToolController


class FakeRealtimeLLM:
    def __init__(self):
        self.realtime_ready = True
        self.sent_events = []
        self.tool_outputs = []
        self.responses_requested = 0
        self.claimed = set()

    def track_tool_responses(self):
        pass

    async def wait_tool_response(self, call_id, timeout_s):
        return (1, "completed")

    def pending_tool_calls(self):
        return False

    async def send_client_event(self, evt):
        self.sent_events.append(evt)

    def claim_tool_output(self, call_id):
        self.claimed.add(call_id)

    async def send_tool_output(self, call_id, result):
        self.tool_outputs.append((call_id, result))

    async def request_response(self):
        self.responses_requested += 1


class DummyPermit:
    valid = True
    turn_id = 1

    def check(self):
        pass


class ArchitectureAuditFixesTest(unittest.IsolatedAsyncioTestCase):
    async def test_only_followup_done_removes_image_including_pipecat_fallback(self):
        for reply in ((1, "completed"), (2, "completed"), None):
            llm = FakeRealtimeLLM()
            llm.wait_tool_response = AsyncMock(return_value=reply)
            coord = VisionReplyCoordinator(llm, timeout_ms=1000)
            item = events.ConversationItem(type="message", role="user", content=[])
            await coord.complete_image_call(turn_id=1, call_id="c", permit=DummyPermit(),
                                            image_item=item, result={}, result_callback=AsyncMock())
            await coord.observe_response('{"type":"response.created","response":{"id":"new"}}')
            await coord.observe_response('{"type":"response.done","response":{"id":"old"}}')
            self.assertEqual(len(llm.sent_events), 1)
            await coord.observe_response('{"type":"response.done","response":{"id":"new"}}')
            await coord.clear_active_image()
            self.assertEqual(len(llm.sent_events), 2)
            self.assertTrue(item.id)
            self.assertEqual(llm.sent_events[-1].item_id, item.id)

    async def test_item1_vision_reply_keeps_at_most_one_image_and_clears_on_movement(self):
        llm = FakeRealtimeLLM()
        coord = VisionReplyCoordinator(llm, timeout_ms=1000)
        cb = AsyncMock()

        img1 = events.ConversationItem(type="message", role="user", content=[], id="img_001")
        img2 = events.ConversationItem(type="message", role="user", content=[], id="img_002")

        await coord.complete_image_call(
            turn_id=1, call_id="c1", permit=DummyPermit(), image_item=img1, result={"ok": True}, result_callback=cb
        )
        creates = [e for e in llm.sent_events if getattr(e, "type", "") == "conversation.item.create"]
        deletes = [e for e in llm.sent_events if getattr(e, "type", "") == "conversation.item.delete"]
        self.assertEqual([e.item.id for e in creates], ["img_001"])
        self.assertEqual(deletes, [])

        # Second inspect_camera automatically evicts img_001 before attaching img_002
        await coord.complete_image_call(
            turn_id=2, call_id="c2", permit=DummyPermit(), image_item=img2, result={"ok": True}, result_callback=cb
        )
        deletes = [e for e in llm.sent_events if getattr(e, "type", "") == "conversation.item.delete"]
        self.assertEqual([e.item_id for e in deletes], ["img_001"])

        # Camera movement via CameraConsent evicts img_002 immediately
        vision = VisionToolController(network_interface="offline")
        vision.reply = coord
        consent = CameraConsent.for_controller(vision, local_turns=True)
        turned = []

        async def handle_turn(params):
            turned.append(params.arguments)
            await params.result_callback({"ok": True, "status": "completed"})

        gated = consent.gate([
            FunctionSchema(name="turn_view", description="turn", properties={}, required=[], handler=handle_turn),
        ])
        consent.open_turn()
        consent.observe("quay sang trái đi", "u1")
        p = SimpleNamespace(function_name="turn_view", arguments={"side": "left"}, result_callback=AsyncMock())
        await gated[0].handler(p)

        self.assertEqual(turned, [{"side": "left"}])
        deletes = [e for e in llm.sent_events if getattr(e, "type", "") == "conversation.item.delete"]
        self.assertEqual([e.item_id for e in deletes], ["img_001", "img_002"])

    async def test_item2a_approach_object_when_acting_keeps_explicit_destination_in_sync(self):
        self.assertEqual(destination("Đi đến bình cứu hỏa đi."), "bình cứu hỏa")
        self.assertIsNone(destination("đi tới đó đi"))

        class DummyService:
            def has_function(self, name):
                return name in ("approach_object", "perform_gesture", "inspect_camera")

            def can_stop(self):
                return True

        sent = []
        confirmed = []
        thinks = []
        wire = turn_wire.TurnWire(DummyService())
        wire._send = AsyncMock(side_effect=lambda ev: sent.append(ev))
        wire._ran_at = time.monotonic()  # self.acting == True
        wire.local = local_talk.LocalTalk()
        wire.order_line = AsyncMock(return_value="À, mình dò đường chút nha!")
        wire.aside = AsyncMock(side_effect=lambda line, **kw: confirmed.append(line) or True)
        wire._think = lambda turn, step="": thinks.append((turn.text, step))

        # Explicit target ("Đi đến bình cứu hỏa đi.") while acting=True: BOTH confirms AND forces order_event(approach_object)
        t1 = turn_wire.Turn(confirmed=True, text="Đi đến bình cứu hỏa đi.")
        wire.current = t1
        wire._words_known(t1)
        await asyncio.sleep(0.02)
        t1.trying = True
        t1.attempt = asyncio.current_task()
        wire._ask_local = AsyncMock(return_value=(None, "action"))
        await wire._local_answer(t1)

        self.assertEqual(confirmed, ["À, mình dò đường chút nha!"])
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0].response.tool_choice, {"type": "function", "name": "approach_object"})
        self.assertIn("bình cứu hỏa", sent[0].response.instructions)

        # Vague target ("đi tới đó đi") while acting=True and no place: NEITHER confirms order NOR forces approach_object
        sent.clear()
        confirmed.clear()
        t2 = turn_wire.Turn(confirmed=True, text="đi tới đó đi")
        wire.current = t2
        wire._words_known(t2)
        await asyncio.sleep(0.02)
        t2.trying = True
        t2.attempt = asyncio.current_task()
        await wire._local_answer(t2)
        self.assertEqual(confirmed, [])
        self.assertIsNone(getattr(getattr(sent[0], "response", None), "tool_choice", None))

        # Item 4c: Clear gesture ("Ờ, tạo cái dáng ngầu đi.") while acting=True never fires thinking filler
        thinks.clear()
        t3 = turn_wire.Turn(confirmed=True, text="Ờ, tạo cái dáng ngầu đi.")
        wire._asks.append(turn_wire._Ask(t3, "a1", direct=True, done=False, ordered=False))
        wire._words_known(t3)
        self.assertEqual(thinks, [])

    async def test_item2b_blind_look_offer_connects_next_turn_yes_and_turns_back(self):
        def blind_llm(*args, **kwargs):
            system = args[0][0]["content"]
            if "Kiểm định viên" in system:
                return "SUPPORTED"
            if "Chọn đúng 1 miền" in system:
                return "social"
            if "nhãn giao tiếp" in system:
                return "chat"
            return "Em không thể nhìn thấy phía sau nên chưa biết được ạ."

        talk = local_talk.LocalTalk(llm=blind_llm)
        consent = CameraConsent(local_turns=True, wait_s=0.05)

        over = asyncio.Event()
        over.set()
        consent.open_turn()
        consent.observe("Anh ở đằng sau em ấy.", "u1")
        with patch.object(local_talk.v3, "safe_chat_fallback", return_value="Bạn muốn mình nhìn thử xem sao không?"):
            reply_text, why = await talk.answer("Anh ở đằng sau em ấy.", over)
        self.assertIsNotNone(reply_text)
        self.assertIn("nhìn thử xem sao không?", reply_text.lower())
        consent.note_local_assistant("Anh ở đằng sau em ấy.", reply_text)

        # Next turn: user says "Có có." -> LocalTalk routes immediately to "look" and CameraConsent turns "back" first!
        consent.open_turn()
        consent.observe("Có có.", "u2")
        ans2, why2 = await talk.answer("Có có.", over)
        self.assertIsNone(ans2)
        self.assertEqual(why2, "look")

        events_log = []

        async def do_turn(params):
            events_log.append(("turn_view", params.arguments))
            await params.result_callback({"ok": True, "status": "completed"})

        async def do_look(params):
            events_log.append(("inspect_camera", params.arguments))
            await params.result_callback({"ok": True})

        gated = consent.gate([
            FunctionSchema(name="turn_view", description="turn", properties={}, required=[], handler=do_turn),
            FunctionSchema(name="inspect_camera", description="look", properties={}, required=[], handler=do_look),
        ])
        look_tool = next(t for t in gated if t.name == "inspect_camera")
        p = SimpleNamespace(function_name="inspect_camera", arguments={}, result_callback=AsyncMock())
        await look_tool.handler(p)
        self.assertEqual(events_log[0], ("turn_view", {"side": "back"}))
        self.assertEqual(events_log[1][0], "inspect_camera")
        self.assertEqual(events_log[1][1].get("where"), "một phần phía sau bạn")

    async def test_item3_orphan_tiny_face_does_not_inject_people_detected_while_body_match_preserved(self):
        with tempfile.TemporaryDirectory() as td:
            store = PersonStore(f"{td}/people.json", match_threshold=0.6, margin_threshold=0.1)
            store.import_admin(
                admin_id="k1",
                display_name="Khánh",
                call_name="anh Khánh",
                samples=[FaceSample(faces=1, quality=0.9, vector=[1.0, 0.0, 0.0])],
            )

            class StubMemory:
                def __init__(self, st, sample_val, match_val):
                    self.store = st
                    self._sample = sample_val
                    self._match = match_val

                async def sample(self, jpeg, purpose):
                    return self._sample

                def match_sample(self, sample):
                    return self._match

            def make_ctrl(mem):
                c = VisionToolController(network_interface="offline")
                c.reply = VisionReplyCoordinator(FakeRealtimeLLM())
                c._permit.turn_id = 1
                c._capture_authorized = lambda *a, **kw: CameraCapture(jpeg=b"\xff\xd8\xff\xd9", elapsed_ms=5.0, sha256="a" * 64)
                c.face_memory = mem
                c.current_person = lambda: (None, "bạn", "mình")
                return c

            # Case A: faces=1, body_persons=0, no profile match -> NO people_detected=1 injected!
            c_orphan = make_ctrl(StubMemory(
                store,
                FaceSample(faces=1, quality=0.52, vector=[0.0, 1.0, 0.0], body_persons=0),
                MatchResult(status="unknown"),
            ))
            p_a = SimpleNamespace(tool_call_id="c_a", arguments={}, result_callback=AsyncMock())
            await c_orphan.inspect_camera(p_a)
            res_a = p_a.result_callback.await_args.args[0]
            self.assertIsNone(res_a["recognized_person"])
            self.assertNotIn("people_detected", res_a)
            self.assertIn("0 thân người", res_a["guidance"])

            # Case B: faces=0, body_persons=1, no profile match (real stranger turned away) -> people_detected=1 kept
            c_body_stranger = make_ctrl(StubMemory(
                store,
                FaceSample(faces=0, quality=0.0, vector=None, body_persons=1),
                MatchResult(status="no_face"),
            ))
            p_b = SimpleNamespace(tool_call_id="c_b", arguments={}, result_callback=AsyncMock())
            await c_body_stranger.inspect_camera(p_b)
            res_b = p_b.result_callback.await_args.args[0]
            self.assertEqual(res_b["people_detected"], 1)

            # Case C: faces=0, body_persons=1, matched via SessionBodyMemory (clothing pixel match!) -> anh Khánh preserved!
            c_body_known = make_ctrl(StubMemory(
                store,
                FaceSample(faces=0, quality=0.0, vector=None, body_persons=1, body_vector=[0.5] * 96),
                MatchResult(status="matched", person_id="p-1", display_name="Khánh", call_name="anh Khánh", source="body"),
            ))
            p_c = SimpleNamespace(tool_call_id="c_c", arguments={}, result_callback=AsyncMock())
            await c_body_known.inspect_camera(p_c)
            res_c = p_c.result_callback.await_args.args[0]
            self.assertEqual(res_c["recognized_person"], "anh Khánh")
            self.assertEqual(res_c["addressing"], {"robot_self": "em", "call_user": "anh Khánh"})

    async def test_item4_xem_mot_vong_and_direct_side_look_routing(self):
        # "Xem một vòng đi." -> turn_circle, while "Nhìn một vòng tìm cái ghế" -> find_and_point
        self.assertEqual(movement.circle_order("Xem một vòng đi."), "left")
        self.assertEqual(clear_order("Xem một vòng đi."), "turn_circle")
        self.assertEqual(clear_order("Nhìn một vòng đi."), "turn_circle")
        self.assertIsNone(clear_order("Đừng nhìn một vòng đi."))
        self.assertEqual(clear_order("Nhìn xung quanh một vòng đi."), "turn_circle")
        self.assertIsNone(movement.circle_order("Nhìn một vòng tìm cái ghế"))
        self.assertEqual(clear_order("Nhìn một vòng tìm cái ghế"), "find_and_point")

        # "Bên phải có cái gì ấy?" -> immediate look group + automatic turn_view(right) before inspect_camera
        self.assertTrue(requests_look("Bên phải có cái gì ấy?"))
        self.assertEqual(router.route("Bên phải có cái gì ấy?", router.State()).group, "look")

        consent = CameraConsent(local_turns=True, wait_s=0.05)
        calls = []

        async def do_turn(params):
            calls.append(("turn_view", params.arguments))
            await params.result_callback({"ok": True, "status": "completed"})

        async def do_look(params):
            calls.append(("inspect_camera", params.arguments))
            await params.result_callback({"ok": True})

        gated = consent.gate([
            FunctionSchema(name="turn_view", description="turn", properties={}, required=[], handler=do_turn),
            FunctionSchema(name="inspect_camera", description="look", properties={}, required=[], handler=do_look),
        ])
        look_tool = next(t for t in gated if t.name == "inspect_camera")

        consent.open_turn()
        consent.observe("Bên phải có cái gì ấy?", "u1")
        await look_tool.handler(SimpleNamespace(function_name="inspect_camera", arguments={}, result_callback=AsyncMock()))
        self.assertEqual(calls[0], ("turn_view", {"side": "right"}))
        self.assertEqual(calls[1][0], "inspect_camera")
        self.assertEqual(calls[1][1].get("where"), "bên phải bạn")

        # Contrast: "Cái ghế bên phải màu gì?" looks at the chair in front WITHOUT turning 90 deg right
        calls.clear()
        consent.open_turn()
        consent.observe("Cái ghế bên phải màu gì?", "u2")
        await look_tool.handler(SimpleNamespace(function_name="inspect_camera", arguments={}, result_callback=AsyncMock()))
        self.assertEqual([c[0] for c in calls], ["inspect_camera"])

    async def test_item5_mic_silence_watchdog_pauses_while_robot_is_speaking(self):
        from hb_voice.gate import AudioGate
        from hb_voice.input import AlsaMicBridge

        gate = AudioGate("/tmp/offline-audit.sock")
        mic = AlsaMicBridge(
            device="plughw:CARD=BOYALINK,DEV=0",
            sample_rate=16000,
            gate=gate,
            silence_s=20.0,
            switch_mode="manual",
        )
        deaf_notices = []

        async def on_deaf(kind: str) -> bool:
            deaf_notices.append(kind)
            return True

        mic.set_deaf_callback(on_deaf)
        silent_pcm = b"\x00\x00" * 1600

        # Robot starts telling a long 90s story (voice_speaking=True)
        await gate.set_voice_speaking(True)
        t0 = time.monotonic()
        clock = [t0]
        with patch("hb_voice.input.time", SimpleNamespace(monotonic=lambda: clock[0])):
            mic._note_audio_content(silent_pcm)
            for step in range(4):  # 4 x 25s = 100s of BOYALINK silence while robot speaks
                clock[0] += 25.0
                mic._note_audio_content(silent_pcm)
            await asyncio.sleep(0)
            self.assertEqual(mic._silent_reports, 0)
            self.assertEqual(deaf_notices, [])

            # Now robot finishes speaking; 3 x 25s of true silence triggers deaf notice normally
            await gate.set_voice_speaking(False)
            for step in range(3):
                clock[0] += 25.0
                mic._note_audio_content(silent_pcm)
        await asyncio.sleep(0)
        self.assertEqual(mic._silent_reports, 3)
        self.assertEqual(deaf_notices, ["silent"])


if __name__ == "__main__":
    unittest.main()
