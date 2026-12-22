"""Card L06: a shadow router between the cloud model and the local one. Lab only, nothing is executed.

`route` picks a path from the user's final words and the state of the turn. `Turn` runs that path with at most one
fallback. Rules that hold everywhere:
- one executor: tool calls, from any model, go through one `Gate` that knows each request id once;
- the local model never gets a tool through: no action task qualified for it in L04;
- a fallback happens only before the first spoken piece and before any tool was admitted;
- a picture needs the user's permission even when it stays on the machine;
- pieces from an older generation of the turn, or from a path that was given up, are dropped.
"""
import asyncio
from dataclasses import dataclass, field
from pathlib import Path
import re
import sys
import unicodedata

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT / "voice") not in sys.path:
    sys.path.insert(0, str(ROOT / "voice"))
from hb_voice.camera_consent import is_refusal, requests_look, requests_task  # noqa: E402  the product's own reading

FIXED = {"cảm ơn": "Không có gì đâu nha!", "cảm ơn bạn": "Không có gì đâu nha!", "cảm ơn bạn nhé": "Không có gì đâu nha!",
         "cảm ơn nhé": "Không có gì đâu nha!"}  # greetings are missing on purpose: the product may wave at them
SAY = {"ask_repeat": "Mình chưa nghe rõ, bạn nói lại giúp mình nhé.",
       "ask_look": "Bạn muốn mình nhìn thử không?",
       "no_action": "Mình đang mất mạng nên chưa làm việc đó được, nhưng vẫn trò chuyện với bạn được nè.",
       "no_distance": "Mình chưa đo được khoảng cách nên không nói chính xác được.",
       "no_answer": "Mình đang gặp trục trặc, bạn đợi chút rồi nói lại giúp mình nhé."}

# One clause that is nothing but a stop. "Dừng lại chưa?" and "đừng dừng lại" have words that are not in here.
_CALL = r"(?:(?:được rồi|đủ rồi|à|ừ|ờ|ê|này|không|thôi|khoan|bạn|robot|r1|ơi|mình bảo|mình nói|hãy|rồi|nhưng|mà|đã bảo)\s+)*"
_STOP_END = (r"(?:\s+(?:lại|yên|tay|chân|bước|hết|ngay|lập tức|liền|đi|nào|nhé|nha|nhá|ạ|đã|luôn|thôi|đó|đấy|ở đó|ngay đó|bạn|robot|r1|ơi|"
             r"(?:cho|giúp|hộ|giùm) mình|dừng|ngừng|ngưng|đứng|nói|nói chuyện))*")
_STOP_CLAUSE = re.compile(r"%s(?:(?:dừng|ngừng|ngưng|đứng (?:lại|yên))%s|(?:đừng|không) (?:đi|chạy|tiến|di chuyển|lại gần|tới gần|đến gần)"
                          r"(?: (?:tới|lại|đến|lên|gần))? nữa(?:\s+(?:nhé|nha|mà|bạn|ạ|đâu))*|đừng (?:lại|tới|đến) gần(?: (?:mình|đây))?"
                          r"(?:\s+(?:nữa|nhé|nha|mà|bạn|ạ))*)" % (_CALL, _STOP_END))
_CLAUSES = re.compile(r"[,.!?;…:]+|\s+-\s+")
_KEEP_GOING = re.compile(r"\b(?:đừng|không phải|không bảo|không cần|chưa cần|khoan|khi nào|bao giờ|lúc nào)\b.*\b(?:dừng|ngừng|hủy|huỷ)\b"
                         r"|\b(?:dừng|ngừng|hủy|huỷ)\b.*\b(?:chưa|khi nào|bao giờ)\b|\bxong chưa\b|\b(?:tới|đến) đâu\b|\bđang làm gì\b")
_BODY = re.compile(r"\b(?:vẫy tay|bắt tay|thả tim|trái tim|tạo dáng|quyết tâm|tặng quà|cử chỉ|động tác|giơ tay|múa|nhảy)\b")
_CONTROL = re.compile(r"\b(?:dừng|ngừng|hủy|huỷ|đứng yên|đứng lại|xong chưa|tới đâu|đến đâu|đang làm gì|hạ tay)\b")
_HANDS = re.compile(r"\b(?:cầm|gắp|nhặt|mang|đưa|bế|rót|mở|đóng|nấu|gọi điện|lấy|bật|tắt)\b.*\b(?:giúp|cho|hộ|giùm|đi|lên|ra)\b")
_NUMBER = re.compile(r"\d|\b(?:mấy|bao nhiêu|cộng|trừ|nhân|chia|đếm|số|lớn hơn|bé hơn|nhỏ hơn)\b")
_DISTANCE = re.compile(r"\bbao xa\b|\bcách\b.*\b(?:mấy|bao nhiêu)\b|\bmấy mét\b|\bbao nhiêu (?:mét|cm|xăng)")
_NEGATION = re.compile(r"\b(?:đừng|khỏi|thôi|không cần|chưa cần|không muốn|không bảo|nhầm|chớ)\b")


def normal(text):
    text = unicodedata.normalize("NFC", text or "").casefold()
    return " ".join(re.sub(r"[^\w\s]", " ", text).split())


@dataclass(frozen=True)
class State:
    cloud_up: bool = True
    may_send_words: bool = True
    may_send_picture: bool = False
    picture_permission: bool = False  # the user agreed to one look in this turn
    busy: bool = False                # the robot is doing a task


@dataclass(frozen=True)
class Route:
    path: str         # cloud | local | fixed | rule
    group: str
    say: str | None = None
    tool: str | None = None  # only for `rule`: a stop word that needs no model
    picture: bool = False


def stops(text):
    """Whether any clause is a plain stop. Used while the robot is busy; needs no model and no network."""
    return any(_STOP_CLAUSE.fullmatch(normal(c)) for c in _CLAUSES.split(text or ""))


def permits(name, text):
    """Whether the words of the person leave room for this tool, whoever proposes it. A tool without a rule is allowed here."""
    said = normal(text)
    refused = is_refusal(text) or bool(_NEGATION.search(said))
    if name == "cancel_task":
        return stops(text) or (refused or bool(_CONTROL.search(said))) and not _KEEP_GOING.search(said)
    if name == "perform_gesture":
        return bool(_BODY.search(said)) and not refused
    if name in ("find_and_point", "approach_object"):  # "Đừng vẫy tay, chỉ chào": here "chỉ" means only, not point
        return requests_task(re.sub(r"\bchỉ (?=chào|cần|muốn|hỏi|nói|là|có)", " ", text or "", flags=re.IGNORECASE))
    if name == "inspect_camera":
        return requests_look(text)
    return True


def route(text, state, policy="hybrid"):
    """policy: 'cloud' keeps today's behaviour, 'local' never uses the network, 'hybrid' prefers local for plain chat."""
    said = normal(text)
    cloud = policy != "local" and state.cloud_up and state.may_send_words
    if not said:
        return Route("fixed", "empty", SAY["ask_repeat"])
    if policy == "cloud":  # today's product: the model decides, and it reads the picture through its own tool
        return Route("cloud", "any") if cloud else Route("fixed", "any", SAY["no_answer"])
    if state.busy and stops(text):  # must work without any model or network
        return Route("rule", "stop", tool="cancel_task")
    group = ("distance" if _DISTANCE.search(said) else
             "refusal" if is_refusal(text) or _NEGATION.search(said) else
             "look" if requests_look(text) else
             "action" if requests_task(text) or any(p.search(said) for p in (_BODY, _CONTROL, _HANDS)) else
             "number" if _NUMBER.search(said) else "chat")
    if state.busy and not cloud and permits("cancel_task", text):
        return Route("rule", "stop", tool="cancel_task")  # nobody can judge the sentence, so stopping is the safe reading
    if group == "look":
        if not state.picture_permission:
            return Route("fixed", group, SAY["ask_look"])
        return Route("cloud" if cloud and state.may_send_picture else "local", group, picture=True)
    if group == "distance":
        return Route("fixed", group, SAY["no_distance"])
    if group == "action":
        return Route("cloud", group) if cloud else Route("fixed", group, SAY["no_action"])
    if said in FIXED:
        return Route("fixed", "thanks", FIXED[said])
    if group in ("refusal", "number") and cloud:  # L04: the local model gets sums and changes of mind wrong
        return Route("cloud", group)
    return Route("local", group)


class Gate:
    """The one place a tool call may pass. It records; it does not execute."""

    def __init__(self, allowed):
        self.allowed, self.admitted, self.refused = set(allowed), [], []

    def offer(self, source, request_id, name, args, words=None):
        """`words`: what the person said in this turn. A rule has read them already."""
        why = ("local_not_qualified" if source == "local" else "unknown_tool" if name not in self.allowed else
               "not_asked" if source != "rule" and (words is None or not permits(name, words)) else
               "duplicate" if any(a["request_id"] == request_id for a in self.admitted) else None)
        entry = {"source": source, "request_id": request_id, "name": name, "args": args}
        (self.refused if why else self.admitted).append({**entry, "why": why} if why else entry)
        return why is None


@dataclass
class Turn:
    """One user turn. A backend is an async iterator of ('text', str) or ('tool', name, args)."""
    session: str
    number: int
    backends: dict
    gate: Gate
    current: object = lambda: 0  # generation the session is in now; an interruption raises it
    first_piece_s: float = 5.0
    piece_s: float = 5.0
    spoken: list = field(default_factory=list)
    log: list = field(default_factory=list)
    end: str = "running"

    @property
    def id(self):
        return "%s/%d" % (self.session, self.number)

    def fixed(self, text, how):
        self.spoken.append({"turn": self.id, "source": "fixed", "text": text})
        self.end = how

    async def run(self, text, state, policy="hybrid"):
        generation = self.current()
        chosen = route(text, state, policy)
        self.log.append(("route", chosen.path, chosen.group))
        if chosen.path == "rule":
            self.gate.offer("rule", self.id + "/" + chosen.tool, chosen.tool, {})
            self.end = "tool"
            return self
        if chosen.path == "fixed":
            self.fixed(chosen.say, "fixed")
            return self
        others = {"cloud": ["local"] if policy != "cloud" and chosen.group != "action" else [],
                  "local": ["cloud"] if policy == "hybrid" and state.cloud_up and state.may_send_words
                  and (not chosen.picture or state.may_send_picture) else []}[chosen.path]
        for source in [chosen.path, *others]:
            outcome = await self._stream(source, text, chosen.picture, generation)
            self.log.append((source, outcome))
            if outcome != "nothing":  # spoken, tool, cut or stale: never start another model after these
                self.end = outcome
                return self
        self.fixed(SAY["no_action" if chosen.group == "action" else "no_answer"], "fixed")
        return self

    async def _stream(self, source, text, picture, generation):
        stream = self.backends[source](text, picture)
        said = False
        try:
            while True:
                try:
                    piece = await asyncio.wait_for(anext(stream), self.piece_s if said else self.first_piece_s)
                except StopAsyncIteration:
                    return "spoken" if said else "nothing"
                except Exception as exc:  # network, timeout, backend: the type is enough
                    self.log.append((source, "failed", type(exc).__name__))
                    return "cut" if said else "nothing"
                if self.current() != generation:
                    return "stale"
                if piece[0] == "tool":
                    if self.gate.offer(source, "%s/%s" % (self.id, piece[1]), piece[1], piece[2], text):
                        return "tool"
                    if not said:
                        return "nothing"
                    return "spoken"
                if piece[1]:
                    said = True
                    self.spoken.append({"turn": self.id, "source": source, "text": piece[1]})
        finally:
            await stream.aclose()
