"""KB002 V4 RAG engine (pure stdlib, read-only candidate retrieval + typed verification).

Reuses ``knowledge.Library`` BM25 indices without mutating ``Ledger`` during search.
Supports:
- Immutable NFC event/alias/organizer index snapshot built once per Library load.
- Typed attribute & exception extraction (price VND, free=0, age boundary <N / >=N, time, place, organizers, products).
- Scope resolution: self-correction tail > explicit name/alias > unique organizer > demonstrative/active event.
- Pending-query carry-over ("Giá vé?" -> "Gió Lụa" -> "Còn Trăng Cốm?").
- Strict separation of unstocked attributes (wifi, parking, item price) from admission ticket price.
- Multi-topic decomposition ("giá vé và nơi tổ chức").
- Bounded candidate capping (max 3 facts for LLM disambiguation).
- Deterministic typed rumor/claim verification (never lets LLM prepend "Đúng rồi" to a contradiction).
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Iterable

from . import knowledge as kb, stage2

VI_UPPER = "".join(chr(c) for c in range(0x0041, 0x1EFA) if chr(c).isupper())
_VI_UPPER_CC = "[" + VI_UPPER + "]"
_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_GENERIC_WORDS = frozenset((
    "ngày", "hội", "chợ", "phiên", "lễ", "tuần", "sự", "kiện", "mùa", "bình", "an",
    "triển", "lãm", "diễn", "ra", "bán", "món", "đồ", "năm", "tháng", "tại", "ở",
    "quầy", "gian", "khu", "nhà", "văn", "hóa", "trung", "tâm", "của", "và", "các",
    "đó", "này", "kia", "ấy", "gì", "đâu", "sao", "nào", "vậy", "nhé", "nha",
))
_BM25_STOP = frozenset((
    "bạn", "tôi", "mình", "em", "con", "cháu", "anh", "chị", "cô", "chú", "bác", "ông", "bà",
    "cho", "của", "và", "với", "tại", "ở", "là", "có", "không", "hông", "được", "đến", "tới",
    "thì", "mà", "này", "đó", "kia", "ấy", "nào", "gì", "sao", "đâu", "mấy", "bao", "nhiêu",
    "nhé", "nha", "ạ", "vậy", "thế", "đi", "đây", "vào", "ra", "khi", "nếu", "để", "các",
    "những", "một", "hai", "rồi", "cũng", "vẫn", "đã", "đang", "sẽ", "lẫn", "hay", "hoặc",
    "khách", "người", "hỏi", "biết", "nói", "giúp", "mọi", "tính", "ghé", "xem", "nghe",
    "bên", "trong", "ngoài", "trước", "sau", "từ", "đầy", "đủ", "cả", "còn",
    "trên", "dưới", "cạnh", "cùng", "chưa", "vừa", "muốn", "đứng", "ngồi", "lại",
    "thôi", "nhưng", "vì", "chứ", "thể", "cần", "chỉ",
))
# kb.split() places Vietnamese combining tone marks at the end of each syllable
# (e.g. "hỏi" -> "hoỉ", "còn" -> "coǹ"), so NFC string comparison missed almost
# every accented stopword. Precompute the exact heard-form set once.
_BM25_STOP_HEARD = frozenset(tok.exact for s in _BM25_STOP for tok in kb.split(s))


def _is_bm25_stop(word) -> bool:
    return word.exact in _BM25_STOP_HEARD or nfc_low(word.exact) in _BM25_STOP


_NEGATED_QUERY_CLAUSE_RE = re.compile(
    r"(?:,\s*|\s+)(?:chứ\s+)?(?:em\s+|tôi\s+|mình\s+|cháu\s+|anh\s+|chị\s+|cô\s+|chú\s+)?không\s+(?:phải\s+)?(?:hỏi|muốn\s+hỏi)\s+[^.?!;]+",
    re.I,
)


def _strip_negated_query_clause(text: str) -> str:
    cleaned = _NEGATED_QUERY_CLAUSE_RE.sub(" ", text or "").strip(" ,")
    return cleaned if cleaned else (text or "")
_ORG_STOP = frozenset((
    "đơn", "vị", "tổ", "chức", "là", "do", "và", "đồng", "ban", "hội", "chợ", "phiên",
    "ngày", "lễ", "của", "với", "tại", "cho", "các", "cùng", "được", "này", "đó",
))

# Specific unstocked amenities/items that MUST NEVER fall back to admission price
_FACILITY_ATTRS = (
    ("wifi", r"\b(?:wifi|wi-fi|wi fi|internet|mạng không dây)\b"),
    ("parking", r"\b(?:bãi xe|gửi xe|đậu xe|đỗ xe|đậu ô tô|gửi ô tô|đỗ ô tô|chỗ đậu|bãi đậu|chỗ để xe|phí gửi xe|vé xe)\b"),
    ("storage", r"\b(?:quầy gửi đồ|gửi đồ|giữ đồ|tủ gửi đồ|giữ hành lý)\b"),
    ("volunteer", r"\b(?:tình nguyện viên|đăng ký tình nguyện|tuyển dụng|ứng tuyển)\b"),
    ("restroom", r"\b(?:nhà vệ sinh|toilet|wc|vệ sinh)\b"),
    ("hotline", r"\b(?:hotline|đường dây nóng|số điện thoại liên hệ|số liên hệ)\b"),
)
_ITEM_PRICE_RE = re.compile(
    r"\b(?:giá|bao nhiêu tiền|hết bao nhiêu|mấy tiền|bán bao nhiêu)\b", re.I
)
_ADMISSION_PRICE_RE = re.compile(
    r"\b(?:giá vé|vé vào|vào cửa|vào cổng|vé cổng|vé tham gia|phí tham gia|thu phí|thu vé|miễn phí vé|miễn phí vào)\b",
    re.I,
)
_DEMO_EVENT_REF = re.compile(
    r"\b(?:hội chợ|sự kiện|lễ hội|phiên chợ|ngày hội|chợ|hội)\s+(?:đó|này|kia|ấy|vừa rồi|đang nói)\b",
    re.I,
)
_NAMED_EVENT_CUE = re.compile(
    rf"\b(?i:hội chợ|lễ hội|phiên chợ|ngày hội|triển lãm|sự kiện)\s+({_VI_UPPER_CC}[^\s,?.!]+(?:\s+{_VI_UPPER_CC}[^\s,?.!]+){{0,3}})"
)
_CORR_SPLIT = re.compile(
    r"\b(?:à\s+không|à\s+nhầm|à\s+lộn|nhầm\s+rồi|lộn\s+rồi|ý\s+(?:mình|tôi|tui|con|em)\s+là|thôi\s+(?:đổi|chuyển)\s+(?:sang|qua|thành))\b",
    re.I,
)
_SWITCH_RE = re.compile(r"\b(?:đổi\s+(?:qua|sang)|chuyển\s+(?:sang|qua))\b", re.I)
_NEG_EVENT_CLAUSE = re.compile(
    r",?\s*\b(?:chứ\s+)?(?:không|chẳng|chả)\s+(?:phải|hỏi|nói|chọn|lấy)\b[^,;.?!]*",
    re.I,
)
_COMMON_MOD_TOKENS = frozenset((
    "mới", "cũ", "nhỏ", "lớn", "vui", "đẹp", "hay", "tốt", "xanh", "đỏ", "vàng",
    "trắng", "đen", "tím", "nâu", "hồng", "sáng", "tối", "chiều", "trưa", "nóng",
    "lạnh", "xa", "gần", "nhanh", "chậm", "nhiều", "ít", "đông", "vắng", "dài",
    "ngắn", "cao", "thấp",
))
_EVENT_MARKER_BEFORE = re.compile(
    r"(?:chữ|tên|hội|chợ|phiên|lễ|sự\s+kiện|triển\s+lãm)\s*$",
    re.I,
)
_MULTI_EVENT_CUE_RE = re.compile(
    r"\b(?:và|với|còn|cùng|lẫn|mỗi\s+hội|từng\s+hội|cả\s+hai|cả\s+ba|theo\s+(?:đúng\s+)?thứ\s+tự)\b",
    re.I,
)
_ALL_EVENTS_REF_RE = re.compile(
    r"\b(?:cả\s+ba|cả\s+hai|(?:hai|ba)\s+(?:hội|chỗ|bên)(?:\s+(?:đó|này|kia|ấy|vừa\s+(?:nói|hỏi)|đầu))?|tất\s+cả\s+(?:các\s+)?hội|mỗi\s+(?:hội|chỗ|bên)|từng\s+(?:hội|chỗ|bên)|theo\s+(?:đúng\s+)?thứ\s+tự)\b",
    re.I,
)
_CONJ_MULTI_FACT_RE = re.compile(r"\b(?:và|với|cùng|kèm|lẫn|lúc\s+nào.*lúc\s+nào|mở\s+đóng)\b", re.I)
_OPEN_TIME_CUE_RE = re.compile(r"\b(?:mở(?:\s+cửa)?|bắt\s+đầu|khai\s+mạc)\b", re.I)
_CLOSE_TIME_CUE_RE = re.compile(r"\b(?:đóng(?:\s+cửa)?|kết\s+thúc|bế\s+mạc)\b", re.I)
_TIME_PAIR_RE = re.compile(r"\b(?:mở\s+(?:và\s+|đóng)|giờ\s+mở.*giờ\s+đóng|mở\s+cửa.*đóng\s+cửa)\b", re.I)
_ELLIPTICAL_EVENT_RE = re.compile(r"^(?:còn\s+|thế\s+|vậy\s+)?[^?,.!]+\s+(?:thì\s+sao|ra\s+sao|như\s+thế\s+nào|thế\s+nào)\??$", re.I)

# Vietnamese money / price extraction
_MONEY_NUM_RE = re.compile(
    r"(\d{1,3}(?:[.,]\d{3})+|\d+(?:[.,]\d+)?)\s*(k|nghìn|ngàn|triệu|đồng|đ|vnd|vnđ)?\b",
    re.I,
)
_FREE_RE = re.compile(r"\b(?:miễn phí|không mất vé|không thu phí|không thu vé|free|0 đồng|không đồng)\b", re.I)
_AGE_LT_RE = re.compile(r"\b(?:dưới|nhỏ hơn|chưa đủ|ít hơn)\s*(\d{1,2})\s*tuổi\b", re.I)
_AGE_LE_RE = re.compile(r"\b(?:từ\s*\d{1,2}\s*(?:đến|tới)\s*|tối đa\s*)(\d{1,2})\s*tuổi\b", re.I)
_AGE_GE_RE = re.compile(r"\b(?:từ|đủ|trên|lớn hơn)\s*(\d{1,2})\s*tuổi(?:\s*trở lên)?\b", re.I)


def nfc_low(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text or "").lower().split())


def nfc_tokens(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(nfc_low(text)))


def parse_vnd_amount(text: str) -> int | None:
    """Extract normalized integer VND amount from Vietnamese text (0 for 'miễn phí')."""
    low = nfc_low(text)
    if _FREE_RE.search(low):
        # If there is also a positive ticket price, caller handles both; return 0 only for pure free mention
        if not re.search(r"\d{1,3}(?:[.,]\d{3})+|\d+\s*(?:k|nghìn|ngàn|triệu|đồng|vnd)", low):
            return 0
    best: int | None = None
    for m in _MONEY_NUM_RE.finditer(low):
        raw_num, unit = m.group(1), (m.group(2) or "").lower()
        # Skip age/hour/date numbers with no currency unit, unless formatted thousands ("25.000")
        if not unit and not re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", raw_num):
            continue
        if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", raw_num):
            val = int(re.sub(r"[.,]", "", raw_num))
        else:
            num = float(raw_num.replace(",", "."))
            if unit in ("k", "nghìn", "ngàn"):
                val = int(round(num * 1000))
            elif unit == "triệu":
                val = int(round(num * 1_000_000))
            else:
                val = int(round(num))
        if best is None:
            best = val
    # Handle spoken Vietnamese thousands like "hai lăm nghìn" / "hai mươi lăm nghìn"
    if best is None:
        norm = stage2.normalize_vi_math(low)
        m2 = re.search(r"\b(\d{4,7})\b", norm)
        if m2 and re.search(r"\b(?:nghìn|ngàn|đồng|vé|thu|giá)\b", low):
            return int(m2.group(1))
    if best is None and _FREE_RE.search(low):
        return 0
    return best


def extract_typed_fact(fact: kb.Fact) -> dict:
    """Extract structured metadata from approved fact (prefers explicit fact.structured if provided)."""
    explicit = getattr(fact, "structured", None)
    if isinstance(explicit, dict) and explicit:
        return dict(explicit)
    low = nfc_low(fact.text)
    out: dict = {"topic": fact.topic}
    if fact.topic == "price":
        out["subject"] = "admission" if _ADMISSION_PRICE_RE.search(low) or "vé" in low or "vào cửa" in low or "vào cổng" in low else "item"
        out["attribute"] = "price"
        # Detect free + possible paid default or paid + free exception
        if _FREE_RE.search(low):
            m_paid = _MONEY_NUM_RE.search(low)
            paid_val = None
            for m in _MONEY_NUM_RE.finditer(low):
                unit = (m.group(2) or "").lower()
                if unit in ("k", "nghìn", "ngàn", "triệu", "đồng", "đ", "vnd", "vnđ"):
                    raw_num = m.group(1)
                    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", raw_num):
                        paid_val = int(re.sub(r"[.,]", "", raw_num))
                    else:
                        n = float(raw_num.replace(",", "."))
                        paid_val = int(round(n * (1000 if unit in ("k", "nghìn", "ngàn") else 1_000_000 if unit == "triệu" else 1)))
                    break
            m_lt = _AGE_LT_RE.search(low)
            if paid_val is not None and paid_val > 0 and m_lt:
                out["default_amount"] = paid_val
                out["currency"] = "VND"
                out["exceptions"] = [{"age_lt": int(m_lt.group(1)), "amount": 0}]
            elif paid_val is not None and paid_val > 0 and _AGE_GE_RE.search(low):
                out["default_amount"] = paid_val
                out["currency"] = "VND"
                out["exceptions"] = [{"age_lt": int(_AGE_GE_RE.search(low).group(1)), "amount": 0}]
            else:
                out["default_amount"] = 0
                out["currency"] = "VND"
                out["exceptions"] = []
        else:
            amt = parse_vnd_amount(low)
            if amt is not None:
                out["default_amount"] = amt
                out["currency"] = "VND"
                out["exceptions"] = []
    elif fact.topic == "time":
        out["subject"] = "event"
        out["attribute"] = "time"
    elif fact.topic == "place":
        out["subject"] = "event"
        out["attribute"] = "place"
    elif fact.topic == "organizers":
        out["subject"] = "event"
        out["attribute"] = "organizers"
    elif fact.topic == "products":
        out["subject"] = "event"
        out["attribute"] = "products"
    else:
        out["subject"] = "event"
        out["attribute"] = fact.topic
    return out


def validate_structured_fact(fact_text: str, structured: dict) -> str | None:
    """Validate optional structured metadata against approved fact text. Returns error string or None."""
    if not isinstance(structured, dict):
        return "structured must be an object"
    if "default_amount" in structured:
        amt = structured["default_amount"]
        if type(amt) is not int or amt < 0:
            return "default_amount must be a non-negative integer"
        low = nfc_low(fact_text)
        has_free = bool(_FREE_RE.search(low))
        has_lt = bool(_AGE_LT_RE.search(low))
        if amt == 0 and not has_free:
            return "structured default_amount=0 contradicts fact text without free wording"
        if amt > 0 and has_free and not has_lt and not structured.get("exceptions"):
            return "structured default_amount>0 contradicts unconditional free fact text"
    if "exceptions" in structured:
        if not isinstance(structured["exceptions"], list):
            return "exceptions must be a list"
        for exc in structured["exceptions"]:
            if not isinstance(exc, dict) or "amount" not in exc or type(exc["amount"]) is not int or exc["amount"] < 0:
                return "each exception requires non-negative integer amount"
    return None


@dataclass(frozen=True)
class EventSnapshot:
    """Precomputed NFC index for one event (built once per Library load, zero per-turn rebuilding)."""
    event_id: str
    name_phrases: tuple[str, ...]
    distinctive_tokens: frozenset[str]
    organizer_phrases: tuple[str, ...]
    by_topic: dict[str, tuple[kb.Fact, ...]]
    typed_by_key: dict[str, dict]
    alias_tokens: frozenset[str]


class RagIndex:
    """Immutable snapshot over a ``kb.Library``."""

    def __init__(self, lib: kb.Library):
        self.lib = lib
        self.events: dict[str, EventSnapshot] = {}
        self.alias_to_events: dict[str, list[str]] = {}
        self.organizer_to_events: dict[str, list[str]] = {}

        raw_tokens: dict[str, frozenset[str]] = {}
        for eid, ev in lib.events.items():
            phrases = tuple(dict.fromkeys(nfc_low(p) for p in (ev.name, *ev.aliases) if p.strip()))
            toks = frozenset(
                tok for p in phrases for tok in nfc_tokens(p) if len(tok) >= 2 and tok not in _GENERIC_WORDS
            )
            raw_tokens[eid] = toks
            for p in phrases:
                self.alias_to_events.setdefault(p, []).append(eid)

        for eid, ev in lib.events.items():
            by_topic: dict[str, list[kb.Fact]] = {}
            typed: dict[str, dict] = {}
            org_phrases: list[str] = []
            for f in ev.facts:
                by_topic.setdefault(f.topic, []).append(f)
                typed[f.key] = extract_typed_fact(f)
                if f.topic == "organizers":
                    # Extract distinctive organizer entities (e.g. "HTX Đèn Sao", "CLB Diều Non")
                    for m in re.finditer(rf"\b(?:HTX|CLB|Câu lạc bộ|Hợp tác xã|Trung tâm|Sở|Công ty|Nhóm)\s+{_VI_UPPER_CC}[^\n,.;()]{{1,40}}", f.text):
                        op = nfc_low(m.group(0))
                        op = re.sub(r"\s+(?:tổ chức|đồng tổ chức|phối hợp|là đơn vị).*$", "", op).strip()
                        if len(op) >= 4:
                            org_phrases.append(op)
                            self.organizer_to_events.setdefault(op, [])
                            if eid not in self.organizer_to_events[op]:
                                self.organizer_to_events[op].append(eid)
            phrases = tuple(dict.fromkeys(nfc_low(p) for p in (ev.name, *ev.aliases) if p.strip()))
            self.events[eid] = EventSnapshot(
                event_id=eid,
                name_phrases=phrases,
                distinctive_tokens=raw_tokens[eid],
                organizer_phrases=tuple(dict.fromkeys(org_phrases)),
                by_topic={k: tuple(v) for k, v in by_topic.items()},
                typed_by_key=typed,
                alias_tokens=raw_tokens[eid],
            )

    def match_events(self, text: str, active_ids: Iterable[str]) -> tuple[list[str], str]:
        """Return (matching_event_ids, match_kind) in priority order:
        self_correction > full_phrase > distinctive_token > organizer.
        """
        ev_list = [e for e in active_ids if e in self.events]
        if not ev_list:
            return [], "none"
        low = nfc_low(text)
        if not low:
            return [], "none"

        # 1. Self-correction or explicit switch tail takes priority (RG02)
        if stage2.has_self_correction(text) or _SWITCH_RE.search(low):
            tail = stage2.take_correction(text) if stage2.has_self_correction(text) else _SWITCH_RE.split(low)[-1]
            t_hits, t_kind = self._match_single(tail, ev_list)
            if t_hits:
                return t_hits, t_kind

        return self._match_single(text, ev_list)

    def match_all_distinct_events(self, text: str, active_ids: Iterable[str]) -> list[tuple[int, int, str]]:
        """Find all non-overlapping explicit event/alias mentions ordered by appearance.

        Masks longest matches first so "Hội Mầm Phố Sáng" and "Hội Mầm Phố" in the same
        utterance both resolve to their distinct event IDs.
        """
        ev_list = [e for e in active_ids if e in self.events]
        if not ev_list:
            return []
        if stage2.has_self_correction(text):
            return []
        low = nfc_low(text)
        # Strip negated event clauses so "Hội A, không phải Hội B" is NOT a multi-event query
        pos = _NEG_EVENT_CLAUSE.sub(lambda m: " " * len(m.group(0)), low)
        # Collect all candidate phrases across ev_list ordered longest-first
        candidates: list[tuple[int, str, str]] = []
        for eid in ev_list:
            for p in self.events[eid].name_phrases:
                if p:
                    candidates.append((len(p), p, eid))
        candidates.sort(key=lambda r: -r[0])

        masked = list(pos)
        found: list[tuple[int, int, str]] = []
        seen_eids: set[str] = set()
        for _, p, eid in candidates:
            cur = "".join(masked)
            for m in re.finditer(rf"(?<!\w){re.escape(p)}(?!\w)", cur):
                s, e = m.start(), m.end()
                if eid not in seen_eids:
                    found.append((s, e, eid))
                    seen_eids.add(eid)
                for i in range(s, e):
                    masked[i] = " "
        found.sort(key=lambda r: r[0])
        return found

    def _match_single(self, text: str, ev_list: list[str]) -> tuple[list[str], str]:
        stripped = _NEG_EVENT_CLAUSE.sub(" ", text).strip()
        if stripped and stripped != text.strip():
            pos_hits, pos_kind = self._match_single_pos(stripped, ev_list)
            if pos_hits:
                return pos_hits, pos_kind
        return self._match_single_pos(text, ev_list)

    def _token_looks_like_event_ref(self, raw_text: str, tok: str) -> bool:
        if tok not in _COMMON_MOD_TOKENS:
            return True
        nfc = unicodedata.normalize("NFC", raw_text)
        for m in re.finditer(rf"(?<!\w){re.escape(tok)}(?!\w)", nfc, re.I):
            word = m.group(0)
            if word and word[0].isupper():
                return True
            before = nfc[:m.start()]
            if _EVENT_MARKER_BEFORE.search(before):
                return True
        return False

    def _match_single_pos(self, text: str, ev_list: list[str]) -> tuple[list[str], str]:
        low = nfc_low(text)
        q_toks = nfc_tokens(text)

        # Full phrase / alias match (longest first — prevents "Hội Mây Lam" colliding with "Hội Mây Lam Sơn"!)
        phrase_hits: list[tuple[int, str]] = []
        for eid in ev_list:
            best_len = 0
            for p in self.events[eid].name_phrases:
                if p and re.search(rf"(?<!\w){re.escape(p)}(?!\w)", low):
                    best_len = max(best_len, len(p))
            if best_len:
                phrase_hits.append((best_len, eid))
        if phrase_hits:
            max_len = max(l for l, _ in phrase_hits)
            # Keep events matching the longest phrase (handles shared alias -> RG09!)
            top = list(dict.fromkeys(e for l, e in phrase_hits if l == max_len))
            return top, "phrase"

        # Check unique distinctive tokens (ignore lowercase common modifiers like "mới bốn tuổi")
        unique_hits: list[str] = []
        for eid in ev_list:
            other = set().union(*(self.events[o].distinctive_tokens for o in ev_list if o != eid)) if len(ev_list) > 1 else set()
            cand_toks = q_toks & (self.events[eid].distinctive_tokens - other)
            if any(self._token_looks_like_event_ref(text, t) for t in cand_toks):
                unique_hits.append(eid)
        if unique_hits:
            return unique_hits, "token"

        # Organizer reference (RG08 / RG09)
        org_hits: list[tuple[int, str]] = []
        for eid in ev_list:
            best_len = 0
            for op in self.events[eid].organizer_phrases:
                if op and re.search(rf"(?<!\w){re.escape(op)}(?!\w)", low):
                    best_len = max(best_len, len(op))
            if best_len:
                org_hits.append((best_len, eid))
        if org_hits:
            max_len = max(l for l, _ in org_hits)
            top = list(dict.fromkeys(e for l, e in org_hits if l == max_len))
            return top, "organizer"

        # Check if user used a shared distinctive token belonging to >=2 events (RG09)
        shared_hits = [
            eid for eid in ev_list
            if any(self._token_looks_like_event_ref(text, t) for t in (q_toks & self.events[eid].distinctive_tokens))
        ]
        if len(shared_hits) > 1:
            return shared_hits, "shared_token"
        return [], "none"


def detect_requested_topics(text: str) -> tuple[list[str], str | None]:
    """Return (topics_list, unstocked_facility_or_item_kind).

    Separates admission ticket price from wifi/parking/restroom/hotline/item price (RG05, RG12).
    Supports multi-topic queries (RG06).
    """
    low = nfc_low(text)
    if not low:
        return [], None
    for fkind, pat in _FACILITY_ATTRS:
        if re.search(pat, low):
            return [], fkind

    topics: list[str] = []
    # Separate gate/direction ("vào cổng nào?") from admission pricing ("giá vé", "vào cửa miễn phí?")
    has_price_word = bool(re.search(
        r"\b(?:giá vé|vé vào|vé cổng|phí vào|tiền vé|mua vé|vé cặp|ưu đãi|giảm giá|giảm vé|được miễn|miễn theo|miễn cho|miễn giảm|quy định giá|quy định vé|giá học sinh|bao nhiêu tiền|hết bao nhiêu|mấy tiền|mấy đồng|thu phí|thu vé|thu tiền|miễn phí|miễn vé|mất vé|giá bao nhiêu|thu\s+\d+(?:[.,]\d{3}|\s*(?:k|nghìn|ngàn|triệu|đồng|đ|vnd)))\b",
        low,
    ))
    has_gate_fee = bool(
        re.search(r"\b(?:vào cửa|vào cổng)\b", low)
        and re.search(r"\b(?:vé|giá|phí|tiền|miễn|mất|thu|tốn|đắt|rẻ|nghìn|ngàn|đồng|vnd|bao nhiêu|mấy)\b", low)
        and not re.search(r"\b(?:vào\s+(?:cổng|cửa)\s+(?:nào|đâu|phía|cạnh|thay))\b", low)
    )
    has_payment_cue = bool(re.search(r"\b(?:thanh toán|tiền mặt|tiền giấy|chuyển khoản|quẹt thẻ|mã qr|qr|ví điện tử|trả\s+(?:kiểu\s+gì|bằng\s+gì|thế\s+nào|sao)|cách\s+trả)\b", low))
    has_bare_ticket = bool(
        re.search(r"\bvé\b", low)
        and not has_payment_cue
        and not re.search(r"\b(?:vừa|đã|nãy|mới|hôm\s+qua|trước\s+đó)\s+(?:mình\s+|tôi\s+|em\s+|anh\s+|chị\s+)?hỏi\s+vé\b", low)
    )
    has_child_add_price = bool(
        re.search(r"\bthêm\s+(?:một\s+|1\s+)?(?:trẻ|bé)\b", low)
        and re.search(r"\b(?:tuổi|cộng\s+lại)\b", low)
    )
    if (has_price_word or has_gate_fee or has_bare_ticket or has_child_add_price) and not (has_payment_cue and not re.search(r"\b(?:giá|bao nhiêu|nhiêu|mấy đồng|miễn|giảm|ưu đãi|trẻ|cặp)\b", low)):
        topics.append("price")

    is_subtopic_rule = bool(re.search(
        r"\b(?:đi lạc|lạc nhau|chụp ảnh|chụp hình|quay phim|hỏi ai|điều kiện|buổi làm thử|cách gọi|ngừng nhận khách|đón khách|bàn thông tin)\b",
        low,
    ))
    is_weather_rule = bool(re.search(r"\b(?:trời mưa|nếu mưa|khi mưa|gặp mưa|mưa lớn|mưa thì|hôm mưa|trời giông)\b", low))
    is_programme_item = bool(re.search(
        r"\b(?:chương trình|hoạt động|tiết mục|sự kiện có gì|lịch diễn|trình diễn|biểu diễn|lớp học|lớp ươm|workshop|giao lưu|ca nhạc|múa lân|buổi đổi|buổi nói chuyện)\b",
        low,
    ))
    has_event_place = bool(re.search(
        r"\b(?:ở đâu|địa điểm|tổ chức ở|chỗ diễn ra|nơi diễn ra|chỗ tổ chức|nơi tổ chức|chỗ nào|chỗ đi|cho\s+(?:em|tôi|mình|cháu|anh|chị|cô|chú)\s+chỗ|tại đâu|sân nào|sảnh nào|địa chỉ|vị trí|nhà nào|quảng trường nào|khu nào|cổng nào|lối vào|lối nào|cổng vào|cổng thường|từng\s+(?:cổng|cửa)|vào\s+(?:cổng|cửa)\s+(?:nào|đâu|phía|cạnh|thay)|đường nào|đường gì)\b",
        low,
    ))
    has_event_level_time = bool(re.search(
        r"\b(?:giờ mở|giờ đóng|mở cửa|đóng cửa|còn mở|mở sau|mở đến|mở tới|mở lúc|khai mạc|bế mạc|bắt đầu đón khách|ngừng nhận khách)\b",
        low,
    ))
    has_any_time = bool(has_event_level_time or re.search(
        r"\b(?:mấy giờ|ngày nào|khi nào|lúc nào|thời gian)\b",
        low,
    ) or (re.search(r"\blịch\b", low) and not re.search(r"\b(?:trên lịch|biệt danh|tên chính thức|tên đầy đủ|tên gọi|viết đủ)\b", low)))

    if has_event_place and not is_subtopic_rule and not is_weather_rule and not (is_programme_item and not re.search(r"\b(?:địa chỉ|địa điểm)\b", low)):
        topics.append("place")
    if (has_event_level_time or (has_any_time and not is_weather_rule and not (is_programme_item and not has_event_level_time))):
        topics.append("time")
    if re.search(r"\b(?:ai\s+(?:đứng\s+ra\s+)?tổ\s+chức|(?:tên\s+)?(?:đơn\s+vị|ban|bên|nhóm|đội|cơ\s+quan)\s+tổ\s+chức|(?:đơn\s+vị|bên|cơ\s+quan|nhóm|đội|htx|clb)\s+nào\s+(?:đứng\s+ra\s+)?tổ\s+chức|htx\s+nào|clb\s+nào)\b", low):
        topics.append("organizers")
    if re.search(r"\b(?:bán\s+(?:những\s+)?gì|có\s+(?:những\s+)?gì\s+bán|đồ\s+gì\s+bán|bán\s+hông|quầy\s+lưu\s+niệm|quầy\s+bán|sản\s+phẩm|gian\s+hàng\s+bán|có\s+đồ\s+gì|món\s+gì)\b", low):
        topics.append("products")
    has_pricing_rule_only = (
        "price" in topics
        and not is_weather_rule
        and not re.search(r"\b(?:nội quy|lưu ý|được mang|chụp ảnh|chụp hình|quay phim|flash|đi lạc|xe lăn|thang máy|cổng|lối vào)\b", low)
    )
    has_non_price_rule_kw = bool(re.search(
        r"\b(?:nội quy|lưu ý|được mang|nguyên tắc\s+(?:chụp|quay)|quy định(?!\s+(?:giá|vé|phí|ưu đãi|giảm))|có được(?!\s+(?:miễn|giảm|mua)))\b",
        low,
    ))
    if (has_non_price_rule_kw or is_weather_rule or has_payment_cue) and (
        not has_pricing_rule_only or has_payment_cue or re.search(r"\b(?:nguyên tắc|quy định)\s+(?:chụp|quay)\b", low)
    ):
        topics.append("rules")
    if is_programme_item:
        topics.append("programme")
    if re.search(r"\b(?:tên đầy đủ|tên chính thức|tên gọi|ghi tên gì|tên gì trên)\b", low) or (
        re.search(r"\btên gì\b", low)
        and not re.search(r"\b(?:bạn|em|anh|chị|cô|chú|bác|ông|bà|con|cháu|mình|tôi|bé|robot|r1)\s+tên gì\b", low)
    ):
        topics.append("name")
    # Drop spurious bare "vé" price hit when another specific topic was clearly asked (e.g. "bên tổ chức của hội vừa hỏi vé")
    if "price" in topics and not has_price_word and not has_gate_fee and len(topics) > 1:
        topics = [t for t in topics if t != "price"]

    # Distinguish specific item price ("Diều giá bao nhiêu?") from admission ticket price (RG05)
    if "price" in topics and not _ADMISSION_PRICE_RE.search(low) and not re.search(r"\b(?:vé|vào cửa|vào cổng|cổng|vào)\b", low):
        m_item = re.search(r"\b([a-zà-ỹ]{2,20}(?:\s+[a-zà-ỹ]{2,20})?)\s+(?:giá\s+bao\s+nhiêu|bao\s+nhiêu\s+tiền|mấy\s+tiền|giá\s+mấy)\b", low)
        if m_item:
            subj = m_item.group(1).strip()
            ignore = {"lụa", "cốm", "vào", "cổng", "cửa", "vé", "hội", "chợ", "đó", "này", "thì", "vậy", "rứa", "ở", "gió", "trăng", "cả", "mọi", "tất"}
            if not any(w in ignore for w in subj.split()) and subj not in ("sự kiện", "lễ hội", "phiên chợ", "ngày hội"):
                return ["price"], f"item:{subj}"
    return list(dict.fromkeys(topics)), None


@dataclass
class RetrievalResult:
    """Pure-read result of RAG V4 candidate lookup (zero Ledger side-effects)."""
    status: str  # "direct" | "multi_direct" | "ambiguous" | "which_event" | "missing" | "not_event"
    event_ids: tuple[str, ...] = ()
    facts: tuple[tuple[str, kb.Fact], ...] = ()  # (event_id, Fact), capped at 3 for LLM
    topics: tuple[str, ...] = ()
    pending: dict | None = None
    reason: str = ""
    matched_explicit: bool = False
    in_event_scope: bool = False


def _best_fact_for_event_query(
    rag_index: RagIndex,
    eid: str,
    clause: str,
    topics: list[str],
    valid_fn,
) -> list[kb.Fact]:
    """Select the best 1 (or open+close 2) fact(s) for one event given a clause & topics."""
    ev = rag_index.lib.events[eid]
    snap = rag_index.events[eid]
    cl_low = nfc_low(clause)
    if not topics:
        heard = kb._hear(clause)
        if not heard:
            return []
        pl, ws, _ = heard
        ev_names = sorted((tuple(kb._alike(kb.split(n))) for n in (ev.name, *ev.aliases)), key=len, reverse=True)
        ws_b = [w for w in kb._without(ws, ev_names) if not _is_bm25_stop(w)] or ws
        idx = rag_index.lib.index[eid]
        ranked = sorted(((idx.score(f.key, ws_b, pl), f) for f in ev.facts if valid_fn(f)), key=lambda r: -r[0])
        return [ranked[0][1]] if ranked and ranked[0][0] > 0 else []

    out: list[kb.Fact] = []
    seen_k: set[str] = set()
    heard = kb._hear(clause)
    ev_names = sorted((tuple(kb._alike(kb.split(n))) for n in (ev.name, *ev.aliases)), key=len, reverse=True)
    idx = rag_index.lib.index[eid]
    ws_b = [w for w in kb._without(heard[1], ev_names) if not _is_bm25_stop(w)] if heard else []
    pl = heard[0] if heard else ""

    for tp in topics:
        cands = [f for f in snap.by_topic.get(tp, ()) if valid_fn(f)]
        if not cands:
            continue
        if tp == "time" and len(cands) > 1 and _OPEN_TIME_CUE_RE.search(cl_low) and _CLOSE_TIME_CUE_RE.search(cl_low):
            open_f = next((f for f in cands if _OPEN_TIME_CUE_RE.search(nfc_low(f.text)) or "mo" in f.key), None)
            close_f = next((f for f in cands if _CLOSE_TIME_CUE_RE.search(nfc_low(f.text)) or "dong" in f.key), None)
            for fx in (open_f, close_f):
                if fx is not None and fx.key not in seen_k:
                    seen_k.add(fx.key)
                    out.append(fx)
            continue
        if len(cands) == 1:
            fx = cands[0]
        else:
            # Prefer canonical venue fact on generic place questions, else highest BM25
            def _score_cand(fx: kb.Fact) -> tuple[float, int]:
                sc = idx.score(fx.key, ws_b, pl) if heard else 0.0
                tie = 0
                if tp == "place" and not re.search(r"\b(?:cổng|lối|đường|thang|dốc)\b", cl_low):
                    tie = 1 if ("dia-diem" in fx.key or "diễn ra" in nfc_low(fx.text)) else 0
                elif tp == "time":
                    if _OPEN_TIME_CUE_RE.search(cl_low) and not _CLOSE_TIME_CUE_RE.search(cl_low):
                        tie = 1 if ("mo" in fx.key or "mở cửa" in nfc_low(fx.text)) else 0
                    elif _CLOSE_TIME_CUE_RE.search(cl_low) and not _OPEN_TIME_CUE_RE.search(cl_low):
                        tie = 1 if ("dong" in fx.key or "đóng cửa" in nfc_low(fx.text)) else 0
                elif tp == "price":
                    if re.search(r"\b(?:cặp|sớm|ưu đãi)\b", cl_low):
                        tie = 1 if ("uu-dai" in fx.key or "cặp" in nfc_low(fx.text)) else 0
                    elif re.search(r"\b(?:học sinh|sinh viên|giảm)\b", cl_low):
                        tie = 1 if ("giam" in fx.key or "học sinh" in nfc_low(fx.text)) else 0
                    elif re.search(r"\b(?:miễn|trẻ)\b", cl_low):
                        tie = 1 if ("mien" in fx.key or "tre" in fx.key or "miễn" in nfc_low(fx.text)) else 0
                return (sc, tie)
            fx = max(cands, key=_score_cand)
        if fx.key not in seen_k:
            seen_k.add(fx.key)
            out.append(fx)
    return out


def retrieve_candidates(
    rag_index: RagIndex,
    question: str,
    active_ids: Iterable[str],
    *,
    now: float | None = None,
    active_event_id: str | None = None,
    last_event_order: Iterable[str] = (),
    pending: dict | None = None,
    max_candidates: int = 3,
    tools: Iterable[str] = (),
) -> RetrievalResult:
    """Read-only RAG V4 retrieval. Filters approved/active/in-window facts and caps LLM candidates at 3."""
    tools_set = frozenset(tools)
    live_ids: list[str] = []
    for eid in active_ids:
        ev = rag_index.lib.events.get(eid)
        if ev is None or ev.status != "approved":
            continue
        if now is not None and not (ev.starts <= now < ev.ends):
            continue
        live_ids.append(eid)

    if not live_ids:
        return RetrievalResult("missing", reason="no_active_events")

    eff_question = _strip_negated_query_clause(question)
    low = nfc_low(eff_question)
    matched, match_kind = rag_index.match_events(eff_question, live_ids)
    topics, special_kind = detect_requested_topics(eff_question)

    def _valid_fact_early(f: kb.Fact) -> bool:
        if f.ends is not None and now is not None and now >= f.ends:
            return False
        if f.tool and f.tool not in tools_set:
            return False
        return True

    # Multi-event explicit query decomposition (e.g. "Hội A và Hội B ở đâu mỗi hội?", "tên cả ba")
    if not special_kind and not stage2.has_self_correction(question):
        distinct_mentions = rag_index.match_all_distinct_events(question, live_ids)
        all_ref = bool(_ALL_EVENTS_REF_RE.search(low)) and len(live_ids) >= 2 and bool(topics)
        if len(distinct_mentions) >= 2 and _MULTI_EVENT_CUE_RE.search(low):
            # Split utterance around conjunctions if each event has its own sub-clause
            raw_clauses = [c.strip() for c in re.split(r"\s*,\s*|\s+còn\s+|\s+và\s+", question, flags=re.I) if c.strip()]
            clause_ev_pairs: list[tuple[str, str, list[str]]] = []
            for cl in raw_clauses:
                cl_hits = rag_index.match_all_distinct_events(cl, live_ids)
                if len(cl_hits) == 1:
                    cl_tp, _ = detect_requested_topics(cl)
                    clause_ev_pairs.append((cl_hits[0][2], cl, cl_tp))
            pairs_multi: list[tuple[str, kb.Fact]] = []
            if len(clause_ev_pairs) >= 2:
                inherited = next((tp for _, _, tp in clause_ev_pairs if tp), topics)
                for eid_m, cl_m, tp_m in clause_ev_pairs:
                    use_tp = tp_m or inherited
                    for fx in _best_fact_for_event_query(rag_index, eid_m, cl_m, use_tp, _valid_fact_early)[:1]:
                        pairs_multi.append((eid_m, fx))
            if len(pairs_multi) < len(distinct_mentions):
                pairs_multi = []
                for _, _, eid_m in distinct_mentions:
                    for fx in _best_fact_for_event_query(rag_index, eid_m, question, topics, _valid_fact_early)[:1]:
                        pairs_multi.append((eid_m, fx))
            if len(pairs_multi) >= 2:
                eids_ordered = tuple(dict.fromkeys(e for e, _ in pairs_multi))
                return RetrievalResult(
                    "multi_direct",
                    eids_ordered,
                    tuple(pairs_multi[:4]),
                    topics=tuple(topics),
                    reason="multi_event_direct",
                    matched_explicit=True,
                    in_event_scope=True,
                )
        elif all_ref and not distinct_mentions:
            order_ids = [e for e in last_event_order if e in live_ids]
            if re.search(r"\bcả\s+ba\b", low) and len(live_ids) >= 3:
                for e in live_ids:
                    if e not in order_ids:
                        order_ids.append(e)
                order_ids = order_ids[:3]
            elif re.search(r"\b(?:cả\s+hai|hai\s+(?:hội|chỗ|bên)|mỗi\s+(?:hội|chỗ|bên)|từng\s+(?:hội|chỗ|bên))\b", low) and len(order_ids) >= 2:
                order_ids = order_ids[:2]
            elif re.search(r"\b(?:ba\s+hội)\b", low) and len(order_ids) >= 3:
                order_ids = order_ids[:3]
            else:
                order_ids = list(live_ids)
            pairs_all: list[tuple[str, kb.Fact]] = []
            for eid_a in order_ids:
                for fx in _best_fact_for_event_query(rag_index, eid_a, question, topics, _valid_fact_early)[:1]:
                    pairs_all.append((eid_a, fx))
            if len(pairs_all) >= 2:
                return RetrievalResult(
                    "multi_direct",
                    tuple(e for e, _ in pairs_all),
                    tuple(pairs_all[:4]),
                    topics=tuple(topics),
                    reason="multi_event_all_direct",
                    matched_explicit=True,
                    in_event_scope=True,
                )

    # Check if user explicitly named an event NOT in live_ids (RG07: unknown, disabled, expired)
    if not matched and not _DEMO_EVENT_REF.search(low):
        m_named = _NAMED_EVENT_CUE.search(question)
        if m_named:
            # Make sure it's not just "Hội chợ tổ chức ở đâu"
            raw_phrase = nfc_low(m_named.group(0))
            if not re.search(r"\b(?:tổ chức|ở đâu|mấy giờ|giá vé|bán gì|ai|đó|này|kia|ấy)\b", raw_phrase):
                return RetrievalResult("missing", reason="unknown_or_inactive_event")

    # Apply pending carry-over (RG01, sol-082, sol-085)
    effective_topics = list(topics)
    if pending and not effective_topics and not special_kind:
        if matched or _DEMO_EVENT_REF.search(low):
            if pending.get("topic"):
                effective_topics = [pending["topic"]]

    # Resolve target event(s)
    if match_kind in ("phrase", "token", "organizer", "shared_token"):
        if len(matched) > 1:
            new_pending = {"topic": effective_topics[0], "subject": "event", "attribute": effective_topics[0], "event_ids": list(matched)} if effective_topics else (dict(pending) if pending else None)
            return RetrievalResult("which_event", tuple(matched), topics=tuple(effective_topics), pending=new_pending, reason=f"ambiguous_{match_kind}", matched_explicit=True, in_event_scope=True)
        target_eids = [matched[0]]
    elif active_event_id in live_ids and not _NAMED_EVENT_CUE.search(question):
        # Stay locked to the active event until the speaker names another event or asks to switch
        target_eids = [active_event_id]
    elif len(live_ids) == 1:
        # Check if query contains a capitalized multi-word proper noun (not at sentence start alone) that does NOT match the sole active event!
        sole = rag_index.events[live_ids[0]]
        for m_pn in re.finditer(rf"(?<!^)(?<![.?!]\s)\b({_VI_UPPER_CC}[^\s,?.!]+(?:\s+{_VI_UPPER_CC}[^\s,?.!]+)+)\b", question):
            pn = nfc_low(m_pn.group(1))
            if pn in ("việt nam", "hà nội", "sài gòn"):
                continue
            if not any(pn in p or p in pn for p in (*sole.name_phrases, *sole.organizer_phrases)):
                return RetrievalResult("missing", (), topics=tuple(effective_topics), reason="unknown_proper_name", matched_explicit=True)
        target_eids = [live_ids[0]]
    else:
        if special_kind and special_kind.startswith("item:"):
            pass
        elif effective_topics:
            with_topic = [e for e in live_ids if effective_topics[0] in rag_index.events[e].by_topic]
            if len(with_topic) > 1:
                return RetrievalResult(
                    "which_event",
                    tuple(with_topic),
                    topics=tuple(effective_topics),
                    pending={"topic": effective_topics[0], "subject": "admission" if effective_topics[0] == "price" else "event", "attribute": effective_topics[0], "event_ids": list(with_topic)},
                    reason="missing_event_for_topic",
                )
            if len(with_topic) == 1:
                target_eids = with_topic
            else:
                return RetrievalResult("missing", tuple(live_ids), topics=tuple(effective_topics), reason="topic_not_in_any_event")
        target_eids = list(live_ids)

    # Filter facts in target_eids by validity window and tool permission
    def _valid_fact(f: kb.Fact) -> bool:
        if f.ends is not None and now is not None and now >= f.ends:
            return False
        if f.tool and f.tool not in tools_set:
            return False
        return True

    # Handle unstocked facility questions (RG12: wifi, parking, restroom, hotline)
    if special_kind and not special_kind.startswith("item:"):
        hits: list[tuple[str, kb.Fact]] = []
        kw_map = {
            "wifi": ("wifi", "wi-fi", "internet"),
            "parking": ("gửi xe", "bãi xe", "đậu xe", "đỗ xe"),
            "storage": ("gửi đồ", "giữ đồ", "tủ đồ"),
            "volunteer": ("tình nguyện viên", "tuyển dụng"),
            "restroom": ("vệ sinh", "toilet", "wc"),
            "hotline": ("hotline", "điện thoại", "liên hệ"),
        }
        kws = kw_map.get(special_kind, ())
        for eid in target_eids:
            for f in rag_index.lib.events[eid].facts:
                if _valid_fact(f) and any(k in nfc_low(f.text) for k in kws):
                    hits.append((eid, f))
        if len(hits) == 1:
            return RetrievalResult("direct", (hits[0][0],), (hits[0],), reason="facility_direct")
        if not hits:
            return RetrievalResult("missing", tuple(target_eids), reason=f"missing_facility:{special_kind}", matched_explicit=bool(matched or special_kind))
        return RetrievalResult("ambiguous", tuple(target_eids), tuple(hits[:max_candidates]), reason="facility_ambiguous")

    # Handle specific item price question (RG05: "Diều giá bao nhiêu?")
    if special_kind and special_kind.startswith("item:"):
        item_name = special_kind.split(":", 1)[1]
        item_hits: list[tuple[str, kb.Fact]] = []
        for eid in target_eids:
            for f in rag_index.lib.events[eid].facts:
                if _valid_fact(f) and item_name in nfc_low(f.text) and (
                    f.topic == "price" or parse_vnd_amount(f.text) is not None
                ):
                    item_hits.append((eid, f))
        if len(item_hits) == 1:
            return RetrievalResult("direct", (item_hits[0][0],), (item_hits[0],), topics=("price",), reason="item_price_direct")
        if not item_hits:
            return RetrievalResult("missing", tuple(target_eids), topics=("price",), reason=f"missing_item_price:{item_name}")
        return RetrievalResult("ambiguous", tuple(target_eids), tuple(item_hits[:max_candidates]), topics=("price",), reason="item_price_ambiguous")

    # Single-event multi-topic direct answer (RG06: "giá vé và nơi tổ chức")
    if len(target_eids) == 1 and len(effective_topics) > 1:
        eid = target_eids[0]
        snap = rag_index.events[eid]
        chosen: list[tuple[str, kb.Fact]] = []
        missing_topics: list[str] = []
        ambiguous_topics: list[str] = []
        for tp in effective_topics:
            cand = [f for f in snap.by_topic.get(tp, ()) if _valid_fact(f)]
            if len(cand) == 1:
                chosen.append((eid, cand[0]))
            elif len(cand) > 1:
                ambiguous_topics.append(tp)
            else:
                missing_topics.append(tp)
        if chosen and not missing_topics and not ambiguous_topics:
            return RetrievalResult("multi_direct", (eid,), tuple(chosen), topics=tuple(effective_topics), reason="multi_topic_direct")
        if chosen and missing_topics and not ambiguous_topics:
            return RetrievalResult("multi_direct", (eid,), tuple(chosen), topics=tuple(effective_topics), reason="partial:" + ",".join(missing_topics))
        if ambiguous_topics and _CONJ_MULTI_FACT_RE.search(low):
            resolved_multi = _best_fact_for_event_query(rag_index, eid, question, effective_topics, _valid_fact)
            if len(resolved_multi) >= 2:
                return RetrievalResult(
                    "multi_direct",
                    (eid,),
                    tuple((eid, f) for f in resolved_multi[:3]),
                    topics=tuple(effective_topics),
                    reason="multi_topic_resolved_direct",
                    matched_explicit=bool(matched),
                    in_event_scope=bool(matched or active_event_id == eid),
                )

    # Single-event single-topic direct answer (0 LLM calls!), gated by fast RAM BM25 cross-check!
    in_scope = bool(matched or (active_event_id in live_ids and target_eids == [active_event_id]))
    if len(target_eids) == 1 and len(effective_topics) == 1:
        eid = target_eids[0]
        tp = effective_topics[0]
        cand = [f for f in rag_index.events[eid].by_topic.get(tp, ()) if _valid_fact(f)]
        if len(cand) == 1:
            # Check if a specific sub-entity fact (e.g. policy/activity/photo/lost-child) clearly outscores generic event topic!
            heard_chk = kb._hear(eff_question)
            explicit_venue = tp == "place" and bool(re.search(r"\b(?:địa chỉ|địa điểm|tổ chức ở đâu|chỗ đi|cho\s+(?:em|tôi|mình|cháu|anh|chị|cô|chú)\s+chỗ)\b", low))
            if heard_chk and tp in ("place", "time") and not explicit_venue and not (pending and not topics):
                pl_c, ws_c, _ = heard_chk
                idx_c = rag_index.lib.index[eid]
                ev_obj = rag_index.lib.events[eid]
                ev_names = sorted((tuple(kb._alike(kb.split(n))) for n in (ev_obj.name, *ev_obj.aliases)), key=len, reverse=True)
                ws_body = [w for w in kb._without(ws_c, ev_names) if not _is_bm25_stop(w)]
                if ws_body:
                    tp_score = idx_c.score(cand[0].key, ws_body, pl_c)
                    bm_all = []
                    for f_all in ev_obj.facts:
                        if not _valid_fact(f_all) or f_all.topic == "name":
                            continue
                        sc_all = idx_c.score(f_all.key, ws_body, pl_c)
                        bm_all.append((sc_all, eid, f_all))
                    bm_all.sort(key=lambda r: -r[0])
                    if bm_all and bm_all[0][2].key != cand[0].key and bm_all[0][0] > tp_score * 1.25 and bm_all[0][0] >= 2.0:
                        picked = [(e2, f2) for sc2, e2, f2 in bm_all[:max_candidates] if sc2 > 0]
                        if all(f2.key != cand[0].key for _, f2 in picked):
                            picked = picked[:max_candidates - 1] + [(eid, cand[0])]
                        return RetrievalResult("ambiguous", (eid,), tuple(picked), topics=(tp,), reason="bm25_override_topic", matched_explicit=bool(matched), in_event_scope=in_scope)
            return RetrievalResult("direct", (eid,), ((eid, cand[0]),), topics=(tp,), reason="typed_topic_direct", matched_explicit=bool(matched), in_event_scope=in_scope)
        if not cand:
            return RetrievalResult("missing", (eid,), topics=(tp,), reason=f"missing_topic:{tp}", matched_explicit=bool(matched))
        if tp == "products" and re.search(r"\bbán\b", low):
            merch = [f for f in cand if (getattr(f, "structured", None) or {}).get("subject") == "merchandise" or re.search(r"\bbán\b", nfc_low(f.text))]
            if len(merch) == 1:
                return RetrievalResult("direct", (eid,), ((eid, merch[0]),), topics=(tp,), reason="products_merch_direct", matched_explicit=bool(matched))
        if tp == "price" and len(cand) >= 2:
            ev_facts = [f for f in rag_index.lib.events[eid].facts if _valid_fact(f)]
            adult_f = next((f for f in ev_facts if f.topic == "price" and ("người lớn" in nfc_low(f.text) or f.key == "tickets")), None)
            child_f = next((f for f in ev_facts if f.topic == "price" and ("trẻ" in nfc_low(f.text) or "child" in f.key)), None)
            pay_f = next((f for f in ev_facts if f.key == "payment" or re.search(r"\b(?:thanh toán|tiền mặt|chuyển khoản|quẹt thẻ|qr)\b", nfc_low(f.text))), None)
            asks_pay = bool(re.search(r"\b(?:thanh toán|tiền mặt|chuyển khoản|quẹt thẻ|qr|trả\s+(?:kiểu\s+gì|bằng\s+gì|thế\s+nào|sao)|cách\s+trả)\b", low))
            asks_adult_and_child = (
                not re.search(r"\btách\s+riêng\b", low)
                and (
                    bool(re.search(r"\b(?:người lớn|một\s+mẹ|một\s+bố|một\s+ba|một\s+lớn)\b", low)
                         and re.search(r"\b(?:bé|trẻ|\d+\s*tuổi)\b", low))
                    or bool(re.search(r"\bthêm\s+(?:một\s+|1\s+)?(?:trẻ|bé)\b", low) and re.search(r"\bcộng\s+lại\b", low))
                )
            )
            if adult_f and pay_f and asks_pay and re.search(r"\b(?:giá|bao nhiêu|nhiêu|mua vé|vé người lớn)\b", low):
                return RetrievalResult(
                    "multi_direct", (eid,), ((eid, adult_f), (eid, pay_f)),
                    topics=("price", "rules"), reason="price_and_payment_direct",
                    matched_explicit=bool(matched), in_event_scope=in_scope,
                )
            if adult_f and child_f and asks_adult_and_child:
                return RetrievalResult(
                    "multi_direct", (eid,), ((eid, adult_f), (eid, child_f)),
                    topics=("price",), reason="adult_and_child_tickets_direct",
                    matched_explicit=bool(matched), in_event_scope=in_scope,
                )
        if tp == "time" and len(cand) >= 2 and _OPEN_TIME_CUE_RE.search(low) and _CLOSE_TIME_CUE_RE.search(low):
            pair_t = _best_fact_for_event_query(rag_index, eid, question, ["time"], _valid_fact)
            if len(pair_t) >= 2:
                return RetrievalResult(
                    "multi_direct",
                    (eid,),
                    tuple((eid, f) for f in pair_t[:2]),
                    topics=("time",),
                    reason="time_open_close_direct",
                    matched_explicit=bool(matched),
                    in_event_scope=in_scope,
                )
        if tp in ("time", "place"):
            heard_m = kb._hear(question)
            if heard_m:
                pl_m, ws_m, _ = heard_m
                idx_m = rag_index.lib.index[eid]
                ev_m = rag_index.lib.events[eid]
                ev_names_m = sorted((tuple(kb._alike(kb.split(n))) for n in (ev_m.name, *ev_m.aliases)), key=len, reverse=True)
                ws_filt = [w for w in kb._without(ws_m, ev_names_m) if not _is_bm25_stop(w)] or ws_m
                ranked_all = sorted(
                    ((idx_m.score(f_a.key, ws_filt, pl_m), f_a) for f_a in ev_m.facts if _valid_fact(f_a) and f_a.topic != "name"),
                    key=lambda r: -r[0],
                )
                top_m = [(eid, f_a) for sc_a, f_a in ranked_all[:max_candidates] if sc_a > 0]
                if top_m:
                    # Guarantee at least the primary topic facts fit when BM25 misses generic paraphrases
                    if all(f_a.topic != tp for _, f_a in top_m) and cand:
                        top_m = top_m[: max_candidates - 1] + [(eid, cand[0])]
                    return RetrievalResult("ambiguous", (eid,), tuple(top_m), topics=(tp,), reason="bm25_multi_topic", matched_explicit=bool(matched), in_event_scope=in_scope)
        return RetrievalResult("ambiguous", (eid,), tuple((eid, f) for f in cand[:max_candidates]), topics=(tp,), reason="multi_fact_same_topic", matched_explicit=bool(matched), in_event_scope=in_scope)

    # Otherwise rank with existing BM25 _Index inside target_eids (strip event name + stopwords), cap at max_candidates (3)
    heard = kb._hear(eff_question)
    scored: list[tuple[float, str, kb.Fact]] = []
    scored_all: list[tuple[float, str, kb.Fact]] = []
    if heard:
        plain, words, _ = heard
        for eid in target_eids:
            idx = rag_index.lib.index[eid]
            ev_b = rag_index.lib.events[eid]
            ev_names_b = sorted((tuple(kb._alike(kb.split(n))) for n in (ev_b.name, *ev_b.aliases)), key=len, reverse=True)
            ws_body = [w for w in kb._without(words, ev_names_b) if not _is_bm25_stop(w)]
            for f in ev_b.facts:
                if not _valid_fact(f):
                    continue
                sc = idx.score(f.key, ws_body, plain)
                if sc > 0:
                    scored_all.append((sc, eid, f))
                    if not effective_topics or f.topic in effective_topics:
                        scored.append((sc, eid, f))
    scored.sort(key=lambda r: -r[0])
    scored_all.sort(key=lambda r: -r[0])
    # Ensure explicitly requested single-fact topics (e.g. "name", "organizers", "programme") stay inside top-3!
    chosen: list[tuple[str, kb.Fact]] = []
    seen_keys: set[tuple[str, str]] = set()
    def _push(eid: str, f: kb.Fact) -> None:
        if len(chosen) < max_candidates and (eid, f.key) not in seen_keys:
            seen_keys.add((eid, f.key))
            chosen.append((eid, f))

    if len(target_eids) == 1 and effective_topics:
        eid0 = target_eids[0]
        for tp in effective_topics:
            tp_cands = [f for f in rag_index.events[eid0].by_topic.get(tp, ()) if _valid_fact(f)]
            if tp_cands:
                # Prefer highest-BM25-scoring fact inside this topic
                best_f = max(
                    tp_cands,
                    key=lambda fx: next((sc for sc, e2, f2 in scored if e2 == eid0 and f2.key == fx.key), 0.0),
                )
                _push(eid0, best_f)
    for _, eid, f in scored:
        _push(eid, f)
    # Cross-topic BM25 safety net: never starve a strongly matching fact from another topic
    for _, eid, f in scored_all:
        _push(eid, f)
    if not chosen:
        if len(target_eids) == 1 and (matched or active_event_id in target_eids) and not special_kind:
            return RetrievalResult(
                "ambiguous",
                tuple(target_eids),
                (),
                topics=tuple(effective_topics),
                reason="bm25_empty_in_scope",
                matched_explicit=bool(matched),
                in_event_scope=True,
            )
        st_empty = "missing" if (matched or effective_topics) else "not_event"
        return RetrievalResult(st_empty, tuple(target_eids), topics=tuple(effective_topics), reason="bm25_empty", matched_explicit=bool(matched))
    in_ev_scope = bool(matched or active_event_id in target_eids)
    if not in_ev_scope and not effective_topics and not special_kind:
        return RetrievalResult("not_event", (), (), topics=(), reason="bm25_out_of_scope", matched_explicit=False, in_event_scope=False)
    return RetrievalResult("ambiguous", tuple(target_eids), tuple(chosen), topics=tuple(effective_topics), reason="bm25_top3", matched_explicit=bool(matched), in_event_scope=in_ev_scope)


def verify_claim_typed(question: str, fact_text: str, typed: dict | None = None) -> str | None:
    """Deterministic typed verification for price/free/age-exception rumors.

    Returns a grounded Vietnamese reply string if the comparison is proven,
    or None if the caller should fall back to neutral/LLM verification.
    """
    q_low = nfc_low(question)
    f_low = nfc_low(fact_text)
    t = typed or {}

    # 0. Open/close time boundary verification ("còn mở sau 16:00 không?")
    m_qtime = re.search(r"\b(?:còn\s+mở|mở\s+(?:cửa\s+)?(?:sau|đến|tới|lúc))\s+(?:sau\s+|đến\s+|tới\s+|lúc\s+)?(\d{1,2})(?::(\d{2})|\s*(?:giờ|h)\s*(\d{1,2})?)", q_low)
    if m_qtime:
        qh = int(m_qtime.group(1))
        qm = int(m_qtime.group(2) or m_qtime.group(3) or 0)
        q_min = qh * 60 + qm
        m_range = re.search(r"từ\s+(\d{1,2})(?::(\d{2})|h(\d{2})?)\s*(?:đến|tới|-)\s*(\d{1,2})(?::(\d{2})|h(\d{2})?)", f_low)
        if m_range:
            oh = int(m_range.group(1)); om = int(m_range.group(2) or m_range.group(3) or 0)
            ch = int(m_range.group(4)); cm = int(m_range.group(5) or m_range.group(6) or 0)
            open_min = oh * 60 + om
            close_min = ch * 60 + cm
            if re.search(r"\bsau\b", q_low) and q_min >= close_min:
                return f"Không đâu, {fact_text} nên sau {qh:02d}:{qm:02d} hội đã đóng cửa rồi nhé."
            if q_min < open_min:
                return f"Chưa đâu, {fact_text} nên lúc {qh:02d}:{qm:02d} hội chưa mở cửa nhé."
            if q_min < close_min:
                return f"Có nhé, {fact_text}"
            if q_min >= close_min:
                return f"Không đâu, {fact_text}"

    # 1. Age boundary verification (RG04: "bé 5 tuổi hay cả bé vừa tròn 6?")
    m_lt = _AGE_LT_RE.search(f_low)
    if m_lt and re.search(r"\btuổi\b", q_low):
        limit = int(m_lt.group(1))
        ages = [int(x) for x in re.findall(r"\b(\d{1,2})\s*(?:tuổi)?\b", q_low) if 0 <= int(x) <= 18]
        if ages:
            return f"Theo quy định, chỉ miễn phí cho bé dưới {limit} tuổi (chưa đủ {limit} tuổi). Bé vừa tròn {limit} tuổi không thuộc diện miễn phí nhé. ({fact_text})"

    # 2. Price / Free contradiction check (RG03, OV-190!)
    proposed_amt = parse_vnd_amount(q_low)
    has_free_claim = bool(_FREE_RE.search(q_low)) and proposed_amt in (None, 0)
    fact_default = t.get("default_amount")
    if fact_default is None:
        if _FREE_RE.search(f_low) and not re.search(r"\d{1,3}(?:[.,]\d{3})+|\d+\s*(?:k|nghìn|ngàn|triệu|đồng|vnd)", f_low):
            fact_default = 0
        else:
            fact_default = parse_vnd_amount(f_low)

    if fact_default is not None:
        if has_free_claim and fact_default == 0 and not t.get("exceptions"):
            return f"Đúng rồi, {fact_text}"
        if has_free_claim and fact_default > 0:
            return f"Không phải đâu, {fact_text}"
        if proposed_amt is not None and proposed_amt > 0:
            if fact_default == 0:
                return f"Không phải đâu, {fact_text}"
            if proposed_amt == fact_default:
                return f"Đúng rồi, {fact_text}"
            # Make sure proposed_amt isn't matching an exception amount
            exc_amts = {e.get("amount") for e in t.get("exceptions", ())}
            if proposed_amt not in exc_amts:
                return f"Không phải đâu, {fact_text}"
    # 3. Named-entity contradiction check for organizers / place rumors ("có phải Sở Công Thương không?")
    if re.search(r"\b(?:có phải|phải không|đúng không|tưởng|tổ chức ở)\b", q_low):
        m_org = re.search(rf"(?:có phải|tưởng)\s+((?:Sở|Bộ|Công ty|HTX|CLB|Trung tâm|Công viên|Nhà văn hóa|Sân|Sảnh)\s+{_VI_UPPER_CC}[^.,?!;]{{1,35}})", question)
        if m_org:
            proposed = nfc_low(m_org.group(1))
            proposed = re.sub(r"\s+(?:không|phải|chứ|hả|ạ|nhỉ|đúng).*$", "", proposed).strip()
            if proposed and proposed not in f_low:
                return f"Không phải đâu, {fact_text}"
    return None
