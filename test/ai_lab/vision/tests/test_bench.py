"""The measuring rig itself: real product capture path, stub probe, fake camera."""
from pathlib import Path
import subprocess
import sys
import tempfile

VISION = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(VISION))
import bench  # noqa: E402


def test_stub_probe_writes_exactly_one_jpeg_through_the_product_path(tmp_path, monkeypatch):
    jpeg = tmp_path / "in.jpg"
    jpeg.write_bytes(b"\xff\xd8stub\xff\xd9")
    monkeypatch.setenv("HB_STUB_JPEG", str(jpeg))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    from hb_voice.vision_tools import VisionToolController

    vision = VisionToolController(network_interface="offline", camera_probe=bench.STUB, python_executable=bench.SYSTEM_PYTHON)
    capture = vision._capture_frame()
    assert capture.jpeg == jpeg.read_bytes()
    assert not [p for p in tmp_path.iterdir() if p.name.startswith("hb-voice-camera-")]  # temp dir cleaned


def test_probe_contract_is_file_based_so_in_memory_handoff_needs_a_probe_change(tmp_path, monkeypatch):
    seen = {}
    from hb_voice import vision_tools

    real = subprocess.Popen

    def spy(command, **kwargs):
        seen["command"] = command
        return real(command, **kwargs)

    jpeg = tmp_path / "in.jpg"
    jpeg.write_bytes(b"\xff\xd8x\xff\xd9")
    monkeypatch.setenv("HB_STUB_JPEG", str(jpeg))
    monkeypatch.setattr(vision_tools.subprocess, "Popen", spy)
    vision_tools.VisionToolController(network_interface="offline", camera_probe=bench.STUB, python_executable=bench.SYSTEM_PYTHON)._capture_frame()
    assert "--save-dir" in seen["command"] and not any(a in seen["command"] for a in ("--stdout", "-", "--memory"))


def test_capture_section_reports_every_stage_for_disk_and_tmpfs():
    result = bench.section_capture(3)
    for variant in ("colour_cards/disk", "colour_cards/tmpfs", "payload_texture/disk", "payload_texture/tmpfs"):
        assert set(result[variant]) == {"subprocess_ms", "capture_other_ms", "thread_hop_ms", "build_event_ms", "total_ms"}
        assert result[variant]["total_ms"]["n"] == 3 and result[variant]["total_ms"]["p50"] > 0


def test_prefetch_hides_up_to_the_model_think_time_and_costs_one_capture():
    result = bench.section_prefetch(2, delay_ms=100, model_ms=(0, 150))
    none, pre = result["none/model_150ms"], result["prefetch/model_150ms"]
    assert none["tool_to_image_ms"]["p50"] > 90 and pre["tool_to_image_ms"]["p50"] < 30
    assert none["captures"] == pre["captures"] == {"min": 1, "max": 1}
    assert result["prefetch/model_0ms"]["tool_to_image_ms"]["p50"] > 90      # nothing to hide when the tool is immediate
    assert result["prefetch_without_tool_call"] == {"captures": 1, "uploads": 0}
