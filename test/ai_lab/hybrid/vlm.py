"""Local scene-description adapter for a vision-language model (stdlib only, no network or disk I/O).

Counting people and fingers stays in perception.py (two-witness detectors). This module only describes open scene questions
(objects, colors, poses) through a caller-supplied async `infer` function and a turn-scoped `Ledger` grant.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass

from .evidence import Evidence, Rejected, Value

MAX_IMAGE_BYTES = 4 * 1024 * 1024
ALLOWED_MIMES = frozenset(("image/jpeg", "image/png", "image/webp"))
DEFAULT_IMAGE_MAX_TOKENS = 512  # Chosen on kb002-vision/dev: TTFT P50 ~72 ms, total P50 ~506 ms, 5979 MiB VRAM
SYSTEM_PROMPT = (
    "Bạn là Robot Hạnh Phúc R1, nói tiếng Việt tự nhiên, ấm áp như bạn thân, xưng mình gọi bạn. "
    "Không nhận người trong ảnh là chính mình. Chỉ mô tả ngắn gọn một hai câu đúng điều thấy trong ảnh, "
    "chỗ nào mờ hay bị che thì nói thẳng là chưa rõ, không dùng markdown hay biểu tượng."
)


def build_messages(image_bytes: bytes, question: str, *, mime: str = "image/jpeg", system: str = SYSTEM_PROMPT) -> list[dict]:
    """Validate an in-memory image frame and build chat-completion multimodal messages without touching disk."""
    if not isinstance(image_bytes, (bytes, bytearray)) or not image_bytes:
        raise ValueError("empty_frame")
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise ValueError("frame_too_large")
    if mime not in ALLOWED_MIMES:
        raise ValueError("unsupported_mime")
    encoded = base64.b64encode(bytes(image_bytes)).decode("ascii")
    return [
        {"role": "system", "content": system},
        {
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}},
                {"type": "text", "text": (question or "").strip()},
            ],
        },
    ]


@dataclass
class SceneDescriber:
    """Turn-gated wrapper matching Dispatcher.describe(ledger, question, grant).

    `capture(grant)` returns `(image_bytes, mime, frame_id)` or None.
    `infer(messages, *, max_tokens, image_max_tokens)` is an async callable returning raw model text.
    """

    capture: object
    infer: object
    max_tokens: int = 90
    image_max_tokens: int = DEFAULT_IMAGE_MAX_TOKENS
    lifetime_s: float = 5.0
    budget_s: float = 5.0
    source: str = "qwen3_vl"

    async def __call__(self, ledger, question: str, grant: str) -> tuple[Evidence | None, str]:
        if not ledger.allows(grant, "capture") or not ledger.allows(grant, "process"):
            return None, ""
        captured = await self.capture(grant)
        if not captured:
            return None, ""
        image_bytes, mime, frame_id = captured
        try:
            messages = build_messages(image_bytes, question, mime=mime)
            link = ledger.ask("scene", "observation", budget_s=self.budget_s, grant=grant, frame=frame_id)
        except (ValueError, Rejected):
            return None, ""
        if not ledger.allows(grant, "process"):
            return None, ""
        raw_text = await self.infer(messages, max_tokens=self.max_tokens, image_max_tokens=self.image_max_tokens)
        text = (raw_text or "").strip()
        if not text:
            return None, ""
        now = ledger.clock()
        evidence = Evidence(link, "observation", "ready", self.source, Value(1, "ảnh", frame_id), now, now + self.lifetime_s)
        if not ledger.post(evidence):
            return None, ""
        return evidence, text
