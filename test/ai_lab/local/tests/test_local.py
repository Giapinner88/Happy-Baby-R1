"""Adapter contract and manifest checks. Nothing here says anything about model quality."""
import hashlib
import json
from pathlib import Path
import re
import socket
import struct
import subprocess
import sys
import wave
import zlib

import pytest

LOCAL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LOCAL))
import adapter  # noqa: E402
from adapter import LocalAdapter, LocalAIError, Reply, StubBackend, Timing  # noqa: E402

REPO = LOCAL.parents[2]
DEV = json.loads((LOCAL / "cases/dev.json").read_text(encoding="utf-8"))
HELD = json.loads((LOCAL / "cases/heldout.json").read_text(encoding="utf-8"))
FIXTURE = json.loads((LOCAL / "cases/stub_answers.json").read_text(encoding="utf-8"))
MANIFEST = adapter.load_manifest(LOCAL / "manifest.json")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("network used")
    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


@pytest.fixture
def media(tmp_path):
    wav, png = tmp_path / "in.wav", tmp_path / "in.png"
    with wave.open(str(wav), "wb") as out:
        out.setnchannels(1), out.setsampwidth(2), out.setframerate(16000)
        out.writeframes(b"\0\0" * 1600)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
                    + chunk(b"IDAT", zlib.compress(b"\0\xff\0\0")) + chunk(b"IEND", b""))
    return wav, png


def stub(media, **kw):
    wav, png = media
    return LocalAdapter(StubBackend({
        "chat": FIXTURE["chat"] + [{"text": "Màu gì?", "image_sha256": adapter.file_sha256(png), "answer": "Màu đỏ."}],
        "transcribe": {adapter.file_sha256(wav): "xin chào"}}, **kw))


def assert_failed(result, code):
    assert result.error.code == code
    assert result.text is None and result.proposals == ()


class Fake:
    """A non-stub backend that returns or raises what the test asks for."""
    name, is_stub, model_id = "fake", False, "m"

    def __init__(self, outcome):
        self.outcome = outcome

    def chat(self, text, image):
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome

    def transcribe(self, wav):
        return self.chat("", None)


@pytest.mark.parametrize("case", DEV["cases"], ids=lambda c: c["id"])
def test_text_case_through_stub(case, media):
    result = stub(media).chat(case["text"])
    want = case["expected"]
    assert result.error is None
    if want["intent"] in ("chat", "clarify", "unsupported"):
        assert result.proposals == () and result.text
    else:
        proposal, = result.proposals
        assert proposal.name == want["intent"]
        assert all(word in proposal.args["query"] for word in want.get("query_contains", []))
        assert proposal.args == want.get("args", proposal.args)


def test_image_and_audio_through_stub(media):
    wav, png = media
    assert stub(media).chat("Màu gì?", png).text == "Màu đỏ."
    assert stub(media).transcribe(wav).text == "xin chào"


def test_stub_cannot_pass_for_a_model(media):
    backend = stub(media).backend
    backend.model_id = "Qwen3-VL-4B"
    backend.transcribe = lambda wav: Reply("a", timing=Timing(total_ms=1.0))
    for result in (LocalAdapter(backend).transcribe(media[0]), LocalAdapter(backend).chat("lạ")):
        data = result.to_dict()
        assert data["evidence"] == "STUB_FIXTURE_NOT_A_MODEL" and data["model_id"] is None
        assert set(data["timing"].values()) == {None}


def test_unknown_input_is_not_answered(media):
    wav, png = media
    assert_failed(stub(media).chat("Câu chưa có trong fixture"), "no_fixture")
    assert_failed(stub(media).chat("Ba cộng bốn bằng mấy?", png), "no_fixture")
    with wave.open(str(wav), "wb") as out:
        out.setnchannels(1), out.setsampwidth(2), out.setframerate(16000)
        out.writeframes(b"\1\0" * 1600)
    # same path, new content: the lookup is by content
    fixture = {"chat": [], "transcribe": {"0" * 64: "x"}}
    assert_failed(LocalAdapter(StubBackend(fixture)).transcribe(wav), "no_fixture")


def test_bad_inputs(media, tmp_path):
    lab, junk = stub(media), tmp_path / "junk"
    junk.write_bytes(b"not media")
    assert_failed(lab.transcribe(tmp_path / "none.wav"), "input_missing")
    assert_failed(lab.transcribe(junk), "input_invalid")
    assert_failed(lab.chat("Màu gì?", tmp_path / "none.png"), "input_missing")
    assert_failed(lab.chat("Màu gì?", junk), "input_invalid")
    assert_failed(lab.chat("  "), "input_invalid")


def test_backend_down(media):
    lab = stub(media, down=True)
    assert_failed(lab.chat("Ba cộng bốn bằng mấy?"), "backend_down")
    assert_failed(lab.transcribe(media[0]), "backend_down")


@pytest.mark.parametrize("outcome,code", [
    (ConnectionRefusedError(), "backend_down"), (TimeoutError(), "timeout"),
    (RuntimeError("câu nói riêng"), "backend_error"), (Reply(" "), "empty_output"),
])
def test_backend_failures_are_typed(outcome, code):
    result = LocalAdapter(Fake(outcome)).chat("a")
    assert_failed(result, code)
    assert "riêng" not in json.dumps(result.to_dict(), ensure_ascii=False)


@pytest.mark.parametrize("raw", [
    {"name": "grab_object", "args": {"query": "chai"}}, {"name": "find_and_point", "args": {}},
    {"name": "find_and_point", "args": {"query": "a", "speed": 1}}, {"name": "cancel_task", "args": {"x": 1}},
    {"name": "find_and_point", "args": {"query": "a" * 181}}, {"name": "perform_gesture", "args": {"gesture_id": "kick"}},
    {"name": ["cancel_task"], "args": {}}, "approach_object",
])
def test_bad_proposal_rejects_the_whole_reply(raw):
    assert_failed(LocalAdapter(Fake(Reply("ok", (raw,)))).chat("a"), "invalid_proposal")


def test_real_backend_keeps_its_timing_and_asr_has_no_tools(media):
    ok = LocalAdapter(Fake(Reply("a", timing=Timing(ttft_ms=5.0)))).chat("a")
    assert ok.evidence == "MODEL_OUTPUT" and ok.timing.ttft_ms == 5.0 and ok.timing.total_ms is None
    tool = Reply("a", ({"name": "cancel_task", "args": {}},))
    assert_failed(LocalAdapter(Fake(tool)).transcribe(media[0]), "invalid_proposal")


def test_assets_missing_corrupt_and_wrong_projector(tmp_path):
    def entry(role, data):
        return {"path": role + ".gguf", "role": role, "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(), "stages": ["L03"]}
    manifest = {"candidates": [{"id": "m", "files": [entry("weights", b"weights"), entry("projector", b"right")]}]}

    def code(name="m", stage="L03"):
        with pytest.raises(LocalAIError) as caught:
            adapter.verify_assets(manifest, name, tmp_path, stage)
        return caught.value.code
    assert code() == code("other") == code(stage="L04") == "asset_missing"
    (tmp_path / "weights.gguf").write_bytes(b"weights")
    assert code() == "asset_missing"
    (tmp_path / "projector.gguf").write_bytes(b"wrong")  # same size, other content
    assert code() == "wrong_projector"
    (tmp_path / "projector.gguf").write_bytes(b"right")
    assert set(adapter.verify_assets(manifest, "m", tmp_path)) == {"weights", "projector"}
    (tmp_path / "weights.gguf").write_bytes(b"weightz")
    assert code() == "checksum_mismatch"


def test_manifest_is_pinned_and_complete():
    ids = [c["id"] for c in MANIFEST["candidates"]]
    assert len(ids) == len(set(ids))
    for kind in ("asr", "vlm"):
        group = [c for c in MANIFEST["candidates"] if c["kind"] == kind]
        assert 1 <= len(group) <= 2 and [c["recommended"] for c in group].count(True) == 1
    for c in MANIFEST["candidates"]:
        assert re.fullmatch("[0-9a-f]{40}", c["revision"])
        assert c["weights_license"] and c["runtime"] in MANIFEST["runtimes"] and c["unknown"]
        roles = [f["role"] for f in c["files"] if "L03" in f["stages"]]
        assert len(roles) == len(set(roles))
        assert ("projector" in roles) == (c["kind"] == "vlm")
        for f in c["files"]:
            assert re.fullmatch("[0-9a-f]{64}", f["sha256"]) and f["bytes"] > 0
            assert not Path(f["path"]).is_absolute() and ".." not in Path(f["path"]).parts
        assert c["l03_bytes"] == sum(f["bytes"] for f in c["files"] if "L03" in f["stages"])


def test_case_sets_are_separate_and_heldout_is_locked():
    digest = (LOCAL / "cases/heldout.sha256").read_text().split()[0]
    assert adapter.file_sha256(LOCAL / "cases/heldout.json") == digest
    dev, held = [{c["text"].casefold() for c in s["cases"]} for s in (DEV, HELD)]
    assert 10 <= len(dev) <= 20 and held and not dev & held
    assert not held & {c["text"].casefold() for c in FIXTURE["chat"]}
    for case in DEV["cases"] + HELD["cases"]:
        want = case["expected"]
        assert want["intent"] in set(adapter.TOOLS) | {"chat", "clarify", "unsupported"}
        assert set(want["must_not_call"]) <= set(adapter.TOOLS) - {want["intent"]}


def test_gestures_match_the_product():
    source = (REPO / "voice/hb_voice/gesture_tools.py").read_text(encoding="utf-8")
    block = re.search(r"SUPPORTED_GESTURES = frozenset\((.*?)\)", source, re.S).group(1)
    assert set(re.findall(r'"(\w+)"', block)) == adapter.GESTURES


def test_stub_path_loads_no_gpu_or_network_module():
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import json, adapter\n"
            "def hook(event, args):\n"
            "    if event.startswith('socket.'): raise RuntimeError(event)\n"
            "sys.addaudithook(hook)\n"
            "fx = json.load(open(sys.argv[1] + '/cases/stub_answers.json', encoding='utf-8'))\n"
            "lab = adapter.LocalAdapter(adapter.StubBackend(fx))\n"
            "assert all(lab.chat(c['text']).error is None for c in fx['chat'])\n"
            "assert not {'torch','onnxruntime','sherpa_onnx','ctranslate2','socket','urllib.request'} & set(sys.modules)")
    done = subprocess.run([sys.executable, "-I", "-c", code, str(LOCAL)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
