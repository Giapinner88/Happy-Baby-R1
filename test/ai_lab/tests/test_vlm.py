"""Tests for the stdlib-only local VLM scene-description adapter."""
import asyncio
import sys
from pathlib import Path

import pytest

LAB = Path(__file__).resolve().parents[1]
sys.path[:0] = [p for p in (str(LAB / "router"), str(LAB)) if p not in sys.path]
from hybrid import dialogue, vlm  # noqa: E402
from hybrid.evidence import Ledger  # noqa: E402
from test_evidence_dispatch import World  # noqa: E402


def test_build_messages_validates_frame_size_and_mime():
    msgs = vlm.build_messages(b"\xff\xd8\xfffake", "Trên bàn có gì?")
    assert msgs[0]["role"] == "system"
    assert msgs[1]["content"][0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert msgs[1]["content"][1]["text"] == "Trên bàn có gì?"
    with pytest.raises(ValueError, match="empty_frame"):
        vlm.build_messages(b"", "Có gì?")
    with pytest.raises(ValueError, match="frame_too_large"):
        vlm.build_messages(b"x" * (vlm.MAX_IMAGE_BYTES + 1), "Có gì?")
    with pytest.raises(ValueError, match="unsupported_mime"):
        vlm.build_messages(b"abc", "Có gì?", mime="image/gif")


def test_scene_describer_enforces_grant_and_posts_evidence_in_dispatcher():
    async def run():
        w = World()
        w.d.models.pop("cloud", None)
        seen_opts = {}

        async def capture(grant):
            return b"\xff\xd8\xffjpegdata", "image/jpeg", "frame-" + grant

        async def infer(messages, *, max_tokens, image_max_tokens):
            seen_opts.update(max_tokens=max_tokens, image_max_tokens=image_max_tokens)
            return "**Mình thấy** một chiếc ly đỏ trên bàn! 😊"

        w.d.describe = vlm.SceneDescriber(capture, infer)
        reply = await w.d.answer("Trên bàn trước mặt có cái gì vậy?")
        assert reply.why == "describe" and reply.owner == "local"
        assert reply.said == ["Mình thấy một chiếc ly đỏ trên bàn!"]
        assert seen_opts == {"max_tokens": 90, "image_max_tokens": vlm.DEFAULT_IMAGE_MAX_TOKENS}

    asyncio.run(run())


def test_scene_describer_rejects_revoked_grant_and_empty_model_output():
    async def run():
        led = Ledger("vlm-deny")
        led.begin()
        called = []

        async def capture(grant):
            called.append(grant)
            return b"abc", "image/jpeg", "f1"

        async def infer(*_args, **_kwargs):
            return "   "

        desc = vlm.SceneDescriber(capture, infer)
        assert await desc(led, "Có gì?", "missing-grant") == (None, "")
        assert called == []

        led.grant("g1", ("capture", "process"))
        ev, text = await desc(led, "Có gì?", "g1")
        assert ev is None and text == ""

        # Revoke between capture and post: late evidence must be rejected.
        async def infer_late(*_args, **_kwargs):
            led.revoke("g2")
            return "Một cái cốc."

        led.grant("g2", ("capture", "process"))
        desc_late = vlm.SceneDescriber(capture, infer_late)
        ev2, text2 = await desc_late(led, "Có gì?", "g2")
        assert ev2 is None and text2 == ""

    asyncio.run(run())


def test_scene_describer_fallback_when_capture_returns_none():
    async def run():
        w = World()
        w.d.models.pop("cloud", None)

        async def no_frame(_grant):
            return None

        async def infer(*_args, **_kwargs):
            raise AssertionError("infer must not run without a frame")

        w.d.describe = vlm.SceneDescriber(no_frame, infer)
        reply = await w.d.answer("Trên bàn trước mặt có cái gì vậy?")
        assert reply.said[0] in dialogue.NO_SCENE_VISION_SAY

    asyncio.run(run())
