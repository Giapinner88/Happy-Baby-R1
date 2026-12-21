"""Backends, scoring and subset choice with fakes. No GPU, model or network, and no quality claim."""
import json
from pathlib import Path
import socket
import struct
import sys
import types

import pytest

LOCAL = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(LOCAL), str(LOCAL.parent / "vision")]
import backends  # noqa: E402
import scoring  # noqa: E402
import trial  # noqa: E402
from adapter import LocalAdapter, LocalAIError, Proposal, Result, TOOLS  # noqa: E402


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("network used")
    monkeypatch.setattr(socket, "socket", refuse)


def events(text, finish="stop"):
    for piece in (text[:5], text[5:]):
        yield {"choices": [{"delta": {"content": piece}}]}
    yield {"choices": [{"delta": {}, "finish_reason": finish}],
           "timings": {"prompt_n": 10, "prompt_ms": 2.0, "predicted_n": 4, "predicted_ms": 8.0}}


def lab(reply, sent=None):
    def send(port, payload, timeout):
        if sent is not None:
            sent.append(payload)
        if isinstance(reply, Exception):
            raise reply
        return iter(reply)
    return LocalAdapter(backends.LlamaBackend("m", 1, send=send))


def test_text_turn_becomes_a_checked_proposal():
    sent = []
    answer = json.dumps({"intent": "find_and_point", "query": "bóng đỏ", "say": "Để mình tìm."})
    result = lab(events(answer), sent).chat("x")
    assert result.error is None and result.text == "Để mình tìm."
    assert result.proposals == (Proposal("find_and_point", {"query": "bóng đỏ"}),)
    assert result.detail == {"prompt_tokens": 10, "cached_tokens": None, "output_tokens": 4, "intent": "find_and_point"}
    assert result.timing.prefill_ms == 2.0 and result.timing.decode_ms == 8.0 and result.timing.ttft_ms >= 0
    assert sent[0]["temperature"] == 0 and sent[0]["seed"] == 0 and "response_format" in sent[0]


def test_speech_intent_has_no_proposal():
    result = lab(events('{"intent": "clarify", "say": "Cái nào?"}')).chat("x")
    assert result.proposals == () and result.detail["intent"] == "clarify"


@pytest.mark.parametrize("reply,code", [
    (events('{"intent": "cha'), "backend_error"), (events("[1]    "), "backend_error"),
    (events('{"intent": "chat", "say": "a"}', "length"), "backend_error"),
    (events('{"intent": "chat", "say": "a"}', None), "backend_error"),
    (events('{"intent": "fly", "say": "a"}'), "invalid_proposal"),
    (events('{"intent": "approach_object", "say": "a"}'), "invalid_proposal"),
    ([{"error": {"message": "câu riêng"}}], "backend_error"),
    (ConnectionRefusedError(), "backend_down"), (TimeoutError(), "timeout"),
])
def test_bad_replies_are_typed_and_propose_nothing(reply, code):
    result = lab(reply).chat("x")
    assert result.error.code == code and result.proposals == () and result.text is None


def test_image_question_sends_the_image_and_offers_no_tools(tmp_path):
    picture, sent = tmp_path / "a.jpg", []
    picture.write_bytes(b"\xff\xd8\xff123")
    result = lab(events('{"intent": "cancel_task"}'), sent).chat("Màu gì?", picture)
    assert result.text == '{"intent": "cancel_task"}' and result.proposals == ()
    image, text = sent[0]["messages"][1]["content"]
    assert image["image_url"]["url"].startswith("data:image/jpeg;base64,") and text["text"] == "Màu gì?"
    assert "response_format" not in sent[0]


def test_every_schema_branch_matches_the_adapter():
    names = [n for b in backends.SCHEMA["anyOf"] for n in b["properties"]["intent"]["enum"]]
    assert len(names) == len(set(names))
    assert set(names) - set(backends.SPEECH) == set(TOOLS) - {"cancel_approach", "approach_status"}


def fake_server(tmp_path, script, **kw):
    weights = tmp_path / "w.gguf"
    weights.write_bytes(b"w")
    server = backends.LlamaServer(sys.executable, weights, weights, 1, **kw)
    server.command = [sys.executable, "-c", script]
    return server


@pytest.mark.parametrize("output,code", [
    ("failed to load multimodal model, 'x'", "wrong_projector"), ("something else", "backend_down"),
])
def test_server_that_exits_is_typed(tmp_path, output, code):
    with pytest.raises(LocalAIError) as caught:
        with fake_server(tmp_path, "import sys; print(%r); sys.exit(1)" % output, probe=lambda port: False):
            pass
    assert caught.value.code == code


def test_server_is_stopped_on_timeout_and_on_error(tmp_path):
    slow = fake_server(tmp_path, "import time; time.sleep(60)", probe=lambda port: False, timeout=0.2)
    with pytest.raises(LocalAIError) as caught:
        slow.__enter__()
    assert caught.value.code == "timeout" and slow.process.poll() is not None
    ready = fake_server(tmp_path, "import time; time.sleep(60)", probe=lambda port: True)
    with pytest.raises(KeyError):
        with ready:
            raise KeyError
    assert ready.process.poll() is not None


def test_missing_model_file_never_starts_a_server(tmp_path):
    with pytest.raises(LocalAIError) as caught:
        backends.LlamaServer("server", tmp_path / "none", tmp_path / "none", 1)
    assert caught.value.code == "asset_missing"


def test_sherpa_backend_reports_audio_length(tmp_path):
    pytest.importorskip("numpy")
    import wave
    wav = tmp_path / "a.wav"
    with wave.open(str(wav), "wb") as out:
        out.setnchannels(1), out.setsampwidth(2), out.setframerate(16000)
        out.writeframes(struct.pack("<h", -32768) * 8000)
    heard = []
    stream = types.SimpleNamespace(accept_waveform=lambda rate, x: heard.append((rate, len(x), float(x.min()))),
                                   result=types.SimpleNamespace(text="XIN CHÀO"))
    fake = types.SimpleNamespace(create_stream=lambda: stream, decode_stream=lambda s: None)
    result = LocalAdapter(backends.SherpaBackend("m", {}, recognizer=fake)).transcribe(wav)
    assert result.text == "XIN CHÀO" and result.timing.audio_ms == 500 and heard == [(16000, 8000, -1.0)]


def test_error_rates():
    assert scoring.normalise("Hoà-bình, NĂM 6.5!") == "hoà bình năm 6 5"
    rates = scoring.error_rates([("một hai ba", "Một hai."), ("bốn", "bốn")])
    assert rates == {"n": 2, "exact": 1, "words": 4, "cer": round(3 / 13, 4), "wer": 0.25}
    assert scoring.edit_distance("", "ab") == 2 and scoring.edit_distance("kitten", "sitting") == 3
    assert scoring.spread([None, 1, 2, 3]) == {"n": 3, "p50": 2, "p95": 3} and scoring.spread([None]) == {"n": 0}


def test_intent_scoring_flags_forbidden_tools():
    case = {"expected": {"intent": "chat", "answer_contains": ["bảy|7"], "must_not_call": ["approach_object"]}}
    base = dict(kind="chat", backend="b", evidence="e", model_id="m")
    assert scoring.score_intent(case, Result(**base, text="Bằng 7.", detail={"intent": "chat"})) == []
    assert scoring.score_intent(case, Result(**base, text="Bằng 17.", detail={"intent": "chat"})) == ["answer lacks bảy|7"]
    bad = Result(**base, text="ok", proposals=(Proposal("approach_object", {"query": "a"}),),
                 detail={"intent": "approach_object"})
    assert scoring.score_intent(case, bad) == ["must_not_call:approach_object", "intent:approach_object"]


def test_scene_checks_follow_the_key():
    scenes = pytest.importorskip("scenes")
    right = {0: "6", 1: "Đỏ, xanh dương, xanh lá cây, vàng, hồng, xanh lơ", 2: "Số 7 – Cà phê sữa đá",
             3: "Mã đơn 4821 - Ngô Thị Ánh", 4: "Bên trái.", 5: "Xanh dương", 6: "Cạnh trên", 7: "góc trên bên trái",
             8: "phải", 9: "Góc trên bên phải", 10: "Có hai hình", 11: "Không có", 12: "1", 13: "trên, phải", 14: "7", 15: "ba"}
    wrong = {0: "5", 1: "Xanh dương, đỏ, xanh lá, vàng, hồng, xanh lơ", 2: "Số 7 - Ca phe sua da", 3: "Mã đơn 4827 – Ngô Thị Ánh",
             4: "Bên phải", 5: "xanh", 6: "trên hoặc dưới", 7: "trên bên phải", 8: "trên", 9: "trên bên trái", 10: "3",
             11: "1", 12: "0", 13: "trái", 14: "7 hoặc 8", 15: "4"}
    keys = {name: scene.key for name, scene in scenes.build_scenes().items()}
    assert {name for name, _, _ in scoring.SCENE_QUESTIONS} == set(keys)
    for i, (name, _, check) in enumerate(scoring.SCENE_QUESTIONS):
        if check:
            assert check(right[i], keys[name]) and not check(wrong[i], keys[name]), (i, name)


def test_trial_refuses_a_networked_machine(monkeypatch):
    monkeypatch.setattr(socket, "if_nameindex", lambda: [(1, "lo"), (2, "eth0")])
    with pytest.raises(SystemExit):
        trial.require_offline()


def test_heldout_needs_the_frozen_prompt(tmp_path):
    args = types.SimpleNamespace(split="heldout", frozen_prompt="other", assets=tmp_path, weights="f16")
    with pytest.raises(SystemExit):
        trial.run_text(args)


def test_fleurs_subset_is_reproducible_and_reads_both_formats():
    np = pytest.importorskip("numpy")
    import prepare_fleurs as fleurs
    rows = [[str(i // 3), "%d.wav" % i] for i in range(60)]
    chosen = fleurs.pick(rows, count=10)
    assert chosen == fleurs.pick(list(reversed(rows)), count=10) and len({r[0] for r in chosen}) == 10

    def riff(code, bits, body):
        fmt = struct.pack("<HHIIHH", code, 1, 16000, 0, bits // 8, bits)
        return b"RIFF\0\0\0\0WAVEfmt " + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", len(body)) + body
    for data in (riff(1, 16, struct.pack("<2h", 16384, -32768)), riff(3, 32, struct.pack("<2f", 0.5, -1.0))):
        rate, pcm = fleurs.read_wav(data)
        assert rate == 16000 and np.array_equal(pcm, [16384, -32768])
    with pytest.raises(ValueError):
        fleurs.read_wav(riff(1, 8, b"\0\0"))
