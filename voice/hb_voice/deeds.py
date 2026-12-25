"""What the robot may say about its own body.

On 2026-12-24 it was told "quay một vòng tròn" five times and answered "Mình quay vòng tròn rồi nha", though nothing had moved. A sentence that
claims a deed may only be said when a task of that kind really ran in this talk, whichever model wrote it, and "mình đến nơi rồi" while a walk
still goes on may only come from the walk itself. The same holds for the opposite, "mình không đi được vì mình là robot".
"""

from __future__ import annotations

import re
import time
import unicodedata

from . import lines

KEPT_S = 300.0  # so long ago a deed still belongs to this talk
# For every model that answers people: the one of the Realtime server and the one inside KB002.
ABILITIES = (
    "Cơ thể của bạn làm được: đi tới một đồ vật được gọi tên (như cái ghế, máy tính); tìm một đồ vật rồi chỉ tay vào nó; quay đầu và hông "
    "sang trái, sang phải, ra sau hoặc nhìn thẳng; quay trọn một vòng tại chỗ sau khi hỏi xung quanh có trống không; đi tới hoặc lùi một đoạn ngắn dưới một mét; vẫy tay, bắt tay, thả tim, tạo dáng ngầu, làm "
    "dáng quyết tâm, tặng quà; nhìn qua camera rồi trả lời. Bạn không làm được: chạy hay đi vòng quanh, cầm nắm hay mang "
    "đồ, nhảy múa, leo cầu thang, đi theo người, tự đi sang phòng khác, điều khiển máy móc. Không bao giờ nói mình không đi được hay không "
    "có tay chân. Ai hỏi cách bảo bạn đi thì chỉ họ nói, ví dụ: \"đi tới cái ghế\". Không nói đã làm hay đang làm việc nào khi chưa làm.")

TURN, WALK, FIND, GESTURE = "turn", "walk", "find", "gesture"
OF_TOOL = {"turn_view": {TURN}, "turn_circle": {TURN}, "walk_straight": {WALK}, "approach_object": {WALK, TURN, FIND}, "find_and_point": {TURN, FIND},
           "perform_gesture": {GESTURE}, "inspect_camera": {FIND}}
# Results of a call that moved nothing.
NOT_RUN = frozenset({"not_requested", "declined", "no_room", "cannot_see", "needs_confirmation", "not_possible", "not_accepted", "busy", "unavailable", "teleop_on", "teleop_unknown", "not_armed",
                     "not_ready", "not_started", "not_stopped", "unknown", "unknown_gesture", "unknown_action", "refused", "arm_refused", "expired",
                     "invalid_request", "invalid_query", "invalid_request_id", "request_id_conflict", "cancelled_before_admission", "replaced"})
_UNSEEN = frozenset({"not_found", "not_found_in_observed_views", "failed", "needs_clarification"})  # it has looked around and has nothing to show

_WHO = r"(?:mình|em|tớ|robot|r1|bot|nó)"
_NOW = r"(?:đã|vừa|mới|đang|vẫn|còn|cũng|lại|liền|ngay|xong)"
_VERBS = {
    TURN: r"(?:quay|xoay|ngoảnh)(?!\s+(?:lại\s+)?(?:với|về\s+chuyện|chuyện|nói|kể|phim|video|số|cuồng))",
    WALK: r"(?:đi(?!\s+(?:học|làm|chơi|ngủ|ăn|chợ|thi|du lịch|qua\s+nhiều|khắp|kèm|đâu))|đến(?!\s+(?:từ|với|giờ|lúc|đây\s+để))|tới(?!\s+(?:giờ|lúc|lượt))|"
          r"bước|lùi|tiến|di chuyển|lại gần)",
    FIND: r"(?:tìm(?!\s+(?:hiểu|(?:được\s+|ra\s+)?(?:câu|cách|chuyện|bài|lý do)))|thấy(?=\s+(?:nó|cái|chiếc|con|rồi|được))|chỉ(?=\s+(?:vào|tay|rồi|xong|cho\s+bạn|đây|về\s+phía)))",
    GESTURE: r"(?:vẫy|giơ\s+tay|bắt\s+tay|thả\s+tim|tạo\s+dáng|gật|lắc|cúi|nhảy|múa|ôm)",
}
# "Mình đã đi tới cái ghế", "mình quay vòng tròn rồi nha", "đã đến nơi rồi": a subject and the verb, or no subject and a sign that it is done.
_BEFORE = {kind: re.compile(rf"(?:^|\b{_WHO}\s+(?:\w+\s+)?){_NOW}\s+(?:{_NOW}\s+)*(?:\w+\s+)?{verb}\b") for kind, verb in _VERBS.items()}
_AFTER = {kind: re.compile(rf"(?:^|\b{_WHO}\s+)(?:{_NOW}\s+)*{verb}\b(?:\s+\w+){{0,8}}?\s+(?:rồi|xong|đây)(?=\s*$|\s+(?:nha|nhé|nhá|nè|đó|đấy|ạ|bạn|mà|rồi|luôn|ha)\b)") for kind, verb in _VERBS.items()}
_GOING = re.compile(rf"\b(?:đang|còn|vẫn)\b(?!.*\b(?:rồi|xong)\b)")
_NOT_CLAIMED = re.compile(r"^còn\b|\b(?:không|chưa|chẳng|chả|nếu|khi|lúc|hồi|sẽ|có thể|để|muốn|bạn\s+(?:đã|vừa|đang)|thì\s+mình|hôm|ngày|năm|từng|thường|hay)\b")
_ARRIVED = re.compile(r"^(?:ồ\s+|à\s+|ừ\s+)?(?:đến|tới)\s+(?:nơi|chỗ|đích)\b|^(?:xong|hoàn thành)\s+rồi\b|^(?:mình|em)\s+(?:làm\s+)?xong\s+rồi\b")

_ACT = (r"(?:tự\s+)?(?:đi|di\s+chuyển|bước|quay|xoay|tìm|chỉ|nhìn|vẫy|cử\s+động|lùi|chạy)")
_DENIED = re.compile(
    rf"\b{_WHO}\s+(?:\w+\s+){{0,3}}?(?:không|chưa|chẳng)\s+(?:(?:có\s+)?(?:thể|khả\s+năng|biết(?:\s+cách)?)\s+)(?:\w+\s+){{0,2}}?{_ACT}\b"
    rf"|\b{_WHO}\s+(?:\w+\s+){{0,2}}?(?:không|chẳng)\s+{_ACT}(?:\s+\w+){{0,2}}?\s+được\b"
    rf"|\b{_WHO}\s+(?:\w+\s+){{0,2}}?không\s+có\s+(?:tay|chân|cơ\s+thể|camera)\b")
# What it really cannot do, or a reason of this very moment. It turns a full circle on the spot, but it does not walk in one.
_TRUE_LIMIT = re.compile(r"\b(?:(?:đi|chạy|bước|dạo)\b.*\bvòng|vòng\s+quanh|xa|cầu\s+thang|theo|nhanh|ngoài|nhà|phòng|cầm|mang|bê|máy\s+móc|vướng|chắn|kính|lúc\s+này|bây\s+giờ|nữa|hết|rõ|sang\s+bên|ở\s+đây|du\s+lịch)\b")


def _clauses(text: str) -> list[str]:
    """In small letters, without the questions: "mình đi tới đó nhé?" claims nothing."""
    said = " ".join(unicodedata.normalize("NFC", text or "").lower().split())
    out = []
    for sentence in re.findall(r"[^.!?…]+[.!?…]*", said):
        parts = [lines.plain(part.strip()) for part in re.split(r"[,;:.!?…\"“”]+", sentence) if part.strip()]
        out += parts[:-1] if "?" in sentence else parts
    return out


def claimed(text: str) -> dict[str, bool]:
    """{kind: whether it is said to be over} for everything that this text says the body did or does."""
    found: dict[str, bool] = {}
    for clause in _clauses(text):
        if _ARRIVED.search(clause):
            found[WALK] = True
        if _NOT_CLAIMED.search(clause):
            continue
        for kind in _VERBS:
            if _BEFORE[kind].search(clause) or _AFTER[kind].search(clause):
                found[kind] = found.get(kind, False) or not _GOING.search(clause)
    return found


_PROMISED = {kind: re.compile(rf"^(?:\w+\s+){{0,2}}?{_WHO}\s+(?:(?:sẽ|xin|liền|ngay|{_NOW})\s+)*{verb}\b") for kind, verb in _VERBS.items()}


def promised(text: str) -> set[str]:
    """"Mình đi tới cái ghế nhé": right beside a tool call, empty without one. Only to be asked when that was ordered."""
    return {kind for clause in _clauses(text) if not _NOT_CLAIMED.search(re.sub(r"\bsẽ\b", " ", clause))
            for kind, verb in _PROMISED.items() if verb.search(clause)}


def denies(text: str) -> bool:
    """"Mình không thể đi đâu vì mình là robot": it can."""
    return any(_DENIED.search(clause) and not _TRUE_LIMIT.search(clause) for clause in _clauses(text))


def same_words(one: str, other: str) -> bool:
    return bool(one.strip()) and re.findall(r"\w+", one.lower()) == re.findall(r"\w+", other.lower())


class Deeds:
    """What the tools really did in this talk."""

    def __init__(self, clock=time.monotonic) -> None:
        self._clock, self._done, self._running = clock, {}, {}

    def began(self, call_id: str, tool: str | None) -> None:
        if tool in OF_TOOL:
            self._running[call_id] = tool

    def forget_running(self) -> None:
        self._running.clear()

    def ended(self, call_id: str, status: object) -> None:
        tool = self._running.pop(call_id, None)
        if tool is None or status in NOT_RUN:
            return
        for kind in OF_TOOL[tool] - ({FIND} if status in _UNSEEN else set()):
            self._done[kind] = self._clock()

    def running(self) -> set[str]:
        return set().union(*(OF_TOOL[tool] for tool in self._running.values()))

    def false(self, text: str, *, since: float | None = None, ordered: str | None = None) -> set[str]:
        """The kinds of deeds that this text claims wrongly. What the person has just `ordered` (a tool) must have run `since` then; anything else
        at some time in this talk. While a task runs only its result may say that it is over."""
        now, running, wrong = self._clock(), self.running(), set()
        for kind, over in claimed(text).items():
            if kind in running:
                if over:
                    wrong.add(kind)
                continue
            at = self._done.get(kind)
            limit = since if since is not None and kind in OF_TOOL.get(ordered, ()) else now - KEPT_S
            if at is None or at < limit:
                wrong.add(kind)
        return wrong
