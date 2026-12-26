"""Unit, contract, and real-YOLO26n tests for KB002 V4 coarse-to-fine front gate."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[3]
P4 = ROOT / "assistant/app/experiments/r1_object_grounding/p4_search"
P5 = ROOT / "assistant/app/experiments/r1_object_grounding/p5_voice_search"
RT = ROOT / "assistant/runtime"
for _p in (str(P4), str(P5), str(RT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import front_gate as fg  # noqa: E402
import search as search_mod  # noqa: E402
import backends as p4_backends  # noqa: E402


def _sharp_image(seed: int = 1, w: int = 640, h: int = 480) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = rng.integers(30, 220, size=(h, w, 3), dtype=np.uint8)
    cv2.rectangle(img, (180, 120), (460, 380), (0, 0, 220), -1)
    cv2.rectangle(img, (180, 120), (460, 380), (255, 255, 255), 3)
    return img


def _blurry_image(w: int = 640, h: int = 480) -> np.ndarray:
    return np.full((h, w, 3), 128, dtype=np.uint8)


class _StubDetector:
    def __init__(self, mapping):
        self.mapping = mapping
        self.calls = 0

    def detect(self, image_bgr, target_class, *, image_id, turn_id, score_threshold=0.25, max_candidates=5):
        self.calls += 1
        items = self.mapping.get(image_id, [])
        if callable(items):
            return items(target_class, image_id, turn_id)
        out = []
        for idx, (cls_name, score, box_px) in enumerate(items, 1):
            if cls_name != target_class or score < score_threshold:
                continue
            h, w = image_bgr.shape[:2]
            x0, y0, x1, y1 = box_px
            out.append({
                "candidate_id": fg.make_candidate_id(image_id, turn_id, idx),
                "tag": f"R{idx}",
                "image_id": image_id,
                "turn_id": turn_id,
                "class_name": cls_name,
                "score": score,
                "bbox_px": list(box_px),
                "bbox_norm_1000": {
                    "x_min": int(round(x0 * 1000 / w)),
                    "y_min": int(round(y0 * 1000 / h)),
                    "x_max": int(round(x1 * 1000 / w)),
                    "y_max": int(round(y1 * 1000 / h)),
                },
            })
            if len(out) >= max_candidates:
                break
        return out


class _RecordingVerifier:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return self.handler(**kwargs)


def _base_search_config(**overrides):
    cfg = json.loads((P4 / "config.json").read_text())
    cfg.update({
        "front_gate": True,
        "enable_body": False,
        "settle_samples": 1,
        "poll_s": 0.01,
        "head_yaws_deg": [25, -25],
        "parallel_perception": True,
    })
    cfg.update(overrides)
    return cfg


def _make_fake_backend(images_by_head: dict, pipeline: fg.FrontGatePipeline, turn_id="t_test"):
    """FeedbackReplay-like backend that records exact head movement order vs perception."""
    class _Backend(p4_backends.FeedbackReplay):
        def __init__(self):
            super().__init__({"synthetic": True})
            self.pipeline = pipeline
            self.turn_id = turn_id
            self.head_history = []
            self.timeline = []
            self.act_calls = 0

        def move_head(self, yaw):
            self.head_history.append(yaw)
            self.timeline.append(("move_head", yaw))
            return super().move_head(yaw)

        def capture_view(self):
            pose = self.state()
            yaw = min(images_by_head, key=lambda k: abs(k - pose["head_yaw_deg"]))
            img_id, img = images_by_head[yaw]
            self.timeline.append(("capture", yaw, img_id))
            return {"pose": pose, "captured_at_s": self.now(), "image_sha256": img_id, "_img": img, "_yaw": yaw}

        def process_view(self, query, captured):
            self.timeline.append(("process_start", captured["_yaw"], captured["image_sha256"]))
            res = self.pipeline.evaluate_view(
                captured["_img"], query, image_id=captured["image_sha256"],
                turn_id=self.turn_id, cancel_event=self.cancelled,
            )
            self.timeline.append(("process_end", captured["_yaw"], res["decision"], res.get("gate_status")))
            return {
                "observation_id": f"obs_{len(self.timeline)}",
                "image_sha256": captured["image_sha256"],
                "pose": captured["pose"],
                "captured_at_s": captured["captured_at_s"],
                "target_heading_deg": captured["pose"]["body_heading_deg"] + captured["pose"]["head_yaw_deg"],
                **res,
            }

        def act(self, observation):
            self.act_calls += 1
            self.timeline.append(("act", observation.get("selected_id")))
            return super().act(observation)

    return _Backend()


# ---------------------------------------------------------------- 1. Query parsing
def test_scene_description_stays_separate():
    assert fg.is_scene_description("Có gì trước mặt?") is True
    assert fg.is_scene_description("Trước mặt có gì vậy?") is True
    assert fg.is_scene_description("Mô tả cảnh phía trước") is True
    assert fg.is_scene_description("Tìm và chỉ ghế đỏ") is False
    assert fg.is_scene_description("Có ghế đỏ trước mặt không?") is False


def test_query_parsing_preserves_raw_and_handles_spatial_and_unsupported():
    q1 = fg.parse_query("Tìm và chỉ cái ghế đỏ bên trái bàn", action="find_and_point")
    assert q1.raw_query == "Tìm và chỉ cái ghế đỏ bên trái bàn"
    assert q1.target_class == "chair"
    assert q1.class_supported is True
    assert "đỏ" in q1.attributes
    assert q1.needs_context_image is True
    assert q1.scope == "search"

    q2 = fg.parse_query("Có ghế đỏ trước mặt không?")
    assert q2.target_class == "chair"
    assert q2.scope == "current_view"
    assert q2.needs_context_image is False

    q3 = fg.parse_query("Tìm bình cứu hỏa", action="find_and_point")
    assert q3.class_supported is False
    assert q3.target_class is None

    q4 = fg.parse_query("Tìm chìa khóa")
    assert q4.class_supported is False

    q5 = fg.parse_query("Tìm bàn chải đánh răng")
    assert q5.class_supported is True
    assert q5.target_class == "toothbrush"

    q6 = fg.parse_query("Đi tới chai nước màu xanh dương", action="approach")
    assert q6.target_class == "bottle"
    assert "xanh dương" in q6.attributes
    assert q6.scope == "search"

    # Color vs fruit disambiguation
    assert fg.parse_query("orange spoon").target_class == "spoon"
    assert "orange" in fg.parse_query("orange spoon").attributes
    assert fg.parse_query("quả cam").target_class == "orange"
    assert fg.parse_query("ghế cam").target_class == "chair"
    assert fg.parse_query("orange").target_class == "orange"


def test_qwen_compact_tag_grammar_and_mapping():
    qv = fg.QwenHttpVerifier("http://127.0.0.1:1/v1/chat/completions")
    assert "ASK" not in qv._build_grammar(["R1"])
    assert "ASK" in qv._build_grammar(["R1", "R2"])
    assert qv._build_grammar(["R1"]).startswith('root ::= "NO" |')
    tmap = {"R1": "c_img1_t1_1", "R2": "c_img1_t1_2"}
    assert qv._decode_tag_reply("YES R2", tmap, "img1", "t1") == {
        "verdict": "selected", "selected_id": "c_img1_t1_2", "candidate_ids": [], "image_id": "img1", "turn_id": "t1"
    }
    assert qv._decode_tag_reply("ASK", tmap, "img1", "t1")["candidate_ids"] == ["c_img1_t1_1", "c_img1_t1_2"]
    assert qv._decode_tag_reply("NO", tmap, "img1", "t1")["verdict"] == "reject"
    assert qv._decode_tag_reply("YES R9", tmap, "img1", "t1")["verdict"] == "invalid"
    assert qv._decode_tag_reply("R1", tmap, "img1", "t1")["verdict"] == "invalid"


# ---------------------------------------------------------------- 2. Mandatory Case 1 & 2
def test_front_object_holds_head_and_never_turns_to_scan():
    img_front = _sharp_image(1)
    img_left = _sharp_image(2)
    det = _StubDetector({"img0": [("chair", 0.91, [180, 120, 460, 380])]})
    head_during_verify = []

    verifier = _RecordingVerifier(
        lambda **kw: (
            head_during_verify.append(backend.head),
            {"verdict": "selected", "selected_id": kw["candidates"][0]["candidate_id"],
             "image_id": kw["image_id"], "turn_id": kw["turn_id"]},
        )[1]
    )
    pipe = fg.FrontGatePipeline({"enabled": True, "verifier_backend": "none"}, detector=det, verifier=verifier)
    backend = _make_fake_backend({0: ("img0", img_front), 25: ("img25", img_left), -25: ("imgm25", img_left)}, pipe)

    res = search_mod.Search(backend, _base_search_config(parallel_perception=True)).run("Tìm và chỉ cái ghế đỏ")
    assert res["status"] == "found"
    assert res["scan_head_turn_count"] == 0
    assert backend.head_history == []
    assert head_during_verify == [0.0]
    assert res["front_gate"]["verifier_calls"] == 1
    assert res["front_gate"]["decisions"][0]["selected_id"].startswith("c_img0_t_test_1")
    assert backend.act_calls == 1


def test_offset_object_skips_verifier_on_clear_front_then_scans():
    img_front = _sharp_image(10)
    img_left = _sharp_image(20)
    det = _StubDetector({
        "img0": [],  # clear front image, no chair
        "img25": [("chair", 0.88, [160, 100, 420, 360])],
        "imgm25": [],
    })
    verifier = _RecordingVerifier(
        lambda **kw: {"verdict": "selected", "selected_id": kw["candidates"][0]["candidate_id"],
                      "image_id": kw["image_id"], "turn_id": kw["turn_id"]}
    )
    pipe = fg.FrontGatePipeline({"enabled": True, "verifier_backend": "none"}, detector=det, verifier=verifier)
    backend = _make_fake_backend({0: ("img0", img_front), 25: ("img25", img_left), -25: ("imgm25", img_left)}, pipe)

    res = search_mod.Search(backend, _base_search_config(parallel_perception=True)).run("Tìm và chỉ cái ghế đỏ")
    assert res["status"] == "found"
    assert len(verifier.calls) == 1
    assert verifier.calls[0]["image_id"] == "img25"  # NEVER called for img0!
    assert res["front_gate"]["decisions"][0]["gate_status"] == "no_candidate"
    assert res["front_gate"]["decisions"][0]["verifier_called"] is False
    assert 25 in backend.head_history


def test_current_view_only_never_scans_or_points():
    img_front = _sharp_image(30)
    det = _StubDetector({"img0": []})
    verifier = _RecordingVerifier(lambda **kw: {"verdict": "reject", "selected_id": None,
                                                 "image_id": kw["image_id"], "turn_id": kw["turn_id"]})
    pipe = fg.FrontGatePipeline({"enabled": True, "verifier_backend": "none"}, detector=det, verifier=verifier)
    backend = _make_fake_backend({0: ("img0", img_front)}, pipe)

    res = search_mod.Search(backend, _base_search_config(current_view_only=True, enable_body=True)).run("Có ghế đỏ trước mặt không?")
    assert res["status"] == "not_found_in_observed_views"
    assert res["scan_head_turn_count"] == 0
    assert res["body_travel_deg"] == 0
    assert backend.head_history == []
    assert backend.act_calls == 0
    assert len(verifier.calls) == 0


# ---------------------------------------------------------------- 3. Color mismatch, ambiguity, context, ID guards
def test_wrong_color_rejected_never_selected():
    img = _sharp_image(40)
    det = _StubDetector({"img0": [("chair", 0.90, [100, 100, 300, 300])]})
    verifier = _RecordingVerifier(lambda **kw: {"verdict": "reject", "selected_id": None,
                                                 "image_id": kw["image_id"], "turn_id": kw["turn_id"],
                                                 "reason": "màu xanh, không phải đỏ"})
    pipe = fg.FrontGatePipeline({"enabled": True, "verifier_backend": "none"}, detector=det, verifier=verifier)
    out = pipe.evaluate_view(img, "Tìm ghế đỏ", image_id="img0", turn_id="t1")
    assert out["decision"] == "not_found"
    assert out["verifier_status"] == "rejected"
    assert out["selected_id"] is None


def test_two_candidates_returns_ask_with_exact_ids():
    img = _sharp_image(41)
    det = _StubDetector({"img0": [("chair", 0.9, [40, 100, 220, 350]), ("chair", 0.85, [380, 100, 560, 350])]})
    verifier = _RecordingVerifier(
        lambda **kw: {"verdict": "ask", "selected_id": None,
                      "candidate_ids": [c["candidate_id"] for c in kw["candidates"][:2]],
                      "clarification": "Có hai cái ghế, bạn muốn cái bên trái hay bên phải?",
                      "image_id": kw["image_id"], "turn_id": kw["turn_id"]}
    )
    pipe = fg.FrontGatePipeline({"enabled": True, "verifier_backend": "none"}, detector=det, verifier=verifier)
    out = pipe.evaluate_view(img, "Tìm ghế", image_id="img0", turn_id="t1")
    assert out["decision"] == "ask"
    assert len(out["candidates"]) == 2
    assert {c["image_id"] for c in out["candidates"]} == {"img0"}
    assert {c["turn_id"] for c in out["candidates"]} == {"t1"}


def test_spatial_query_includes_context_overview():
    img = _sharp_image(42)
    det = _StubDetector({"img0": [("chair", 0.9, [80, 120, 240, 340])]})
    verifier = _RecordingVerifier(
        lambda **kw: {"verdict": "selected", "selected_id": kw["candidates"][0]["candidate_id"],
                      "image_id": kw["image_id"], "turn_id": kw["turn_id"]}
    )
    pipe = fg.FrontGatePipeline({"enabled": True, "verifier_backend": "none"}, detector=det, verifier=verifier)
    out_spatial = pipe.evaluate_view(img, "ghế đỏ bên trái bàn", image_id="img0", turn_id="t1")
    assert out_spatial["used_context_image"] is True
    assert verifier.calls[-1]["context_jpeg"] is not None

    out_plain = pipe.evaluate_view(img, "ghế đỏ", image_id="img0", turn_id="t2")
    assert out_plain["used_context_image"] is False
    assert verifier.calls[-1]["context_jpeg"] is None


@pytest.mark.parametrize("bad_reply,expected_status", [
    ({"verdict": "selected", "selected_id": "c_other_t1_1", "image_id": "img0", "turn_id": "t1"}, "invalid_candidate_id"),
    ({"verdict": "selected", "selected_id": "c_img0_t1_1", "image_id": "WRONG_IMG", "turn_id": "t1"}, "stale_turn"),
    ({"verdict": "selected", "selected_id": "c_img0_t1_1", "image_id": "img0", "turn_id": "OLD_TURN"}, "stale_turn"),
    ({"verdict": "selected", "selected_id": None, "image_id": "img0", "turn_id": "t1"}, "invalid_candidate_id"),
])
def test_ownership_and_turn_mismatch_rejected(bad_reply, expected_status):
    img = _sharp_image(43)
    det = _StubDetector({"img0": [("chair", 0.9, [80, 120, 240, 340])]})
    verifier = _RecordingVerifier(lambda **kw: bad_reply)
    pipe = fg.FrontGatePipeline({"enabled": True, "verifier_backend": "none"}, detector=det, verifier=verifier)
    out = pipe.evaluate_view(img, "ghế", image_id="img0", turn_id="t1")
    assert out["decision"] == "not_found"
    assert out["selected_id"] is None
    assert out["verifier_status"] == expected_status


# ---------------------------------------------------------------- 4. Blur, unsupported, timeout, error, bounded fallback
def test_blurry_image_is_searched_but_nothing_found_stays_open():
    det = _StubDetector({})
    verifier = _RecordingVerifier(lambda **kw: pytest.fail("verifier must not be called on blurry frame"))
    pipe = fg.FrontGatePipeline({"enabled": True, "verifier_backend": "none"}, detector=det, verifier=verifier)
    out = pipe.evaluate_view(_blurry_image(), "Tìm ghế", image_id="blur1", turn_id="t1")
    assert out["decision"] == "not_found"
    assert out["gate_status"] == "unassessable"
    assert out["fallback_reason"] == "blurry_image"
    assert out["verifier_called"] is False
    assert det.calls == 1


def test_unsupported_class_bounded_fallback():
    img = _sharp_image(50)
    det = _StubDetector({})
    fb_calls = []

    def fb(**kw):
        fb_calls.append(kw["image_id"])
        return {"decision": "not_found", "image_id": kw["image_id"], "turn_id": kw["turn_id"], "reason": "chưa thấy"}

    pipe = fg.FrontGatePipeline(
        {"enabled": True, "verifier_backend": "none", "max_fallback_calls": 1},
        detector=det, full_image_fallback=fb,
    )
    r1 = pipe.evaluate_view(img, "Tìm bình cứu hỏa", image_id="u1", turn_id="t1")
    r2 = pipe.evaluate_view(img, "Tìm bình cứu hỏa", image_id="u2", turn_id="t1")
    assert r1["fallback_used"] is True
    assert r2["fallback_used"] is False
    assert len(fb_calls) == 1


def test_verifier_timeout_and_error_report_status_without_guessing():
    img = _sharp_image(51)
    det = _StubDetector({"img0": [("chair", 0.9, [80, 120, 240, 340])]})

    def slow(**kw):
        time.sleep(0.5)
        return {"verdict": "selected", "selected_id": kw["candidates"][0]["candidate_id"],
                "image_id": kw["image_id"], "turn_id": kw["turn_id"]}

    pipe_to = fg.FrontGatePipeline(
        {"enabled": True, "verifier_backend": "none", "verifier_timeout_s": 0.08},
        detector=det, verifier=slow,
    )
    r_to = pipe_to.evaluate_view(img, "Tìm ghế", image_id="img0", turn_id="t1")
    assert r_to["decision"] == "not_found"
    assert r_to["verifier_status"] == "timeout"

    def boom(**kw):
        raise ConnectionError("server down")

    pipe_err = fg.FrontGatePipeline({"enabled": True, "verifier_backend": "none"}, detector=det, verifier=boom)
    r_err = pipe_err.evaluate_view(img, "Tìm ghế", image_id="img0", turn_id="t1")
    assert r_err["decision"] == "not_found"
    assert r_err["verifier_status"] == "unavailable"


# ---------------------------------------------------------------- 5. Cancel drops late result
def test_cancel_during_verifier_drops_late_result():
    img = _sharp_image(60)
    det = _StubDetector({"img0": [("chair", 0.95, [80, 120, 240, 340])]})
    cancel = threading.Event()
    returned_late = threading.Event()

    def slow_then_select(**kw):
        time.sleep(0.25)
        returned_late.set()
        return {"verdict": "selected", "selected_id": kw["candidates"][0]["candidate_id"],
                "image_id": kw["image_id"], "turn_id": kw["turn_id"]}

    pipe = fg.FrontGatePipeline(
        {"enabled": True, "verifier_backend": "none", "verifier_timeout_s": 2.0},
        detector=det, verifier=slow_then_select,
    )
    timer = threading.Timer(0.05, cancel.set)
    timer.start()
    try:
        t0 = time.perf_counter()
        out = pipe.evaluate_view(img, "Tìm ghế", image_id="img0", turn_id="t1", cancel_event=cancel)
        elapsed = time.perf_counter() - t0
    finally:
        timer.cancel()
    assert out["cancelled"] is True
    assert out["decision"] == "not_found"
    assert out["selected_id"] is None
    assert elapsed < 0.22
    returned_late.wait(timeout=1.0)
    assert pipe.snapshot_stats()["cancelled_drops"] == 1


# ---------------------------------------------------------------- 6. 1ab0e8a & contracts & shared runtime wiring
def test_1ab0e8a_answers_and_shared_runtime_wiring(tmp_path, monkeypatch):
    from hb_voice import sayings
    from r1_assistant import backends as rt_backends

    assert len(sayings.FOUND["found"]) == 5
    assert len(sayings.FOUND["not_found_in_observed_views"]) == 3
    a1 = rt_backends._search_answer({"request_id": "req-1"}, "found")
    a2 = rt_backends._search_answer({"request_id": "req-1"}, "found")
    assert a1 == a2 and a1 in sayings.FOUND["found"]

    calls = []
    fake = SimpleNamespace(run_search=lambda query, **opts: calls.append((query, opts)) or {})
    monkeypatch.setattr(rt_backends.importlib, "import_module", lambda name: fake)
    cfg = {
        "camera_lock": str(tmp_path / "camera.lock"), "hb_root": "/x", "runs_dir": "/x", "search_python": "p",
        "search": {"adapter_argv": "/a", "bbox_config": "/b", "vision_config": "/v",
                   "head_only": False, "body_turns": 1, "body_step_deg": 180,
                   "front_gate_enabled": True, "front_gate_config": "/fg.json"},
    }
    rb = rt_backends.RobotBackends.__new__(rt_backends.RobotBackends)
    rb.config = cfg
    rb._check_front({"query": "Có ghế đỏ trước mặt không?"}, threading.Event())
    rb._search({"query": "Tìm ghế đỏ"}, threading.Event(), face_only=False)
    rb._search({"query": "Đi tới ghế đỏ"}, threading.Event(), face_only=True)
    assert calls[0][1]["front_gate"] is True and calls[0][1]["current_view_only"] is True
    assert calls[1][1]["front_gate"] is True and "current_view_only" not in calls[1][1]
    assert calls[2][1]["front_gate"] is True and calls[2][1]["face_only"] is True


def test_server_allows_local_qwen_without_openai_key(tmp_path, monkeypatch):
    import server as p5_server
    fg_cfg = tmp_path / "fg.json"
    fg_cfg.write_text(json.dumps({"enabled": True, "verifier_backend": "qwen"}))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    seen = []

    def fake_popen(cmd, **kw):
        seen.append(cmd)
        raise RuntimeError("stop")

    monkeypatch.setattr(p5_server.subprocess, "Popen", fake_popen)
    with pytest.raises(RuntimeError):
        p5_server.run_search("Tìm ghế", adapter_argv="/a", output_root=tmp_path,
                             front_gate=True, front_gate_config=fg_cfg, current_view_only=True)
    assert "--front-gate" in seen[0]
    assert "--current-view-only" in seen[0]
    assert "--front-gate-config" in seen[0]


def test_a_search_without_the_robot_state_says_so(tmp_path, monkeypatch):
    import server as p5_server

    class Search:
        def __init__(self, command, **_):
            self.out = Path(command[command.index("--output-dir") + 1])

        def communicate(self, timeout):
            self.out.mkdir(parents=True)
            (self.out / "result.json").write_text(json.dumps({"status": "failed", "reason": "RuntimeError: no fresh LowState"}))
            return "", None

    monkeypatch.setenv("OPENAI_API_KEY", "dummy")
    monkeypatch.setattr(p5_server.subprocess, "Popen", Search)
    result = p5_server.run_search("Tìm ghế", adapter_argv="/a", output_root=tmp_path, face_only=True)
    assert result["status"] == "failed" and "trạng thái cơ thể" in result["answer"]


def test_existing_line_and_worker_contracts():
    source = (P4 / "backends.py").read_text(encoding="utf-8")
    assert "result['target_heading_deg']=captured['pose']['body_heading_deg']+self.body_bearing_deg(point,q)" in source
    assert "'range_is_measured':False" in source
    worker_src = (P4 / "perception_worker.py").read_text(encoding="utf-8")
    for word in ("local_bridge", "call_agent", "AgentBackend", "socket", "unitree", "capture_observation", "urlopen", "query_openai"):
        assert word not in worker_src


# ---------------------------------------------------------------- 7. Real YOLO26n ONNX smoke (if env has onnxruntime)
def test_real_yolo26n_positive_negative_and_blur():
    pytest.importorskip("onnxruntime")
    assets = Path.home() / "workspace/hb-assets"
    model = assets / "benchmarks/SENSE002/yolo.onnx"
    bus_img = assets / "benchmarks/SENSE002/bus.jpg"
    flat_img = assets / "benchmarks/FIX/FS4B/regress_p2/world/captures/centre/frame.jpg"
    if not (model.is_file() and bus_img.is_file() and flat_img.is_file()):
        pytest.skip("YOLO26n benchmark assets missing")

    verifier = _RecordingVerifier(
        lambda **kw: {"verdict": "selected", "selected_id": kw["candidates"][0]["candidate_id"],
                      "image_id": kw["image_id"], "turn_id": kw["turn_id"]}
    )
    pipe = fg.FrontGatePipeline({"enabled": True, "yolo_model_path": str(model), "verifier_backend": "none"},
                                verifier=verifier)
    bus = cv2.imread(str(bus_img))
    pos = pipe.evaluate_view(bus, "Tìm xe buýt xanh", image_id="bus1", turn_id="t1")
    assert pos["gate_status"] == "candidates"
    assert pos["decision"] == "selected"
    assert len(verifier.calls) == 1

    neg = pipe.evaluate_view(bus, "Tìm voi", image_id="bus1", turn_id="t2")
    assert neg["gate_status"] == "no_candidate"
    assert neg["verifier_called"] is False
    assert len(verifier.calls) == 1  # skipped!

    flat = cv2.imread(str(flat_img))
    blur = pipe.evaluate_view(flat, "Tìm ghế", image_id="flat1", turn_id="t3")
    assert blur["gate_status"] == "unassessable"
    assert blur["fallback_reason"] == "blurry_image"
    assert len(verifier.calls) == 1


def test_english_target_hint_preserves_raw_query():
    assert fg._english_target_hint("Tìm giường") == "bed"
    assert fg._english_target_hint("Tìm tàu hỏa hồng") == "pink train"
    assert fg._english_target_hint("Tìm xe buýt xanh dương") == "blue bus"
    assert fg._english_target_hint("Tìm bình cứu hỏa") == "Tìm bình cứu hỏa"
    assert fg.parse_query("Tìm tàu hỏa hồng").raw_query == "Tìm tàu hỏa hồng"


def test_local_qwen_backend_bypasses_super_process_view(tmp_path, monkeypatch):
    import backends as bk
    cap_dir = tmp_path / "cap"
    cap_dir.mkdir()
    img = _sharp_image(99)
    cv2.imwrite(str(cap_dir / "frame.jpg"), img)
    import hashlib
    sha = hashlib.sha256((cap_dir / "frame.jpg").read_bytes()).hexdigest()
    (cap_dir / "capture.json").write_text(json.dumps({"image_sha256": sha}))

    det = _StubDetector({sha: [("chair", 0.9, [100, 100, 300, 300])]})
    verifier = _RecordingVerifier(
        lambda **kw: {"verdict": "selected", "selected_id": kw["candidates"][0]["candidate_id"],
                      "image_id": kw["image_id"], "turn_id": kw["turn_id"]}
    )
    pipe = fg.FrontGatePipeline({"enabled": True, "verifier_backend": "qwen"}, detector=det, verifier=verifier)
    backend = bk.FrontGatePipelineBackend(SimpleNamespace(cancelled=lambda: False), tmp_path / "out", pipe)

    super_called = []
    local_called = []
    monkeypatch.setattr(bk.PipelineBackend, "process_view", lambda *a, **kw: super_called.append(True))
    monkeypatch.setattr(backend, "_plan_local_selected", lambda query, captured, directory, out, evaluated: (
        local_called.append(evaluated["bbox_norm_1000"]),
        {"observation_id": "local_1", "image_sha256": sha, "pose": captured["pose"],
         "captured_at_s": captured["captured_at_s"], "target_heading_deg": 0.0, **evaluated},
    )[1])

    out = backend.process_view("Tìm ghế", {"capture_dir": str(cap_dir), "image_sha256": sha,
                                            "pose": {"head_yaw_deg": 0.0, "body_heading_deg": 0.0, "time_s": 0.0},
                                            "captured_at_s": 0.0})
    assert not super_called
    assert len(local_called) == 1
    assert out["observation_id"] == "local_1"
    assert out["decision"] == "selected"


# ---------------------------------------------------------------- things YOLO has no class for
def _grounded_gate(monkeypatch, replies, verdict="YES R1"):
    """replies: what Qwen answers to the translation and to the whole picture; an exception is raised instead."""
    asked = []

    def post(url, body, timeout_s):
        text = body["messages"][0]["content"]
        kind = "name" if isinstance(text, str) else "boxes" if "Locate every" in text[-1]["text"] else "verify"
        asked.append((kind, text if isinstance(text, str) else text[-1]["text"]))
        answer = {"name": "coffee maker", "verify": verdict, **replies}[kind]
        if isinstance(answer, Exception):
            raise answer
        return {"choices": [{"message": {"content": answer}}]}

    monkeypatch.setattr(fg, "_post_json", post)
    gate = fg.FrontGatePipeline({"enabled": True, "verifier_backend": "qwen", "blur_laplacian_min": 0.001},
                                detector=None, grounder=fg.QwenHttpGrounder("http://unused"))
    image = np.random.default_rng(0).integers(0, 255, (720, 1280, 3), np.uint8)
    return gate, image, asked


def test_qwen_looks_for_a_thing_yolo_does_not_know(monkeypatch):
    gate, image, asked = _grounded_gate(monkeypatch, {"boxes": '[{"bbox_2d": [100, 200, 200, 500]}, {"bbox_2d": [101, 200, 200, 500]}]'})
    out = gate.evaluate_view(image, "đi tới máy pha cà phê", image_id="i", turn_id="t")
    assert out["decision"] == "selected" and out["selected_candidate"]["bbox_px"] == [128, 144, 256, 360]
    assert out["bbox"] == [.1, .2, .2, .5] and out["candidate_count"] == 1  # the same box twice is one object
    assert [kind for kind, _ in asked] == ["name", "boxes", "verify"]
    assert "coffee maker" in asked[1][1] and "coffee maker" in asked[2][1]
    gate.evaluate_view(image, "đi tới máy pha cà phê", image_id="i2", turn_id="t")
    assert [kind for kind, _ in asked].count("name") == 1  # translated once per search


def test_the_verifier_and_the_expected_direction_still_decide_about_a_proposal(monkeypatch):
    boxes = {"boxes": '[{"bbox_2d": [100, 200, 200, 500]}, {"bbox_2d": [700, 200, 800, 500]}]'}
    gate, image, _ = _grounded_gate(monkeypatch, boxes, verdict="NO")
    assert gate.evaluate_view(image, "bình cứu hỏa", image_id="i", turn_id="t")["verifier_status"] == "rejected"
    gate, image, _ = _grounded_gate(monkeypatch, boxes, verdict="YES R2")
    out = gate.evaluate_view(image, "bình cứu hỏa", image_id="i", turn_id="t", candidate_filter=lambda found: found[1:])
    assert out["selected_candidate"]["bbox_px"][0] == 896
    gate, image, _ = _grounded_gate(monkeypatch, {"boxes": "[]"})
    assert gate.evaluate_view(image, "bình cứu hỏa", image_id="i", turn_id="t")["gate_status"] == "no_candidate"


def test_a_dead_model_is_not_an_empty_view(monkeypatch):
    for step in ("name", "boxes"):
        for error, status in ((TimeoutError("verifier_timeout"), "timeout"), (ConnectionError("down"), "error")):
            gate, image, _ = _grounded_gate(monkeypatch, {"boxes": "[]", step: error})
            out = gate.evaluate_view(image, "máy pha cà phê", image_id="i", turn_id="t")
            assert (out["decision"], out["verifier_status"]) == ("not_found", status)


@pytest.mark.parametrize("query", ["tủ sách", "máy tính để bàn", "túi rác"])
def test_lookalike_nouns_are_left_to_the_grounder(query):
    assert not fg.parse_query(query).class_supported


def test_known_things_are_named_without_asking_qwen(monkeypatch):
    gate, _, asked = _grounded_gate(monkeypatch, {"boxes": "[]"})
    assert [gate.grounder.english(q, 1) for q in ("Tìm cái đàn ghi ta", "thùng các tông", "cái mũ")] == ["guitar", "cardboard box", "hat"]
    assert asked == []
    gate.grounder.english("thùng các tông màu nâu", 1)  # the colour still has to be translated
    assert "thùng các tông -> cardboard box" in asked[0][1]


# ---------------------------------------------------------------- the open-vocabulary YOLOE model
def _open_model(tmp_path, monkeypatch, names, boxes):
    """A YOLOE export whose session returns boxes: (column, score, box in the 640 px input)."""
    def run(_names, _feed):
        logits = np.full((1, len(boxes), len(names)), -20.0, np.float32)
        out = np.zeros((1, len(boxes), 4), np.float32)
        for i, (column, score, (x0, y0, x1, y1)) in enumerate(boxes):
            logits[0, i, column] = np.log(score / (1 - score))
            out[0, i] = np.array([(x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0]) / 640
        return [logits, out]
    model = tmp_path / "yoloe.onnx"
    model.with_suffix(".classes.json").write_text(json.dumps(names))
    monkeypatch.setitem(fg._SESSION_CACHE, (str(model.resolve()), "gpu"), SimpleNamespace(run=run))
    return str(model)


@pytest.mark.parametrize("query,word", [
    ("Tìm bình cứu hỏa", "fire extinguisher"), ("tìm thùng các tông màu nâu", "cardboard box"),
    ("chỉ vào cái hộp bên trái cái bàn", "box"), ("find the fire extinguisher", "fire extinguisher"),
    ("chân máy", "tripod"), ("đi tới chân máy quay", "tripod"), ("chân máy giặt", None), ("chân máy chiếu", None),
    ("thùng giấy các tông", "cardboard box"), ("hộp giấy carton màu nâu", "cardboard box"), ("thùng bìa cát tông", "cardboard box"),
    ("giá treo quần áo", None), ("máy pha cà phê", None)])
def test_vocabulary_word_only_when_nothing_else_names_the_thing(query, word):
    assert fg.vocabulary_word(query) == word


def test_open_vocabulary_word_goes_to_yolo_and_qwen_only_confirms(tmp_path, monkeypatch):
    names = ["box", "fire extinguisher", "tv", "computer monitor"]
    model = _open_model(tmp_path, monkeypatch, names, [(0, .9, (10, 200, 60, 260)), (1, .06, (200, 200, 240, 320))])
    verifier = _RecordingVerifier(lambda **kw: {"verdict": "selected", "selected_id": kw["candidates"][0]["candidate_id"],
                                                "image_id": kw["image_id"], "turn_id": kw["turn_id"]})
    pipe = fg.FrontGatePipeline({"enabled": True, "yolo_model_path": model, "verifier_backend": "none"}, verifier=verifier,
                                grounder=lambda *a, **kw: pytest.fail("Qwen must not search the whole picture"))
    out = pipe.evaluate_view(_sharp_image(w=640, h=640), "Tìm bình cứu hỏa đỏ", image_id="i", turn_id="t")
    assert (out["decision"], out["target_class"], out["candidate_count"]) == ("selected", "fire extinguisher", 1)
    assert out["selected_candidate"]["bbox_px"] == [200, 200, 240, 320]
    assert verifier.calls[0]["candidates"][0]["name_en"] == "red fire extinguisher"


def test_open_vocabulary_synonyms_are_one_object_and_a_word_has_its_own_threshold(tmp_path, monkeypatch):
    names = ["tv", "computer monitor", "chair"]
    model = _open_model(tmp_path, monkeypatch, names,
                        [(0, .06, (100, 100, 200, 200)), (1, .5, (101, 100, 200, 200)), (2, .9, (400, 100, 500, 200))])
    found = fg.Yolo26Detector(model).detect(_sharp_image(w=640, h=640), "tv", image_id="i", turn_id="t", score_threshold=.05)
    assert [(c["class_name"], c["score"]) for c in found] == [("tv", .5)]
    pipe = fg.FrontGatePipeline({"enabled": True, "yolo_model_path": model, "verifier_backend": "none",
                                 "word_thresholds": {"chair": .95}})
    assert pipe.evaluate_view(_sharp_image(w=640, h=640), "cái ghế", image_id="i", turn_id="t")["gate_status"] == "no_candidate"


def test_a_word_outside_the_model_stays_with_qwen(tmp_path, monkeypatch):
    model = _open_model(tmp_path, monkeypatch, ["tv"], [])
    asked = []
    pipe = fg.FrontGatePipeline({"enabled": True, "yolo_model_path": model, "verifier_backend": "none"},
                                grounder=lambda *a, **kw: asked.append(1) or [])
    pipe.evaluate_view(_sharp_image(), "bình cứu hỏa", image_id="i", turn_id="t")
    assert asked == [1]


def test_vietnamese_cap_camera_may_quay_and_tren_spatial_use_yolo_gate():
    for query, expected in (
        ("cái cặp", "backpack"),
        ("cái cặp màu đen", "backpack"),
        ("cặp đi học", "backpack"),
        ("cái camera", "camera"),
        ("cái camera trên chân máy", "camera"),
        ("máy quay", "camera"),
        ("máy quay phim", "camera"),
    ):
        assert fg.vocabulary_word(query) == expected, query
    assert fg.parse_query("cái camera trên chân máy").needs_context_image is True
    # "cặp" must not hijack compound phrases like "cặp kính" or "cặp loa" into backpack.
    assert fg.vocabulary_word("cặp kính") != "backpack"
    assert fg.vocabulary_word("cặp loa") != "backpack"
