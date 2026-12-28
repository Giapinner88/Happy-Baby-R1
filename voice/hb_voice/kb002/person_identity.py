"""Persistent local Person Identity store & dialogue engine (KB002 V4 Wave 4B, pure stdlib).

Design strictly follows NGUOI-QUEN.md:
- Two registration paths share one atomic store:
  1. Admin import (one or more face vectors/images per person, stable admin_id -> idempotent re-import).
  2. Conversational opt-in ("nhớ tên mình nhé" -> remember in session + ask ONCE for face save -> confirm -> capture -> commit).
     Explicit full-consent phrasing ("Mình là An, chụp và lưu đặc trưng mặt mình để lần sau nhận ra nhé") registers directly.
- NEVER captures background video or auto-enrolls strangers.
- NEVER stores raw images inside the runtime store; only normalized embedding vectors + metadata (local file, chmod 0600).
- NEVER leaks biometric vectors, match scores, or private fields into LLM prompts, traces, or Git.
- Handles:
  * ID01: Idempotent admin import + restart + greeting.
  * ID02: Conversational opt-in + restart + recognition from different session vector.
  * ID03: Session-only intro ("Mình tên An") or "chỉ nhớ tên thôi, đừng chụp" -> NO profile written.
  * ID04: Missing name ("nhớ tên mình nhé") -> ask name -> self-correction ("An, à nhầm, Ân") -> single profile.
  * ID05: Decline / new_person / topic switch / late reply / cancel during capture -> cancel pending enrollment.
  * ID06: Third-party "ừ" or multiple faces in frame -> refuse linking/saving.
  * ID07: Blurry image / camera error / store full / write error -> keep session name, never claim "đã lưu".
  * ID08: ASR duplicate / retry after lost response -> idempotent request_id dedup (no duplicate profile/capture).
  * ID09: Stranger / duplicate names (distinct IDs) / close top-2 scores / familiar person beside stranger -> greet generically.
  * ID10: Passerby / count / math / reported greeting -> NEVER call face matcher.
  * ID11: Greeting + question with late/timed-out face match -> still answer question, greet once, no stale name leak.
  * ID12: Denying wrong recognition ("mình không phải Minh"), forgetting session name, deleting persistent profile (verified).
  * ID13: Child asking to save without guardian confirmation -> session name only, no biometric capture.
  * ID14: Face matches existing Minh while speaker claims different name -> stop duplicate creation, flag admin review.
  * ID15: Single-sentence explicit photo+save+name consent -> direct enrollment (no redundant question).
  * ID16: "R1 còn nhận ra mình không?" -> one-shot lookup, answer directly without extra greeting or saving new sample.
"""
from __future__ import annotations

import json
import math
import os
import re
import tempfile
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable


def _nfc_low(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text or "").lower().split())


def _normalize_vec(vec: list[float]) -> list[float]:
    if not vec or not all(isinstance(x, (int, float)) and math.isfinite(x) for x in vec):
        raise ValueError("invalid embedding vector")
    norm = math.sqrt(sum(float(x) * float(x) for x in vec))
    if norm <= 1e-12:
        raise ValueError("zero-norm embedding vector")
    return [float(x) / norm for x in vec]


def _cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        return -1.0
    return sum(x * y for x, y in zip(a, b))


@dataclass
class FaceSample:
    """Simulated or local-model camera capture outcome for one frame."""
    faces: int = 1
    quality: float = 0.9
    vector: list[float] | None = None
    encoder_version: str = "sface-v1"
    speaker_confirmed_single: bool = True
    error: str | None = None  # e.g. "camera_error" | "timeout"
    face_box: tuple[float, float, float, float] | None = None
    body_persons: int = 0
    body_vector: list[float] | None = None
    body_for_face: list[float] | None = None


@dataclass
class Profile:
    person_id: str
    display_name: str
    call_name: str
    source: str  # "admin" | "self"
    status: str = "active"  # "active" | "disabled" | "deleted"
    version: int = 1
    admin_id: str | None = None
    consent_at: float | None = None
    encoder_version: str = "sface-v1"
    templates: list[dict] = field(default_factory=list)  # [{"vector": [...], "quality": float, "encoder_version": str}]
    request_ids: list[str] = field(default_factory=list)
    extra: dict = field(default_factory=dict)  # optional admin-only fields (never sent to LLM prompt)


@dataclass
class MatchResult:
    status: str  # "matched" | "unknown" | "ambiguous" | "empty" | "multi_face" | "low_quality" | "error"
    person_id: str | None = None
    display_name: str | None = None
    call_name: str | None = None
    version: int = 0
    score: float = 0.0  # INTERNAL ONLY — never put into LLM prompt/trace/logs!
    margin: float = 0.0
    source: str = "face"  # "face" | "body"


CLOCK_SET = 1_735_689_600  # 2025. Before that the clock of the robot is not set: it starts in 1970 without a battery or network


class IdentityError(Exception):
    pass


class PersonStore:
    """Atomic, persistent local JSON store for enrolled person profiles & normalized embeddings.

    Security notes:
    - File mode 0600 on POSIX.
    - Atomic temp-file + fsync + os.replace write (prevents partial writes on crash/power loss).
    - Keeps revoked/deleted request tombstone list so replaying backups never resurrects deleted profiles.
    - Zero raw images stored.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        encoder_version: str = "sface-v1",
        match_threshold: float = 0.65,
        margin_threshold: float = 0.10,
        min_quality: float = 0.50,
        max_profiles: int = 500,
        clock: Callable[[], float] = time.time,
    ):
        self.path = Path(path)
        self.encoder_version = encoder_version
        self.match_threshold = match_threshold
        self.margin_threshold = margin_threshold
        self.min_quality = min_quality
        self.max_profiles = max_profiles
        self.clock = clock
        self._lock = threading.RLock()
        self.profiles: dict[str, Profile] = {}
        self.request_to_person: dict[str, str] = {}
        self.admin_to_person: dict[str, str] = {}
        self.revoked_ids: set[str] = set()
        self.pending_admin_reviews: list[dict] = []
        self._inject_write_error = False
        self.steady = time.monotonic  # is right also while the clock of a robot without network is not
        self._met: dict[str, float] = {}  # person_id -> steady time of the last meeting since the service started
        self._read = None  # the state of the file when it was read or written here
        self.refresh()

    def _stamp(self):
        try:
            now = self.path.stat()
        except OSError:
            return None
        return now.st_mtime_ns, now.st_size, now.st_ino

    def refresh(self) -> None:
        """The admin tool writes the same file while the voice runs."""
        with self._lock:
            stamp = self._stamp()
            if stamp is not None and stamp != self._read:
                self._load()
                self._read = stamp

    def _load(self) -> None:
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.revoked_ids = set(raw.get("revoked_ids", []))
        self.request_to_person = dict(raw.get("request_to_person", {}))
        self.admin_to_person = dict(raw.get("admin_to_person", {}))
        self.pending_admin_reviews = list(raw.get("pending_admin_reviews", []))
        self.profiles = {}
        for pid, d in raw.get("profiles", {}).items():
            if pid in self.revoked_ids:
                continue
            self.profiles[pid] = Profile(
                person_id=d["person_id"],
                display_name=d["display_name"],
                call_name=d["call_name"],
                source=d["source"],
                status=d.get("status", "active"),
                version=d.get("version", 1),
                admin_id=d.get("admin_id"),
                consent_at=d.get("consent_at"),
                encoder_version=d.get("encoder_version", self.encoder_version),
                templates=list(d.get("templates", [])),
                request_ids=list(d.get("request_ids", [])),
                extra=dict(d.get("extra", {})),
            )

    def _save(self) -> None:
        if self._inject_write_error:
            raise IdentityError("store_write_failed")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": 1,
            "encoder_version": self.encoder_version,
            "revoked_ids": sorted(self.revoked_ids),
            "request_to_person": self.request_to_person,
            "admin_to_person": self.admin_to_person,
            "pending_admin_reviews": self.pending_admin_reviews,
            "profiles": {
                pid: {
                    "person_id": p.person_id,
                    "display_name": p.display_name,
                    "call_name": p.call_name,
                    "source": p.source,
                    "status": p.status,
                    "version": p.version,
                    "admin_id": p.admin_id,
                    "consent_at": p.consent_at,
                    "encoder_version": p.encoder_version,
                    "templates": p.templates,
                    "request_ids": p.request_ids,
                    "extra": p.extra,
                }
                for pid, p in self.profiles.items()
                if pid not in self.revoked_ids and p.status != "deleted"
            },
        }
        data = json.dumps(payload, ensure_ascii=False, indent=2)
        fd, tmp_name = tempfile.mkstemp(prefix=".idstore-", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            try:
                os.chmod(tmp_name, 0o600)
            except OSError:
                pass
            os.replace(tmp_name, self.path)
            self._read = self._stamp()
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def active_profiles(self) -> list[Profile]:
        with self._lock:
            return [p for p in self.profiles.values() if p.status == "active" and p.person_id not in self.revoked_ids and p.templates]

    def has_active_profiles(self) -> bool:
        self.refresh()
        return bool(self.active_profiles())

    def get(self, person_id: str) -> Profile | None:
        with self._lock:
            p = self.profiles.get(person_id)
            if p and p.person_id not in self.revoked_ids and p.status != "deleted":
                return p
            return None

    def last_met(self, person_id: str) -> tuple[float | None, float | None]:
        """What set_met() takes back."""
        p = self.get(person_id)
        return (p.extra.get("met_at") if p else None), self._met.get(person_id)

    def met(self, person_id: str) -> float | None:
        """This person is here now. Seconds since the time before, None: not known. Only the last time is kept."""
        with self._lock:
            self.refresh()
            at, steady = self.last_met(person_id)
            now, tick = self.clock(), self.steady()
            self.set_met(person_id, (now if now >= CLOCK_SET else at, tick))
            if steady is not None:
                return tick - steady
            return now - at if at is not None and now >= max(at, CLOCK_SET) else None

    def set_met(self, person_id: str, last: tuple[float | None, float | None]) -> None:
        """A disk that cannot be written costs the memory of this meeting, not the greeting."""
        with self._lock:
            p = self.get(person_id)
            if p is None:
                return
            at, steady = last
            self._met.pop(person_id, None)
            p.extra.pop("met_at", None)
            if steady is not None:
                self._met[person_id] = steady
            if at is not None:
                p.extra["met_at"] = at
            try:
                self._save()
            except (OSError, IdentityError):
                pass

    def match_sample(self, sample: FaceSample) -> MatchResult:
        """Match a single-face capture against active profiles (no Qwen, no raw image stored)."""
        if sample.error:
            return MatchResult("error")
        if sample.faces != 1 or not sample.speaker_confirmed_single:
            return MatchResult("multi_face" if sample.faces > 1 else "unknown")
        if sample.quality < self.min_quality or sample.vector is None:
            return MatchResult("low_quality")
        try:
            vec = _normalize_vec(sample.vector)
        except ValueError:
            return MatchResult("low_quality")

        self.refresh()
        actives = self.active_profiles()
        if not actives:
            return MatchResult("empty")

        scored: list[tuple[float, Profile]] = []
        for p in actives:
            if p.encoder_version != sample.encoder_version:
                continue
            best_p = -1.0
            for t in p.templates:
                if t.get("encoder_version", p.encoder_version) != sample.encoder_version:
                    continue
                best_p = max(best_p, _cosine(vec, t["vector"]))
            if best_p >= -0.99:
                scored.append((best_p, p))
        if not scored:
            return MatchResult("unknown")
        scored.sort(key=lambda r: -r[0])
        top_score, top_p = scored[0]
        second_score = scored[1][0] if len(scored) >= 2 else -1.0
        margin = top_score - second_score

        if top_score < self.match_threshold:
            return MatchResult("unknown", score=top_score, margin=margin)
        if len(scored) >= 2 and margin < self.margin_threshold:
            return MatchResult("ambiguous", score=top_score, margin=margin)
        return MatchResult(
            "matched",
            person_id=top_p.person_id,
            display_name=top_p.display_name,
            call_name=top_p.call_name,
            version=top_p.version,
            score=top_score,
            margin=margin,
        )

    def _find_near_duplicate(self, vec: list[float], encoder_version: str) -> Profile | None:
        best_s, best_p = -1.0, None
        for p in self.active_profiles():
            if p.encoder_version != encoder_version:
                continue
            for t in p.templates:
                s = _cosine(vec, t["vector"])
                if s > best_s:
                    best_s, best_p = s, p
        return best_p if best_s >= self.match_threshold else None

    def import_admin(
        self,
        *,
        admin_id: str,
        display_name: str,
        call_name: str | None = None,
        samples: list[FaceSample],
        extra: dict | None = None,
        consistency_min: float | None = None,
    ) -> dict:
        """Idempotent admin registration from one or more validated face samples."""
        if not admin_id or not display_name.strip():
            return {"status": "rejected", "reason": "missing_admin_id_or_name"}
        valid_vecs: list[dict] = []
        for s in samples:
            if s.error or s.faces != 1 or s.quality < self.min_quality or s.vector is None:
                return {"status": "rejected", "reason": "invalid_sample"}
            vec = _normalize_vec(s.vector)
            valid_vecs.append({"vector": vec, "quality": s.quality, "encoder_version": s.encoder_version})
        if not valid_vecs:
            return {"status": "rejected", "reason": "no_samples"}
        # All photos must show one person. They are compared with the photo closest to the others, because a turned face
        # can match the front view well and still be far from a face turned the other way.
        consistency_min = self.match_threshold if consistency_min is None else consistency_min
        vectors = [v["vector"] for v in valid_vecs]
        if max(min(_cosine(one, other) for other in vectors) for one in vectors) < consistency_min:
            return {"status": "rejected", "reason": "inconsistent_samples"}

        with self._lock:
            self.refresh()
            # Idempotent re-import by admin_id (ID01!)
            if admin_id in self.admin_to_person:
                pid = self.admin_to_person[admin_id]
                existing = self.profiles.get(pid)
                if existing and existing.status != "deleted" and pid not in self.revoked_ids:
                    return {"status": "unchanged", "person_id": pid, "version": existing.version}

            # Face near-duplicate with different name -> stop and queue admin review (ID14!)
            dup = self._find_near_duplicate(valid_vecs[0]["vector"], valid_vecs[0]["encoder_version"])
            if dup is not None and _nfc_low(dup.display_name) != _nfc_low(display_name):
                self.pending_admin_reviews.append({
                    "reason": "face_near_duplicate_different_name",
                    "existing_person_id": dup.person_id,
                    "admin_id": admin_id,
                    "at": self.clock(),
                })
                self._save()
                return {"status": "conflict_review", "existing_person_id": dup.person_id}

            if len(self.active_profiles()) >= self.max_profiles:
                return {"status": "rejected", "reason": "store_full"}

            pid = "p-" + uuid.uuid4().hex[:12]
            prof = Profile(
                person_id=pid,
                display_name=display_name.strip(),
                call_name=(call_name or display_name).strip(),
                source="admin",
                status="active",
                version=1,
                admin_id=admin_id,
                consent_at=self.clock(),
                encoder_version=valid_vecs[0]["encoder_version"],
                templates=valid_vecs,
                extra=dict(extra or {}),
            )
            self.profiles[pid] = prof
            self.admin_to_person[admin_id] = pid
            try:
                self._save()
            except Exception as err:
                self.profiles.pop(pid, None)
                self.admin_to_person.pop(admin_id, None)
                return {"status": "error", "reason": str(err)}
            return {"status": "created", "person_id": pid, "version": prof.version}

    def enroll_self(
        self,
        *,
        request_id: str,
        display_name: str,
        call_name: str | None = None,
        sample: FaceSample,
    ) -> dict:
        """Atomic conversational self-enrollment with request_id dedup and duplicate-face check."""
        if not request_id or not display_name.strip():
            return {"status": "rejected", "reason": "missing_fields"}
        if sample.error:
            return {"status": "error", "reason": sample.error}
        if sample.faces != 1 or not sample.speaker_confirmed_single:
            return {"status": "rejected", "reason": "multi_face_or_unconfirmed_speaker"}
        if sample.quality < self.min_quality or sample.vector is None:
            return {"status": "rejected", "reason": "low_quality"}
        vec = _normalize_vec(sample.vector)

        with self._lock:
            self.refresh()
            # Idempotent retry dedup (ID08!)
            if request_id in self.request_to_person:
                pid = self.request_to_person[request_id]
                existing = self.profiles.get(pid)
                if existing and pid not in self.revoked_ids and existing.status != "deleted":
                    return {"status": "duplicate_request", "person_id": pid, "version": existing.version}

            # Existing face check (ID14: never overwrite or create duplicate from claimed different name!)
            dup = self._find_near_duplicate(vec, sample.encoder_version)
            if dup is not None:
                if _nfc_low(dup.display_name) != _nfc_low(display_name):
                    self.pending_admin_reviews.append({
                        "reason": "self_enroll_matches_existing_different_name",
                        "existing_person_id": dup.person_id,
                        "request_id": request_id,
                        "at": self.clock(),
                    })
                    self._save()
                    return {"status": "conflict_review", "existing_person_id": dup.person_id}
                return {"status": "already_enrolled", "person_id": dup.person_id, "version": dup.version}

            if len(self.active_profiles()) >= self.max_profiles:
                return {"status": "error", "reason": "store_full"}

            pid = "p-" + uuid.uuid4().hex[:12]
            prof = Profile(
                person_id=pid,
                display_name=display_name.strip(),
                call_name=(call_name or display_name).strip(),
                source="self",
                status="active",
                version=1,
                consent_at=self.clock(),
                encoder_version=sample.encoder_version,
                templates=[{"vector": vec, "quality": sample.quality, "encoder_version": sample.encoder_version}],
                request_ids=[request_id],
            )
            self.profiles[pid] = prof
            self.request_to_person[request_id] = pid
            try:
                self._save()
            except Exception as err:
                self.profiles.pop(pid, None)
                self.request_to_person.pop(request_id, None)
                return {"status": "error", "reason": str(err)}
            return {"status": "created", "person_id": pid, "version": prof.version}

    def update_profile(self, person_id: str, *, display_name: str | None = None, call_name: str | None = None) -> dict:
        with self._lock:
            p = self.get(person_id)
            if p is None:
                return {"status": "not_found"}
            if display_name:
                p.display_name = display_name.strip()
            if call_name:
                p.call_name = call_name.strip()
            p.version += 1
            self._save()
            return {"status": "updated", "person_id": person_id, "version": p.version}

    def disable_profile(self, person_id: str) -> dict:
        with self._lock:
            p = self.get(person_id)
            if p is None:
                return {"status": "not_found"}
            p.status = "disabled"
            p.version += 1
            self._save()
            return {"status": "disabled", "person_id": person_id}

    def delete_profile(self, person_id: str, *, verified: bool = False) -> dict:
        """Delete profile and templates permanently; record tombstone so backups cannot resurrect it."""
        if not verified:
            return {"status": "verification_required"}
        with self._lock:
            self.refresh()
            p = self.profiles.pop(person_id, None)
            self.revoked_ids.add(person_id)
            if p is not None:
                if p.admin_id:
                    self.admin_to_person.pop(p.admin_id, None)
                for rid in p.request_ids:
                    self.request_to_person.pop(rid, None)
            self._save()
            return {"status": "deleted", "person_id": person_id}


# ---- Conversational Intent Detectors (pure stdlib, run on ORIGINAL text before reduction) ----

_FULL_CONSENT_RE = re.compile(
    r"\b(?:chụp|lưu).*\b(?:khuôn mặt|đặc trưng mặt|mặt\s+(?:mình|em|con|tôi|anh|chị))\b.*\b(?:lần sau|nhận ra)\b",
    re.I,
)
_SELF = r"(?:mình|tôi|tớ|tui|em|con|cháu|anh|chị|chú|cô|bác|ông|bà)"
# "Nhớ mặt mình nhé", but not "con nhớ bà quá", "nhớ tên cô ấy" or "nhớ tên bạn".
_REMEMBER_REQ_RE = re.compile(
    rf"\b(?:nhớ|lưu)\s+(?:lấy\s+)?(?:(?:tên|mặt|khuôn mặt)(?:\s+(?:của\s+)?{_SELF}\b(?!\s+(?:ấy|đó|kia|này|trai|gái))|\s+(?:nhé|nha|đi)\b|\W*$)"
    rf"|{_SELF}\s+(?:nhé|nha|nhá|đi|với|giúp|để)\b)",
    re.I,
)
# "Bạn có nhớ tên mình không?" asks, and "mình không nhớ tên" tells.
_REMEMBER_ASKED_RE = re.compile(r"\b(?:có|còn|không|chưa|chẳng|chả|đã)\s+(?:\w+\s+)?nhớ\b|\bnhớ\b.*\b(?:không|chưa|chứ)(?:\s+(?:ạ|nhỉ|vậy|thế|hả|bạn|r1))*\W*$", re.I)
_SESSION_ONLY_RE = re.compile(
    r"\b(?:đừng chụp|không chụp|chỉ nhớ tên|nhớ tên .* thôi|đừng lưu mặt|không lưu mặt|trong phiên này thôi)\b",
    re.I,
)
_THIRD_PARTY_RE = re.compile(
    r"\b(?:đây là bạn|nhớ mặt bạn ấy|nhớ mặt bạn đó|nhớ bạn ấy|nhớ hộ bạn)\b",
    re.I,
)
_CHECK_REC_RE = re.compile(
    rf"\b(?:nhận ra|nhớ mặt|nhớ|biết)\s+{_SELF}\s+(?:là ai\s+)?(?:không|hông|chưa|chứ|à|hả|sao|nhỉ)\b"
    rf"|\bquên(?:\s+mặt)?\s+{_SELF}\s+(?:rồi\s+)?(?:à|hả|không|hông|sao|nhỉ)\b",
    re.I,
)
# "Bạn có nhận ra ai không?", "nhìn xem ai đây", "đố em biết anh là ai": the one in front is meant. Not somebody in a picture or in the room,
# and "em là ai?" asks the robot about itself.
_WHO_AM_I_RE = re.compile(
    rf"^(?:(?:này|nè|ê|ơ|ủa|thế|vậy|r1|robot|bạn|em|cháu|con|ơi|đố|có|còn|thử|nhìn|xem|đoán|nào)[\s,]+)*"
    rf"(?:(?:nhận\s+ra|biết)\s+(?:đây\s+là\s+)?ai(?:\s+(?:đây|đang\s+đứng\s+đây|đứng\s+đây|(?:đang\s+)?(?:đứng\s+)?trước\s+mặt))?\s+(?:không|hông|chưa)"
    rf"|ai\s+đây|biết\s+{_SELF}\s+là\s+ai|(?:mình|tôi|tớ|tui|anh|chị|chú|cô|bác|ông|bà)\s+là\s+ai)"
    rf"(?:\s+(?:nào|nè|nhỉ|vậy|thế|đây|không|hả|r1|bạn|em|ạ))*[\s?!.]*$",
    re.I,
)
_DENY_IDENTITY_RE = re.compile(
    r"\b(?i:mình|tôi|em|con|cháu|anh|chị)\s+(?i:không\s+phải)(?:\s+(?i:là))?\s+([ABCDEFGHIJKLMNOPQRSTUVWXYZÀÁÂÃÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖØÙÚÛÜÝÞĀĂĄĆĈĊČĎĐĒĔĖĘĚĜĞĠĢĤĦĨĪĬĮİĲĴĶĹĻĽĿŁŃŅŇŊŌŎŐŒŔŖŘŚŜŞŠŢŤŦŨŪŬŮŰŲŴŶŸŹŻŽƁƂƄƆƇƉƊƋƎƏƐƑƓƔƖƗƘƜƝƟƠƢƤƦƧƩƬƮƯƱƲƳƵƷƸƼǄǇǊǍǏǑǓǕǗǙǛǞǠǢǤǦǨǪǬǮǱǴǶǷǸǺǼǾȀȂȄȆȈȊȌȎȐȒȔȖȘȚȜȞȠȢȤȦȨȪȬȮȰȲȺȻȽȾɁɃɄɅɆɈɊɌɎͰͲͶͿΆΈΉΊΌΎΏΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩΪΫϏϒϓϔϘϚϜϞϠϢϤϦϨϪϬϮϴϷϹϺϽϾϿЀЁЂЃЄЅІЇЈЉЊЋЌЍЎЏАБВГДЕЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯѠѢѤѦѨѪѬѮѰѲѴѶѸѺѼѾҀҊҌҎҐҒҔҖҘҚҜҞҠҢҤҦҨҪҬҮҰҲҴҶҸҺҼҾӀӁӃӅӇӉӋӍӐӒӔӖӘӚӜӞӠӢӤӦӨӪӬӮӰӲӴӶӸӺӼӾԀԂԄԆԈԊԌԎԐԒԔԖԘԚԜԞԠԢԤԦԨԪԬԮԱԲԳԴԵԶԷԸԹԺԻԼԽԾԿՀՁՂՃՄՅՆՇՈՉՊՋՌՍՎՏՐՑՒՓՔՕՖႠႡႢႣႤႥႦႧႨႩႪႫႬႭႮႯႰႱႲႳႴႵႶႷႸႹႺႻႼႽႾႿჀჁჂჃჄჅჇჍᎠᎡᎢᎣᎤᎥᎦᎧᎨᎩᎪᎫᎬᎭᎮᎯᎰᎱᎲᎳᎴᎵᎶᎷᎸᎹᎺᎻᎼᎽᎾᎿᏀᏁᏂᏃᏄᏅᏆᏇᏈᏉᏊᏋᏌᏍᏎᏏᏐᏑᏒᏓᏔᏕᏖᏗᏘᏙᏚᏛᏜᏝᏞᏟᏠᏡᏢᏣᏤᏥᏦᏧᏨᏩᏪᏫᏬᏭᏮᏯᏰᏱᏲᏳᏴᏵᲐᲑᲒᲓᲔᲕᲖᲗᲘᲙᲚᲛᲜᲝᲞᲟᲠᲡᲢᲣᲤᲥᲦᲧᲨᲩᲪᲫᲬᲭᲮᲯᲰᲱᲲᲳᲴᲵᲶᲷᲸᲹᲺᲽᲾᲿḀḂḄḆḈḊḌḎḐḒḔḖḘḚḜḞḠḢḤḦḨḪḬḮḰḲḴḶḸḺḼḾṀṂṄṆṈṊṌṎṐṒṔṖṘṚṜṞṠṢṤṦṨṪṬṮṰṲṴṶṸṺṼṾẀẂẄẆẈẊẌẎẐẒẔẞẠẢẤẦẨẪẬẮẰẲẴẶẸẺẼẾỀỂỄỆỈỊỌỎỐỒỔỖỘỚỜỞỠỢỤỦỨỪỬỮỰỲỴỶỸ][^\s,?.!]+(?:\s+[ABCDEFGHIJKLMNOPQRSTUVWXYZÀÁÂÃÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖØÙÚÛÜÝÞĀĂĄĆĈĊČĎĐĒĔĖĘĚĜĞĠĢĤĦĨĪĬĮİĲĴĶĹĻĽĿŁŃŅŇŊŌŎŐŒŔŖŘŚŜŞŠŢŤŦŨŪŬŮŰŲŴŶŸŹŻŽƁƂƄƆƇƉƊƋƎƏƐƑƓƔƖƗƘƜƝƟƠƢƤƦƧƩƬƮƯƱƲƳƵƷƸƼǄǇǊǍǏǑǓǕǗǙǛǞǠǢǤǦǨǪǬǮǱǴǶǷǸǺǼǾȀȂȄȆȈȊȌȎȐȒȔȖȘȚȜȞȠȢȤȦȨȪȬȮȰȲȺȻȽȾɁɃɄɅɆɈɊɌɎͰͲͶͿΆΈΉΊΌΎΏΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩΪΫϏϒϓϔϘϚϜϞϠϢϤϦϨϪϬϮϴϷϹϺϽϾϿЀЁЂЃЄЅІЇЈЉЊЋЌЍЎЏАБВГДЕЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯѠѢѤѦѨѪѬѮѰѲѴѶѸѺѼѾҀҊҌҎҐҒҔҖҘҚҜҞҠҢҤҦҨҪҬҮҰҲҴҶҸҺҼҾӀӁӃӅӇӉӋӍӐӒӔӖӘӚӜӞӠӢӤӦӨӪӬӮӰӲӴӶӸӺӼӾԀԂԄԆԈԊԌԎԐԒԔԖԘԚԜԞԠԢԤԦԨԪԬԮԱԲԳԴԵԶԷԸԹԺԻԼԽԾԿՀՁՂՃՄՅՆՇՈՉՊՋՌՍՎՏՐՑՒՓՔՕՖႠႡႢႣႤႥႦႧႨႩႪႫႬႭႮႯႰႱႲႳႴႵႶႷႸႹႺႻႼႽႾႿჀჁჂჃჄჅჇჍᎠᎡᎢᎣᎤᎥᎦᎧᎨᎩᎪᎫᎬᎭᎮᎯᎰᎱᎲᎳᎴᎵᎶᎷᎸᎹᎺᎻᎼᎽᎾᎿᏀᏁᏂᏃᏄᏅᏆᏇᏈᏉᏊᏋᏌᏍᏎᏏᏐᏑᏒᏓᏔᏕᏖᏗᏘᏙᏚᏛᏜᏝᏞᏟᏠᏡᏢᏣᏤᏥᏦᏧᏨᏩᏪᏫᏬᏭᏮᏯᏰᏱᏲᏳᏴᏵᲐᲑᲒᲓᲔᲕᲖᲗᲘᲙᲚᲛᲜᲝᲞᲟᲠᲡᲢᲣᲤᲥᲦᲧᲨᲩᲪᲫᲬᲭᲮᲯᲰᲱᲲᲳᲴᲵᲶᲷᲸᲹᲺᲽᲾᲿḀḂḄḆḈḊḌḎḐḒḔḖḘḚḜḞḠḢḤḦḨḪḬḮḰḲḴḶḸḺḼḾṀṂṄṆṈṊṌṎṐṒṔṖṘṚṜṞṠṢṤṦṨṪṬṮṰṲṴṶṸṺṼṾẀẂẄẆẈẊẌẎẐẒẔẞẠẢẤẦẨẪẬẮẰẲẴẶẸẺẼẾỀỂỄỆỈỊỌỎỐỒỔỖỘỚỜỞỠỢỤỦỨỪỬỮỰỲỴỶỸ][^\s,?.!]+){0,2})",
)
_DELETE_PROFILE_RE = re.compile(
    r"\b(?:xóa|xoá)\s+(?:hồ sơ|dữ liệu)\s+(?:nhận diện|khuôn mặt)\b",
    re.I,
)
_CONFIRM_YES_RE = re.compile(
    r"^(?:ừ|ừm|ừa|ok|okay|được|đồng ý|vâng|dạ|chụp đi|lưu đi|có|được luôn|làm đi)(?:[,\s]+(?:ừ|ừm|ok|nhé|nha|bạn|đi|được|đồng ý|vâng|dạ|em|con|r1|ạ))*[.!]*$",
    re.I,
)
_CONFIRM_NO_RE = re.compile(
    r"^(?:không|thôi|đừng|chưa|khỏi|hủy|không cần|đừng chụp|không muốn)(?:\s+(?:nhé|nha|đâu|ạ|cảm ơn|bạn|được))*[.!]*$",
    re.I,
)
_CHILD_SELF_RE = re.compile(
    r"^(?:chào\s+\w+[ ,]+)?(?:con|bé|cháu)\s+(?:tên|là)\b|\bnhớ tên (?:con|bé|cháu)\b|\b(?:con|cháu) mới \d+ tuổi\b",
    re.I,
)
_NAME_EXTRACT_RE = re.compile(
    r"(?:(?i:mình|tôi|em|con|cháu|anh|chị|chú|cô|bác|ông|bà)\s+(?i:là|tên(?:\s+là)?)|(?i:gọi\s+(?:mình|em|con|tôi)\s+là))\s+(?:(?i:anh|chị|chú|cô|bác|ông|bà)\s+)?([ABCDEFGHIJKLMNOPQRSTUVWXYZÀÁÂÃÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖØÙÚÛÜÝÞĀĂĄĆĈĊČĎĐĒĔĖĘĚĜĞĠĢĤĦĨĪĬĮİĲĴĶĹĻĽĿŁŃŅŇŊŌŎŐŒŔŖŘŚŜŞŠŢŤŦŨŪŬŮŰŲŴŶŸŹŻŽƁƂƄƆƇƉƊƋƎƏƐƑƓƔƖƗƘƜƝƟƠƢƤƦƧƩƬƮƯƱƲƳƵƷƸƼǄǇǊǍǏǑǓǕǗǙǛǞǠǢǤǦǨǪǬǮǱǴǶǷǸǺǼǾȀȂȄȆȈȊȌȎȐȒȔȖȘȚȜȞȠȢȤȦȨȪȬȮȰȲȺȻȽȾɁɃɄɅɆɈɊɌɎͰͲͶͿΆΈΉΊΌΎΏΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩΪΫϏϒϓϔϘϚϜϞϠϢϤϦϨϪϬϮϴϷϹϺϽϾϿЀЁЂЃЄЅІЇЈЉЊЋЌЍЎЏАБВГДЕЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯѠѢѤѦѨѪѬѮѰѲѴѶѸѺѼѾҀҊҌҎҐҒҔҖҘҚҜҞҠҢҤҦҨҪҬҮҰҲҴҶҸҺҼҾӀӁӃӅӇӉӋӍӐӒӔӖӘӚӜӞӠӢӤӦӨӪӬӮӰӲӴӶӸӺӼӾԀԂԄԆԈԊԌԎԐԒԔԖԘԚԜԞԠԢԤԦԨԪԬԮԱԲԳԴԵԶԷԸԹԺԻԼԽԾԿՀՁՂՃՄՅՆՇՈՉՊՋՌՍՎՏՐՑՒՓՔՕՖႠႡႢႣႤႥႦႧႨႩႪႫႬႭႮႯႰႱႲႳႴႵႶႷႸႹႺႻႼႽႾႿჀჁჂჃჄჅჇჍᎠᎡᎢᎣᎤᎥᎦᎧᎨᎩᎪᎫᎬᎭᎮᎯᎰᎱᎲᎳᎴᎵᎶᎷᎸᎹᎺᎻᎼᎽᎾᎿᏀᏁᏂᏃᏄᏅᏆᏇᏈᏉᏊᏋᏌᏍᏎᏏᏐᏑᏒᏓᏔᏕᏖᏗᏘᏙᏚᏛᏜᏝᏞᏟᏠᏡᏢᏣᏤᏥᏦᏧᏨᏩᏪᏫᏬᏭᏮᏯᏰᏱᏲᏳᏴᏵᲐᲑᲒᲓᲔᲕᲖᲗᲘᲙᲚᲛᲜᲝᲞᲟᲠᲡᲢᲣᲤᲥᲦᲧᲨᲩᲪᲫᲬᲭᲮᲯᲰᲱᲲᲳᲴᲵᲶᲷᲸᲹᲺᲽᲾᲿḀḂḄḆḈḊḌḎḐḒḔḖḘḚḜḞḠḢḤḦḨḪḬḮḰḲḴḶḸḺḼḾṀṂṄṆṈṊṌṎṐṒṔṖṘṚṜṞṠṢṤṦṨṪṬṮṰṲṴṶṸṺṼṾẀẂẄẆẈẊẌẎẐẒẔẞẠẢẤẦẨẪẬẮẰẲẴẶẸẺẼẾỀỂỄỆỈỊỌỎỐỒỔỖỘỚỜỞỠỢỤỦỨỪỬỮỰỲỴỶỸ][^\s,?.!]+(?:\s+[ABCDEFGHIJKLMNOPQRSTUVWXYZÀÁÂÃÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖØÙÚÛÜÝÞĀĂĄĆĈĊČĎĐĒĔĖĘĚĜĞĠĢĤĦĨĪĬĮİĲĴĶĹĻĽĿŁŃŅŇŊŌŎŐŒŔŖŘŚŜŞŠŢŤŦŨŪŬŮŰŲŴŶŸŹŻŽƁƂƄƆƇƉƊƋƎƏƐƑƓƔƖƗƘƜƝƟƠƢƤƦƧƩƬƮƯƱƲƳƵƷƸƼǄǇǊǍǏǑǓǕǗǙǛǞǠǢǤǦǨǪǬǮǱǴǶǷǸǺǼǾȀȂȄȆȈȊȌȎȐȒȔȖȘȚȜȞȠȢȤȦȨȪȬȮȰȲȺȻȽȾɁɃɄɅɆɈɊɌɎͰͲͶͿΆΈΉΊΌΎΏΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩΪΫϏϒϓϔϘϚϜϞϠϢϤϦϨϪϬϮϴϷϹϺϽϾϿЀЁЂЃЄЅІЇЈЉЊЋЌЍЎЏАБВГДЕЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯѠѢѤѦѨѪѬѮѰѲѴѶѸѺѼѾҀҊҌҎҐҒҔҖҘҚҜҞҠҢҤҦҨҪҬҮҰҲҴҶҸҺҼҾӀӁӃӅӇӉӋӍӐӒӔӖӘӚӜӞӠӢӤӦӨӪӬӮӰӲӴӶӸӺӼӾԀԂԄԆԈԊԌԎԐԒԔԖԘԚԜԞԠԢԤԦԨԪԬԮԱԲԳԴԵԶԷԸԹԺԻԼԽԾԿՀՁՂՃՄՅՆՇՈՉՊՋՌՍՎՏՐՑՒՓՔՕՖႠႡႢႣႤႥႦႧႨႩႪႫႬႭႮႯႰႱႲႳႴႵႶႷႸႹႺႻႼႽႾႿჀჁჂჃჄჅჇჍᎠᎡᎢᎣᎤᎥᎦᎧᎨᎩᎪᎫᎬᎭᎮᎯᎰᎱᎲᎳᎴᎵᎶᎷᎸᎹᎺᎻᎼᎽᎾᎿᏀᏁᏂᏃᏄᏅᏆᏇᏈᏉᏊᏋᏌᏍᏎᏏᏐᏑᏒᏓᏔᏕᏖᏗᏘᏙᏚᏛᏜᏝᏞᏟᏠᏡᏢᏣᏤᏥᏦᏧᏨᏩᏪᏫᏬᏭᏮᏯᏰᏱᏲᏳᏴᏵᲐᲑᲒᲓᲔᲕᲖᲗᲘᲙᲚᲛᲜᲝᲞᲟᲠᲡᲢᲣᲤᲥᲦᲧᲨᲩᲪᲫᲬᲭᲮᲯᲰᲱᲲᲳᲴᲵᲶᲷᲸᲹᲺᲽᲾᲿḀḂḄḆḈḊḌḎḐḒḔḖḘḚḜḞḠḢḤḦḨḪḬḮḰḲḴḶḸḺḼḾṀṂṄṆṈṊṌṎṐṒṔṖṘṚṜṞṠṢṤṦṨṪṬṮṰṲṴṶṸṺṼṾẀẂẄẆẈẊẌẎẐẒẔẞẠẢẤẦẨẪẬẮẰẲẴẶẸẺẼẾỀỂỄỆỈỊỌỎỐỒỔỖỘỚỜỞỠỢỤỦỨỪỬỮỰỲỴỶỸ][^\s,?.!]+){0,2})"
)
_SLIP_NAME_RE = re.compile(
    r"(?i:à\s+nhầm|à\s+không|à\s+lộn|nhầm\s+rồi|lộn\s+rồi|sửa\s+lại)\s*[, ]*(?:(?i:mình|em|con|tôi)\s+(?i:tên|là)\s+)?([ABCDEFGHIJKLMNOPQRSTUVWXYZÀÁÂÃÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖØÙÚÛÜÝÞĀĂĄĆĈĊČĎĐĒĔĖĘĚĜĞĠĢĤĦĨĪĬĮİĲĴĶĹĻĽĿŁŃŅŇŊŌŎŐŒŔŖŘŚŜŞŠŢŤŦŨŪŬŮŰŲŴŶŸŹŻŽƁƂƄƆƇƉƊƋƎƏƐƑƓƔƖƗƘƜƝƟƠƢƤƦƧƩƬƮƯƱƲƳƵƷƸƼǄǇǊǍǏǑǓǕǗǙǛǞǠǢǤǦǨǪǬǮǱǴǶǷǸǺǼǾȀȂȄȆȈȊȌȎȐȒȔȖȘȚȜȞȠȢȤȦȨȪȬȮȰȲȺȻȽȾɁɃɄɅɆɈɊɌɎͰͲͶͿΆΈΉΊΌΎΏΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩΪΫϏϒϓϔϘϚϜϞϠϢϤϦϨϪϬϮϴϷϹϺϽϾϿЀЁЂЃЄЅІЇЈЉЊЋЌЍЎЏАБВГДЕЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯѠѢѤѦѨѪѬѮѰѲѴѶѸѺѼѾҀҊҌҎҐҒҔҖҘҚҜҞҠҢҤҦҨҪҬҮҰҲҴҶҸҺҼҾӀӁӃӅӇӉӋӍӐӒӔӖӘӚӜӞӠӢӤӦӨӪӬӮӰӲӴӶӸӺӼӾԀԂԄԆԈԊԌԎԐԒԔԖԘԚԜԞԠԢԤԦԨԪԬԮԱԲԳԴԵԶԷԸԹԺԻԼԽԾԿՀՁՂՃՄՅՆՇՈՉՊՋՌՍՎՏՐՑՒՓՔՕՖႠႡႢႣႤႥႦႧႨႩႪႫႬႭႮႯႰႱႲႳႴႵႶႷႸႹႺႻႼႽႾႿჀჁჂჃჄჅჇჍᎠᎡᎢᎣᎤᎥᎦᎧᎨᎩᎪᎫᎬᎭᎮᎯᎰᎱᎲᎳᎴᎵᎶᎷᎸᎹᎺᎻᎼᎽᎾᎿᏀᏁᏂᏃᏄᏅᏆᏇᏈᏉᏊᏋᏌᏍᏎᏏᏐᏑᏒᏓᏔᏕᏖᏗᏘᏙᏚᏛᏜᏝᏞᏟᏠᏡᏢᏣᏤᏥᏦᏧᏨᏩᏪᏫᏬᏭᏮᏯᏰᏱᏲᏳᏴᏵᲐᲑᲒᲓᲔᲕᲖᲗᲘᲙᲚᲛᲜᲝᲞᲟᲠᲡᲢᲣᲤᲥᲦᲧᲨᲩᲪᲫᲬᲭᲮᲯᲰᲱᲲᲳᲴᲵᲶᲷᲸᲹᲺᲽᲾᲿḀḂḄḆḈḊḌḎḐḒḔḖḘḚḜḞḠḢḤḦḨḪḬḮḰḲḴḶḸḺḼḾṀṂṄṆṈṊṌṎṐṒṔṖṘṚṜṞṠṢṤṦṨṪṬṮṰṲṴṶṸṺṼṾẀẂẄẆẈẊẌẎẐẒẔẞẠẢẤẦẨẪẬẮẰẲẴẶẸẺẼẾỀỂỄỆỈỊỌỎỐỒỔỖỘỚỜỞỠỢỤỦỨỪỬỮỰỲỴỶỸ][^\s,?.!]+(?:\s+[ABCDEFGHIJKLMNOPQRSTUVWXYZÀÁÂÃÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖØÙÚÛÜÝÞĀĂĄĆĈĊČĎĐĒĔĖĘĚĜĞĠĢĤĦĨĪĬĮİĲĴĶĹĻĽĿŁŃŅŇŊŌŎŐŒŔŖŘŚŜŞŠŢŤŦŨŪŬŮŰŲŴŶŸŹŻŽƁƂƄƆƇƉƊƋƎƏƐƑƓƔƖƗƘƜƝƟƠƢƤƦƧƩƬƮƯƱƲƳƵƷƸƼǄǇǊǍǏǑǓǕǗǙǛǞǠǢǤǦǨǪǬǮǱǴǶǷǸǺǼǾȀȂȄȆȈȊȌȎȐȒȔȖȘȚȜȞȠȢȤȦȨȪȬȮȰȲȺȻȽȾɁɃɄɅɆɈɊɌɎͰͲͶͿΆΈΉΊΌΎΏΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩΪΫϏϒϓϔϘϚϜϞϠϢϤϦϨϪϬϮϴϷϹϺϽϾϿЀЁЂЃЄЅІЇЈЉЊЋЌЍЎЏАБВГДЕЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯѠѢѤѦѨѪѬѮѰѲѴѶѸѺѼѾҀҊҌҎҐҒҔҖҘҚҜҞҠҢҤҦҨҪҬҮҰҲҴҶҸҺҼҾӀӁӃӅӇӉӋӍӐӒӔӖӘӚӜӞӠӢӤӦӨӪӬӮӰӲӴӶӸӺӼӾԀԂԄԆԈԊԌԎԐԒԔԖԘԚԜԞԠԢԤԦԨԪԬԮԱԲԳԴԵԶԷԸԹԺԻԼԽԾԿՀՁՂՃՄՅՆՇՈՉՊՋՌՍՎՏՐՑՒՓՔՕՖႠႡႢႣႤႥႦႧႨႩႪႫႬႭႮႯႰႱႲႳႴႵႶႷႸႹႺႻႼႽႾႿჀჁჂჃჄჅჇჍᎠᎡᎢᎣᎤᎥᎦᎧᎨᎩᎪᎫᎬᎭᎮᎯᎰᎱᎲᎳᎴᎵᎶᎷᎸᎹᎺᎻᎼᎽᎾᎿᏀᏁᏂᏃᏄᏅᏆᏇᏈᏉᏊᏋᏌᏍᏎᏏᏐᏑᏒᏓᏔᏕᏖᏗᏘᏙᏚᏛᏜᏝᏞᏟᏠᏡᏢᏣᏤᏥᏦᏧᏨᏩᏪᏫᏬᏭᏮᏯᏰᏱᏲᏳᏴᏵᲐᲑᲒᲓᲔᲕᲖᲗᲘᲙᲚᲛᲜᲝᲞᲟᲠᲡᲢᲣᲤᲥᲦᲧᲨᲩᲪᲫᲬᲭᲮᲯᲰᲱᲲᲳᲴᲵᲶᲷᲸᲹᲺᲽᲾᲿḀḂḄḆḈḊḌḎḐḒḔḖḘḚḜḞḠḢḤḦḨḪḬḮḰḲḴḶḸḺḼḾṀṂṄṆṈṊṌṎṐṒṔṖṘṚṜṞṠṢṤṦṨṪṬṮṰṲṴṶṸṺṼṾẀẂẄẆẈẊẌẎẐẒẔẞẠẢẤẦẨẪẬẮẰẲẴẶẸẺẼẾỀỂỄỆỈỊỌỎỐỒỔỖỘỚỜỞỠỢỤỦỨỪỬỮỰỲỴỶỸ][^\s,?.!]+){0,2})"
)


def classify_identity_intent(text: str) -> tuple[str | None, dict]:
    """Inspect ORIGINAL utterance text before reduction. Returns (intent, info)."""
    q = (text or "").strip()
    low = _nfc_low(q)
    if not low:
        return None, {}
    if _DELETE_PROFILE_RE.search(low):
        return "delete_profile", {}
    if m_deny := _DENY_IDENTITY_RE.search(q):
        return "deny_identity", {"wrong_name": m_deny.group(1).strip()}
    if (_CHECK_REC_RE.search(low) or _WHO_AM_I_RE.search(low)):
        return "check_recognition", {}
    if _THIRD_PARTY_RE.search(low):
        return "third_party_request", {}
    if re.search(r"\bđừng quên\b", low):
        return None, {}
    m_name = _SLIP_NAME_RE.search(q) or _NAME_EXTRACT_RE.search(q)
    name = m_name.group(1).strip() if m_name else None
    is_child = bool(_CHILD_SELF_RE.search(q))
    if name:
        name = re.sub(r"\s+(?:nhé|nha|ạ|nè|đi|chụp|lưu|nhớ|và|à).*$", "", name, flags=re.I).strip(" ,.!?")
    if _SESSION_ONLY_RE.search(low):
        return "session_only", {"name": name, "is_child": is_child}
    if _FULL_CONSENT_RE.search(low):
        return "direct_enroll", {"name": name, "is_child": is_child}
    if _REMEMBER_REQ_RE.search(low) and not _REMEMBER_ASKED_RE.search(low):
        return "request_enroll", {"name": name, "is_child": is_child}
    if name:
        return None, {"name": name, "is_child": is_child}
    return None, {}


# What may be said to "bạn là Nam nhỉ, cho mình nhìn mặt để lần sau nhận ra nha?", in whatever words.
_FINE = re.compile(r"\b(?:không|chẳng|hông) (?:sao|vấn đề|thành vấn đề|có gì|ngại|phiền)\b(?: (?:gì|đâu|cả))*|\bsao (?:lại )?không\b|\bđược không\b")
_AGREES = re.compile(r"\b(?:ừ|ừm|ừa|ờ|uh|um|ok|oke|okay|okê|ô kê|yes|được|đồng ý|nhất trí|vâng|dạ|có|đúng|chuẩn|chính xác|phải|tất nhiên|đương nhiên|dĩ nhiên|"
                     r"thoải mái|tự nhiên|chịu|sẵn sàng|triển|rồi|nhìn đi|nhìn nè|chụp đi|lưu đi|làm đi|nhớ (?:đi|nha|nhé)|đây nè|không sao)\b")
_REFUSES = re.compile(r"\b(?:không|hông|khum|đừng|thôi|chưa|khỏi|chẳng|chả|hủy|huỷ|ngại|sai|nhầm|để sau|lát|lúc khác|khoan|từ từ|nhưng)\b")
_NEW_QUESTION = re.compile(r"\b(?:mấy|bao nhiêu|gì|đâu|nào|ai|tại sao|vì sao|bằng|kể|hát)\b")
_HONOURED = re.compile(r"\b(anh|chị|chú|cô|bác|ông|bà)\s+(?:(?:là|tên(?:\s+là)?)\s+)?$", re.I)
_INTRO_WORDS = frozenset("xin chào hi hello alo r1 robot rô bốt bạn em cậu ơi à ạ nha nhé nè này đây đó mình tôi tớ tui anh chị cô chú bác ông bà là tên thì rất vui được "
                         "gặp làm quen còn của dạ ừ".split())


def _plainly(text: str) -> str:
    return " ".join(re.findall(r"\w+", _FINE.sub(" ừ ", _nfc_low(text))))


def is_confirm_yes(text: str, name: str | None = None) -> bool:
    """Yes to the robot's question, also as "đúng rồi, mình là Nam" or "Nam đây". Anything that sounds like a refusal or another question is none."""
    if _CONFIRM_YES_RE.fullmatch((text or "").strip()):
        return True
    said = _plainly(text)
    if not said or len(said.split()) > 12 or _REFUSES.search(said) or _NEW_QUESTION.search(said):
        return False
    return bool(_AGREES.search(said) or name and re.search(rf"\b{re.escape(_nfc_low(name))}\b", said))


_STATUS_Q_RE = re.compile(r"\b(?:thấy|nhìn|nhận|biết|nghe|rõ|ổn)\b.*\b(?:chưa|không)$")


def is_confirm_no(text: str) -> bool:
    raw = (text or "").strip()
    if _CONFIRM_NO_RE.fullmatch(raw):
        return True
    said = _plainly(raw)
    if not said or len(said.split()) > 12:
        return False
    if raw.endswith("?") or _STATUS_Q_RE.search(said) or _NEW_QUESTION.search(said):
        return False
    return bool(_REFUSES.search(said))


def same_name(one: str | None, other: str | None) -> bool:
    return bool(one and other) and _nfc_low(one).split()[-1] == _nfc_low(other).split()[-1]


def call_name(text: str, name: str) -> str:
    """"Anh là Nam" and "mình là anh Nam" want to be called "anh Nam"."""
    before = (text or "")[:(text or "").find(name)] if name in (text or "") else ""
    found = _HONOURED.search(before)
    return f"{found[1].lower()} {name}" if found else name


def introduces(text: str) -> str | None:
    """The name in "chào robot, mình là Nam", when nothing else is said. A child gives only its name, see ID13."""
    intent, told = classify_identity_intent(text)
    name = told.get("name")
    if intent or not name or told.get("is_child") or _REFUSES.search(_plainly(text)):
        return None
    rest = _nfc_low(text).replace(_nfc_low(name), " ", 1)
    return name if set(re.findall(r"\w+", rest)) <= _INTRO_WORDS else None
