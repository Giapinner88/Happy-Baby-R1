"""Tests for zero-extra-decode corrupt JPEG rejection (Item #6: protecting TargetTracker & obstacle_stop)."""
from __future__ import annotations

import cv2
import numpy as np

from ai_modules.vision.jpeg_inspector import clean_imdecode, is_intact_jpeg_bytes
from sensor.camera_shadow_worker import _intact_jpeg


def _sample_jpeg() -> bytes:
    rng = np.random.default_rng(42)
    img = rng.integers(0, 255, size=(240, 320, 3), dtype=np.uint8)
    ok, enc = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
    assert ok
    return enc.tobytes()


def test_valid_jpeg_passes_framing_and_clean_imdecode():
    raw = _sample_jpeg()
    assert is_intact_jpeg_bytes(raw)
    assert _intact_jpeg(raw)
    decoded = clean_imdecode(raw)
    assert decoded is not None and decoded.shape == (240, 320, 3)
    # Trailing zero padding from V4L2/DDS buffers also passes framing
    assert is_intact_jpeg_bytes(raw + b"\x00\x00")
    assert _intact_jpeg(raw + b"\x00\x00")


def test_spliced_extraneous_bytes_before_eoi_rejected():
    raw = _sample_jpeg()
    # Simulates "Corrupt JPEG data: N extraneous bytes before marker 0xd9" (glued UDP tail after EOI + second EOI)
    spliced = raw + b"\x12\x34\xff\x00\x99\xaa\xff\xd9"
    assert not is_intact_jpeg_bytes(spliced)
    assert not _intact_jpeg(spliced)
    assert clean_imdecode(spliced) is None


def test_truncated_scan_with_eoi_appended_rejected_by_clean_imdecode():
    raw = _sample_jpeg()
    # Cut off the bottom half of the entropy scan and slap EOI (0xffd9) at the end:
    # raw cv2.imdecode normally returns a half-gray image while libjpeg writes "premature end of data segment" to fd 2.
    truncated_with_eoi = raw[: len(raw) // 2] + b"\xff\xd9"
    decoded = clean_imdecode(truncated_with_eoi)
    assert decoded is None
