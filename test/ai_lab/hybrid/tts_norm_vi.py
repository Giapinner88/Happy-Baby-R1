"""Pure-stdlib Vietnamese TTS text normalizer.

Converts written KB/assistant strings into natural speakable Vietnamese before sending
to offline (Piper/espeak-ng) or cloud (ElevenLabs/neural) TTS engines:
- Times: "15h00" / "15:00" -> "15 giờ"; "15h30" / "15:30" -> "15 giờ 30 phút".
- Dates: "01/05/2030" -> "1 tháng 5 năm 2030"; "14/6" -> "14 tháng 6".
- Prices: "35.000 đồng" / "35000 đồng" / "35k" -> "35 nghìn đồng".
- Technical/timezone tags: "(UTC+07:00)" removed; "UTC+07:00" -> "giờ Việt Nam".
- Common abbreviations: HTX, CLB, UBND, CCCD, SĐT, QR, VND, R1.
- Trailing punctuation / spacing cleanup for smooth prosody.
"""
from __future__ import annotations

import re
import unicodedata

_ABBREV = (
    (re.compile(r"\bHTX\b"), "Hợp tác xã"),
    (re.compile(r"\bCLB\b"), "Câu lạc bộ"),
    (re.compile(r"\bUBND\b"), "Ủy ban nhân dân"),
    (re.compile(r"\bCCCD\b"), "căn cước công dân"),
    (re.compile(r"\bSĐT\b"), "số điện thoại"),
    (re.compile(r"\bVND\b|\bVNĐ\b", re.I), "đồng"),
    (re.compile(r"\bQR\b"), "quy rờ"),
    (re.compile(r"\bR1\b"), "Rờ một"),
)


def _fmt_time(h_s: str, m_s: str | None) -> str:
    h = int(h_s)
    m = int(m_s) if m_s else 0
    if m == 0:
        return f"{h} giờ"
    return f"{h} giờ {m} phút"


def _fmt_vnd(amount: int) -> str:
    if amount <= 0:
        return "0 đồng"
    if amount % 1_000_000 == 0:
        return f"{amount // 1_000_000} triệu đồng"
    if amount % 1_000 == 0:
        return f"{amount // 1_000} nghìn đồng"
    return f"{amount} đồng"


def normalize_vi_for_tts(text: str) -> str:
    """Normalize written Vietnamese text into natural spoken form for TTS."""
    s = unicodedata.normalize("NFC", text or "").strip()
    if not s:
        return ""

    # 1. Remove parenthetical timezone codes like "(UTC+07:00)", replace bare tag with "giờ Việt Nam"
    s = re.sub(r"\s*\(\s*UTC[+-]\d{1,2}(?::\d{2})?\s*\)", "", s, flags=re.I)
    s = re.sub(r"\bUTC[+-]\d{1,2}(?::\d{2})?\b", "giờ Việt Nam", s, flags=re.I)
    s = re.sub(r",?\s*giờ địa phương\s*(?=[.,;!?]|$)", "", s, flags=re.I)

    # 2. Times: "15h00", "15h30", "15:00", "15:30" (avoid matching ratios or dates)
    s = re.sub(r"\b(\d{1,2})[hH](\d{2})\b", lambda m: _fmt_time(m.group(1), m.group(2)), s)
    s = re.sub(r"\b(\d{1,2})[hH]\b(?!\w)", lambda m: _fmt_time(m.group(1), None), s)
    s = re.sub(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", lambda m: _fmt_time(m.group(1), m.group(2)), s)

    # 3. Dates: "01/05/2030" -> "1 tháng 5 năm 2030", "14/6" -> "14 tháng 6"
    s = re.sub(
        r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b",
        lambda m: f"{int(m.group(1))} tháng {int(m.group(2))} năm {m.group(3)}",
        s,
    )
    s = re.sub(
        r"\b(\d{1,2})/(\d{1,2})\b",
        lambda m: f"{int(m.group(1))} tháng {int(m.group(2))}",
        s,
    )

    # 4. Prices: "35.000 đồng", "35000 đồng", "35.000đ", "35k"
    s = re.sub(
        r"\b(\d{1,3}(?:[.,]\d{3})+|\d{4,})\s*(?:đồng|đ|vnd|vnđ)\b",
        lambda m: _fmt_vnd(int(re.sub(r"[.,]", "", m.group(1)))),
        s,
        flags=re.I,
    )
    s = re.sub(
        r"\b(\d+)\s*k\b",
        lambda m: f"{int(m.group(1))} nghìn đồng",
        s,
        flags=re.I,
    )
    s = re.sub(r"/người\b", " một người", s, flags=re.I)

    # 5. Abbreviations
    for pat, repl in _ABBREV:
        s = pat.sub(repl, s)

    # 6. Punctuation / whitespace cleanup for smooth TTS pauses
    s = re.sub(r"\s+([,.;!?])", r"\1", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    return s
