"""One entry point for local ASR and VLM trials. Standard library only, no CUDA, no network.

A backend only produces raw replies. LocalAdapter checks files, inputs and tool proposals,
and turns every failure into a typed error, so a real backend and the stub obey one contract.
"""
from dataclasses import asdict, dataclass, field
import hashlib
import json
from pathlib import Path
from typing import Optional, Protocol
import wave

STUB_EVIDENCE = "STUB_FIXTURE_NOT_A_MODEL"
MODEL_EVIDENCE = "MODEL_OUTPUT"

# Tool matrix in docs/ai_improvement/INTERFACES.md. Value = required argument, or None.
TOOLS = {
    "inspect_camera": None, "find_and_point": "query", "approach_object": "query",
    "cancel_task": None, "task_status": None, "cancel_approach": None, "approach_status": None,
    "perform_gesture": "gesture_id", "cancel_gesture": None, "get_gesture_status": None,
}
GESTURES = frozenset({"wave", "heart", "handshake", "cool_pose", "determined", "give_gift"})

ERROR_CODES = frozenset({
    "asset_missing", "checksum_mismatch", "wrong_projector", "input_missing", "input_invalid",
    "backend_down", "timeout", "backend_error", "no_fixture", "empty_output", "invalid_proposal",
})


class LocalAIError(Exception):
    def __init__(self, code, detail=""):
        if code not in ERROR_CODES:
            raise ValueError("unknown error code: " + str(code))
        super().__init__(code + ": " + detail)
        self.code, self.detail = code, detail


@dataclass(frozen=True)
class Timing:
    """Milliseconds. None means not measured, never zero."""
    load_ms: Optional[float] = None
    ttft_ms: Optional[float] = None
    prefill_ms: Optional[float] = None
    decode_ms: Optional[float] = None
    total_ms: Optional[float] = None
    audio_ms: Optional[float] = None


@dataclass(frozen=True)
class Reply:
    """What a backend returns. Proposals are raw {"name", "args"} dicts, not yet trusted."""
    text: str
    proposals: tuple = ()
    timing: Timing = field(default_factory=Timing)
    detail: dict = field(default_factory=dict)  # intent, token counts; never trusted for actions


@dataclass(frozen=True)
class Proposal:
    """A suggestion for the coordinator. Nothing here executes it."""
    name: str
    args: dict


@dataclass(frozen=True)
class Error:
    code: str
    detail: str


@dataclass(frozen=True)
class Result:
    kind: str  # "transcribe" or "chat"
    backend: str
    evidence: str  # STUB_EVIDENCE or MODEL_EVIDENCE
    model_id: Optional[str]  # always None for the stub
    text: Optional[str] = None  # None when error is set
    proposals: tuple = ()
    timing: Timing = field(default_factory=Timing)
    detail: dict = field(default_factory=dict)
    error: Optional[Error] = None

    def to_dict(self):
        return asdict(self)


class Backend(Protocol):
    name: str
    is_stub: bool
    model_id: Optional[str]

    def transcribe(self, wav: Path) -> Reply: ...

    def chat(self, text: str, image: Optional[Path]) -> Reply: ...


def file_sha256(path):
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def load_manifest(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def verify_assets(manifest, candidate_id, root, stage="L03"):
    """Check every file of one stage against the manifest. Return {role: path}, or raise."""
    candidate = next((c for c in manifest["candidates"] if c["id"] == candidate_id), None)
    if candidate is None:
        raise LocalAIError("asset_missing", "candidate not in manifest: " + candidate_id)
    files = [f for f in candidate["files"] if stage in f["stages"]]
    if not files:
        raise LocalAIError("asset_missing", f"no files listed for {candidate_id} at {stage}")
    paths = {}
    for item in files:
        path = Path(root) / item["path"]
        if not path.is_file():
            raise LocalAIError("asset_missing", item["path"])
        if path.stat().st_size != item["bytes"] or file_sha256(path) != item["sha256"]:
            code = "wrong_projector" if item["role"] == "projector" else "checksum_mismatch"
            raise LocalAIError(code, item["path"])
        paths[item["role"]] = path
    return paths


def parse_proposal(raw):
    """Allowlist by name and exact arguments. Free text from a model never becomes a tool."""
    if not isinstance(raw, dict) or set(raw) != {"name", "args"} or not isinstance(raw["args"], dict):
        raise LocalAIError("invalid_proposal", "expected name and args")
    name, args = raw["name"], raw["args"]
    if not isinstance(name, str) or name not in TOOLS:
        raise LocalAIError("invalid_proposal", "tool not allowed")
    required = TOOLS[name]
    if set(args) != ({required} if required else set()):
        raise LocalAIError("invalid_proposal", "wrong arguments for " + name)
    if required:
        value = args[required]
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= 180:
            raise LocalAIError("invalid_proposal", "bad value for " + required)
        if required == "gesture_id" and value not in GESTURES:
            raise LocalAIError("invalid_proposal", "unknown gesture_id")
    return Proposal(name, dict(args))


def _check_wav(path):
    path = Path(path)
    if not path.is_file():
        raise LocalAIError("input_missing", "audio")
    try:
        with wave.open(str(path), "rb") as wav:
            ok = wav.getnchannels() == 1 and wav.getsampwidth() == 2 and wav.getnframes() > 0
    except (wave.Error, EOFError):
        ok = False
    if not ok:
        raise LocalAIError("input_invalid", "need non-empty mono PCM16 WAV")
    return path


def _check_image(path):
    path = Path(path)
    if not path.is_file():
        raise LocalAIError("input_missing", "image")
    with open(path, "rb") as handle:
        head = handle.read(8)
    if head != b"\x89PNG\r\n\x1a\n" and head[:3] != b"\xff\xd8\xff":
        raise LocalAIError("input_invalid", "need PNG or JPEG")
    return path


class LocalAdapter:
    def __init__(self, backend: Backend):
        self.backend = backend

    def transcribe(self, wav) -> Result:
        return self._run("transcribe", lambda: self.backend.transcribe(_check_wav(wav)))

    def chat(self, text, image=None) -> Result:
        def call():
            if not isinstance(text, str) or not text.strip():
                raise LocalAIError("input_invalid", "empty text")
            return self.backend.chat(text, None if image is None else _check_image(image))
        return self._run("chat", call)

    def _run(self, kind, call):
        stub = self.backend.is_stub
        base = dict(kind=kind, backend=self.backend.name,
                    evidence=STUB_EVIDENCE if stub else MODEL_EVIDENCE,
                    model_id=None if stub else self.backend.model_id)
        try:
            reply = call()
            proposals = tuple(parse_proposal(p) for p in reply.proposals)
            if kind == "transcribe" and proposals:
                raise LocalAIError("invalid_proposal", "ASR cannot propose tools")
            if not reply.text.strip() and not proposals:
                raise LocalAIError("empty_output")
        except LocalAIError as exc:
            return Result(**base, error=Error(exc.code, exc.detail))
        except TimeoutError:
            return Result(**base, error=Error("timeout", ""))
        except ConnectionError:
            return Result(**base, error=Error("backend_down", ""))
        except Exception as exc:  # type name only: a message may carry user text
            return Result(**base, error=Error("backend_error", type(exc).__name__))
        # The stub measures nothing, so it may not report any time.
        return Result(**base, text=reply.text, proposals=proposals,
                      timing=Timing() if stub else reply.timing,
                      detail={} if stub else reply.detail)


class StubBackend:
    """Looks answers up in a fixture. Unknown input is an error, not a guess.

    Fixture: {"chat": [{"text", "image_sha256", "answer", "proposals"}],
              "transcribe": {wav_sha256: text}}
    """
    name = "stub"
    is_stub = True
    model_id = None

    def __init__(self, fixture, down=False):
        self._chat = {(c["text"], c.get("image_sha256")): c for c in fixture["chat"]}
        self._audio = fixture["transcribe"]
        self.down = down

    def transcribe(self, wav):
        self._require_up()
        text = self._audio.get(file_sha256(wav))
        if text is None:
            raise LocalAIError("no_fixture", "audio")
        return Reply(text)

    def chat(self, text, image):
        self._require_up()
        found = self._chat.get((text, None if image is None else file_sha256(image)))
        if found is None:
            raise LocalAIError("no_fixture", "chat")
        return Reply(found["answer"], tuple(found.get("proposals", ())))

    def _require_up(self):
        if self.down:
            raise LocalAIError("backend_down", "stub set to down")
