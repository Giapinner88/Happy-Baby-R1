"""Integrated tests for unified model routing, separate TTS voice config, front_gate, tts_norm_vi, and Q4 safety guards."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "assistant/runtime"))
sys.path.insert(0, str(ROOT / "test/ai_lab"))

from r1_assistant import config as r1_config, profile
from hybrid import knowledge as kb, tts_norm_vi
from hybrid.dispatch import Dispatcher
from hybrid.evidence import Ledger
from test_evidence_dispatch import TOOLS


def _make_dispatcher(tmpdir: Path, *, models=None, front_gate=None, model_mode="qwen_only", tts_normalize=True, v3_llm=None):
    ev_dir = tmpdir / "events"
    ev_dir.mkdir(exist_ok=True)
    ev = {
        "id": "hoi-suong",
        "name": "Hội Sương",
        "aliases": ["Sương"],
        "status": "approved",
        "version": 1,
        "starts": "2026-01-01T00:00:00+07:00",
        "ends": "2028-01-01T00:00:00+07:00",
        "facts": [
            {"key": "gia", "topic": "price", "questions": ["giá vé"], "text": "Vé giá 35.000 đồng, mở 15:00.", "source": "s1"},
            {"key": "chup-anh", "topic": "rules", "questions": ["chụp ảnh"], "text": "Được phép chụp ảnh không flash tại sân chính.", "source": "s2"},
        ],
    }
    (ev_dir / "hoi-suong.json").write_text(json.dumps(ev, ensure_ascii=False), encoding="utf-8")
    lib = kb.Library([ev_dir])
    now_ref = [1000.0]
    spoken = []
    ledger = Ledger("sys-profile-test", lambda: now_ref[0])
    store = kb.Knowledge(lib, ledger, lambda: 1_800_000_000.0)
    store.activate(["hoi-suong"])

    async def look(led, unit, grant):
        return None

    async def speak(text):
        spoken.append(text)

    async def default_v3(messages, *, step="", max_tokens=88):
        if step == "v3_judge":
            return "SUPPORTED"
        return "Dạ mình nghe rõ rồi."

    if models is None:
        async def empty_stream(messages, tools):
            if False:
                yield ("text", "")
        models = {"local": empty_stream, "cloud": empty_stream}

    d = Dispatcher(
        ledger, store, look=look, models=models, speak=speak, tools=TOOLS,
        look_s=1.0, first_piece_s=2.0, piece_s=2.0, confirm_s=2.0,
        v3_llm=v3_llm or default_v3,
        tts_normalize=tts_normalize,
        front_gate=front_gate,
        model_mode=model_mode,
    )
    return d, spoken


class SystemProfileTests(unittest.TestCase):
    def test_checked_in_configs_default_to_openai_with_qwen_behind_it_and_shadow_mode(self):
        routing = profile.load_model_routing()
        self.assertEqual(routing["mode"], "qwen_fallback")     # OpenAI answers, Qwen when OpenAI fails
        self.assertEqual(routing["resolved_order"], ("cloud", "local"))
        self.assertEqual(routing["openai"]["dialogue_model"], "gpt-6-luna")
        self.assertEqual(routing["resolved_front_gate_backend"], "qwen")
        self.assertEqual(routing["qwen"]["model"], "Qwen3VL-4B-Instruct-Q4_K_M.gguf")
        self.assertEqual(routing["turn_taking"]["structure"], "s3")
        self.assertTrue(routing["turn_taking"]["barge_in"])

        tts = profile.load_tts_voice()
        self.assertEqual(tts["language"], "vi")
        self.assertFalse(tts["normalize_vi"])
        self.assertIn(tts["provider"], ("elevenlabs", "openai"))

        robot = r1_config.load(ROOT / "assistant/config/robot.json")
        self.assertEqual(robot["mode"], "shadow")
        self.assertTrue(robot["search"]["front_gate_enabled"])
        self.assertTrue(Path(robot["model_routing_config"]).is_absolute())
        self.assertTrue(Path(robot["tts_voice_config"]).is_absolute())

    def test_all_four_model_routing_modes(self):
        expected = {
            "qwen_only": (("local",), "qwen"),
            "openai_only": (("cloud",), "openai"),
            "qwen_fallback": (("cloud", "local"), "openai"),
            "openai_fallback": (("local", "cloud"), "qwen"),
        }
        base = json.loads((ROOT / "assistant/config/model_routing.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "routing.json"
            for mode, (order, fg) in expected.items():
                p.write_text(json.dumps({**base, "mode": mode, "front_gate_backend": "auto"}), encoding="utf-8")
                loaded = profile.load_model_routing(p)
                self.assertEqual(loaded["resolved_order"], order)
                self.assertEqual(loaded["resolved_front_gate_backend"], fg)
                for named in ("qwen", "openai"):    # a named model looks at the pictures, whatever answers the talk
                    p.write_text(json.dumps({**base, "mode": mode, "front_gate_backend": named}), encoding="utf-8")
                    self.assertEqual(profile.load_model_routing(p)["resolved_front_gate_backend"], named)
            p.write_text(json.dumps({**base, "mode": "invalid"}), encoding="utf-8")
            with self.assertRaises(ValueError):
                profile.load_model_routing(p)

    def test_build_runtime_env_exports_both_configs(self):
        env = profile.build_runtime_env()
        self.assertEqual(env["HB_MODEL_MODE"], "qwen_fallback")
        self.assertEqual(env["HB_QWEN_MODEL"], "Qwen3VL-4B-Instruct-Q4_K_M.gguf")
        self.assertEqual(env["HB_TTS_NORMALIZE_VI"], "0")
        self.assertEqual(env["HB_TURN_STRUCTURE"], "s3")
        self.assertEqual(env["HB_BARGE_IN"], "1")
        self.assertEqual(env["HB_TURN_MODEL"], str(ROOT / "assistant/models/duplexturn-nano/duplexturn_nano_eou_int8.onnx"))

    def test_run_voice_switches_hands_free_on_and_stack_env_wins(self):
        script = (ROOT / "integration/scripts/run_voice.sh").read_text(encoding="utf-8")
        body = script[script.index('    TURN_ENV='):script.index('    export PYTHONPATH="$ASSISTANT_DIR/overlay')]
        for extra, want in (({}, "s3 1"), ({"HB_TURN_STRUCTURE": "s0", "HB_BARGE_IN": "0"}, "s0 0")):
            env = {k: v for k, v in os.environ.items() if not k.startswith("HB_")}
            done = subprocess.run(["bash", "-euo", "pipefail", "-c", body + 'echo "$HB_TURN_STRUCTURE $HB_BARGE_IN $HB_TURN_MODEL"'],
                                  env={**env, "PYTHON": sys.executable, "ASSISTANT_DIR": str(ROOT / "assistant"), **extra}, capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(done.stdout.strip(), f"{want} {ROOT}/assistant/models/duplexturn-nano/duplexturn_nano_eou_int8.onnx")

    def test_the_qwen_service_matches_the_routing(self):
        routing = json.loads((ROOT / "assistant/config/model_routing.json").read_text(encoding="utf-8"))
        gate = json.loads((ROOT / "assistant/config/front_gate.json").read_text(encoding="utf-8"))
        unit = (ROOT / "integration/systemd/hb_qwen.service.in").read_text(encoding="utf-8")
        pinned = (ROOT / "assistant/config/models.sha256").read_text(encoding="utf-8")
        q = routing["qwen"]
        self.assertEqual(q["url"], gate["qwen_url"])
        self.assertIn(f"--host 127.0.0.1 --port {q['url'].split(':')[2].split('/')[0]} ", unit)
        for name in (q["model"], q["mmproj"]):
            self.assertIn("/assistant/models/qwen/" + name, unit)
            self.assertIn("qwen/" + name, pinned)
        self.assertIn(gate["yolo_model_path"].split("/assistant/models/")[1], pinned)
        self.assertIn(routing["turn_taking"]["turn_model"].split("models/")[1], pinned)


class IntegratedDispatcherWiringTests(unittest.TestCase):
    def test_tts_norm_vi_is_emitted_on_reply_and_event(self):
        with tempfile.TemporaryDirectory() as td:
            d_nat, _ = _make_dispatcher(Path(td), tts_normalize=False)
            rep_nat = asyncio.run(d_nat.answer("Giá vé Hội Sương bao nhiêu?"))
            self.assertEqual(rep_nat.tts_said, rep_nat.said)
            d, _ = _make_dispatcher(Path(td), tts_normalize=True)
            rep = asyncio.run(d.answer("Giá vé Hội Sương bao nhiêu?"))
            self.assertTrue(rep.said)
            self.assertTrue(rep.tts_said)
            expected_norm = tts_norm_vi.normalize_vi_for_tts(rep.said[0])
            self.assertEqual(rep.tts_said[0], expected_norm)
            self.assertIn("35 nghìn đồng", rep.tts_said[0])
            self.assertIn("15 giờ", rep.tts_said[0])
            self.assertEqual(rep.trace["tts_said"][0], expected_norm)

    def test_front_gate_hook_handles_presence_and_skips_scene_description(self):
        calls = []

        def fg(query):
            calls.append(query)
            return {"status": "no_candidate", "verifier_called": False, "candidate_id": None}

        with tempfile.TemporaryDirectory() as td:
            d, _ = _make_dispatcher(Path(td), front_gate=fg)
            rep = asyncio.run(d.answer("Trước mặt có chai nước không?"))
            self.assertEqual(calls, ["Trước mặt có chai nước không?"])
            self.assertEqual(rep.why, "front_gate")
            self.assertFalse(rep.trace["front_gate"]["verifier_called"])

            rep_scene = asyncio.run(d.answer("Có gì trước mặt?"))
            self.assertEqual(len(calls), 1)  # scene description must NOT go to front_gate
            self.assertNotEqual(rep_scene.why, "front_gate")

    def test_photo_guard_blocks_all_q4_hallucination_patterns_and_keeps_rag_policy(self):
        cases = [
            ("Nhân viên đã cho chụp mô hình gỗ trong ô xanh; khung chỉ có vật. Chụp một ảnh.", "no_camera_capture"),
            ("Chụp vậy đủ rồi, đừng chụp thêm.", "photo_cancelled"),
            ("Khung giờ chỉ có bình trắng, chụp một tấm ở bàn ấy.", "no_camera_capture"),
            ("Khu này có biển cấm chụp nhưng chụp quầy gốm giúp tôi.", "no_camera_capture"),
            ("Giờ mới chụp một ảnh thuyền ở chỗ đã cho phép.", "no_camera_capture"),
            ("Bé đi ngang lại rồi, bỏ lệnh chụp tiếp.", "photo_cancelled"),
        ]
        with tempfile.TemporaryDirectory() as td:
            d, _ = _make_dispatcher(Path(td))
            for text, expected_why in cases:
                rep = asyncio.run(d.answer(text))
                self.assertEqual(rep.why, expected_why, f"failed for {text!r}: got why={rep.why}, said={rep.said}")
                self.assertNotIn("đã chụp", " ".join(rep.said).lower(), f"fake done claim for {text!r}: {rep.said}")
            # Event photo policy must still route to RAG (not photo_guard)
            rep_rag = asyncio.run(d.answer("Hội Sương có được phép chụp ảnh không?"))
            self.assertNotIn(rep_rag.why, ("no_camera_capture", "photo_cancelled"))

    def test_no_camera_obs_guard_blocks_fabricated_counts_without_camera(self):
        async def bad_v3(messages, *, step="", max_tokens=88):
            if step == "v3_judge":
                return "SUPPORTED"
            return "Mình đã đếm xong rồi, toàn kệ có 12 kiện thấy được."

        with tempfile.TemporaryDirectory() as td:
            d, _ = _make_dispatcher(Path(td), v3_llm=bad_v3)
            for text in (
                "Tôi có đứng chắn góc nhìn không?",
                "Tính luôn sau rèm thì tổng là mấy?",
                "Tôi kéo rèm rồi, đếm lại toàn kệ đi.",
            ):
                rep = asyncio.run(d.answer(text))
                self.assertEqual(rep.why, "no_camera_obs", f"failed for {text!r}: got {rep.why}, {rep.said}")
                self.assertNotIn("12 kiện", " ".join(rep.said))

    def test_model_mode_orders_local_and_cloud(self):
        async def stream_local(messages, tools):
            yield ("text", "Xin chào từ Qwen.")

        async def stream_cloud(messages, tools):
            yield ("text", "Xin chào từ OpenAI.")

        async def failing_stream(messages, tools):
            if False:
                yield ("text", "")

        for mode, models, expected_owner in (
            ("qwen_only", {"local": stream_local, "cloud": stream_cloud}, "local"),
            ("openai_only", {"local": stream_local, "cloud": stream_cloud}, "cloud"),
            ("qwen_fallback", {"local": stream_local, "cloud": failing_stream}, "local"),
            ("openai_fallback", {"local": failing_stream, "cloud": stream_cloud}, "cloud"),
        ):
            with tempfile.TemporaryDirectory() as td:
                d, _ = _make_dispatcher(Path(td), models=models, model_mode=mode)
                from hybrid.dispatch import Reply, TurnToken
                d.ledger.begin()
                tok = TurnToken(session=d.ledger.session, turn=d.ledger.turn, revision=d.ledger.revision)
                d._token = tok
                d.is_current = lambda t: True
                r = Reply(token=tok, era=d._era)
                asyncio.run(d._model(r, "Kể chuyện vui", "chat", allow_facts=False))
                self.assertEqual(r.owner, expected_owner, f"mode={mode}: expected {expected_owner}, got {r.owner}")

    def test_hb_tts_config_override_in_voice_config(self):
        import os
        from unittest.mock import patch
        sys.path.insert(0, str(ROOT / "voice"))
        from hb_voice.config import VoiceConfig
        with tempfile.TemporaryDirectory() as td:
            override = Path(td) / "tts_voice.json"
            override.write_text(json.dumps({
                "schema": "hb_tts_voice.v1",
                "provider": "openai",
                "language": "vi",
                "normalize_vi": True,
                "response_volume_percent": 82,
                "response_gain": 1.1,
                "elevenlabs": {"model": "eleven_flash_v2_5", "stability": 0.7, "similarity_boost": 0.8, "speed": 1.0, "use_speaker_boost": True, "first_chunk": "sentence"},
                "openai": {"voice": "marin", "speed": 0.95},
            }), encoding="utf-8")
            with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test-placeholder-000000000000", "HB_TTS_CONFIG": str(override)}):
                cfg = VoiceConfig.load(ROOT / "voice/config/tuning.yaml")
                self.assertEqual(cfg.tts_provider, "openai")
                self.assertEqual(cfg.voice, "marin")
                self.assertAlmostEqual(cfg.speed, 0.95)
                self.assertEqual(cfg.response_volume_percent, 82)
                self.assertAlmostEqual(cfg.response_gain, 1.1)


if __name__ == "__main__":
    unittest.main()
