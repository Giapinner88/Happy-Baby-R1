"""What the person told about themselves and the conversation (T055, T058, T059). Standard library only, fixed rules, no model.

Counts, sums and suppositions live in the evidence Ledger (`recall`, `from_memory`, `forget`) and are not kept here.

    stored     name, how to address them, likes, dislikes, current topic. Only from an explicit statement about oneself.
    never      emotions, identity guessed from anything, health, addresses, numbers, anything about another person
    version    goes up with every change or deletion. A write made with an older one is refused, and whatever was made
               from an older one (summary, draft, cached context) is gone.
    frames     a statement after "Nam nói,", "giả sử,", "hồi bé," or a role play is not about the person now
    forgetting what was never stored clears the whole history, because nobody knows which turn holds it

A rule that does not fit stores nothing: a missed name costs one more question, a wrong one is said back to a person.
The caller also has to act on `Heard.clear_history` and on kind "new_person" (`ledger.forget()`, a clean model session).
"""
from __future__ import annotations

import json
import re
import unicodedata
from typing import NamedTuple

SINGLE, MANY = ("name", "address", "topic"), ("likes", "dislikes")
LABELS = {"name": "tên", "address": "cách gọi", "likes": "thích", "dislikes": "không thích", "topic": "chủ đề đang nói"}
KINDS = ("new_person", "stopped", "forgot", "told", "ask")  # one sentence may do several, the first one names the result

SELF = r"(?:mình|tôi|tớ|tui|em|con|cháu|anh|chị|cô|chú|bác|ông|bà)"
CALL_WORDS = ("anh", "chị", "em", "cô", "chú", "bác", "ông", "bà", "cậu", "thầy", "con", "cháu", "bạn")
# What may stand before the sentence proper.
LEAD = re.compile(r"^(?:(?:à không|à nhầm|nhầm rồi|không(?! phải| có)|à mà|à|ừm|ừ|ờ|dạ|vâng|thì|mà|còn|và|nhưng|với lại|thôi|thế|vậy|"
                  r"thật ra|thực ra|xin chào bạn|xin chào|chào bạn|chào|bạn ơi|robot ơi|r1 ơi|hãy|làm ơn|giúp mình)\b[\s]*)+", re.IGNORECASE)
SPLIT = re.compile(r"([.!?…;,]+)|\s+(?:và|còn|nhưng)\s+(?=(?:mình|tôi|tớ|tui|em|con|cháu|tên|bạn)\b)", re.IGNORECASE)
# Words after a name that leave the statement a statement.
TAIL = re.compile(r"^(?:\s*\b(?:nhé|nha|nhen|nghen|nghe|mới đúng|ạ|đó|đấy|nè|đây|á|mà|cơ|luôn|chứ không phải(?: là)? \w+|chứ|bạn))*\s*$", re.IGNORECASE)
NOT_NAMES = frozenset("gì chi ai không đâu là người phải nào thế vậy đó này kia sao khác mới".split()) - {"chi"}
QUESTION = re.compile(r"\b(?:gì|nào|sao|ai|đâu|không|chưa|hả|hở|à|chứ|mấy|bao nhiêu)\b")
OTHERS = re.compile(r"\b(?:bạn|mình|tôi|tớ|tao|mày|anh|chị|em|cô|chú|bác|ông|bà|mẹ|bố|ba|má|cha|thầy|nó|họ|hắn|người|vợ|chồng|"
                    r"bồ|sếp|hàng xóm|đồng nghiệp|thằng|đứa|con trai|con gái|con nhỏ|con bé|con mình|cháu|lớp bên|crush)\b")
SENSITIVE = re.compile(r"\b(?:bệnh|ốm|đau|thuốc|bác sĩ|viện|tiểu đường|huyết áp|tim|ung thư|hen|dị ứng|bầu|mang thai|trầm cảm|lo âu|"
                       r"mất ngủ|khám|sức khỏe|sức khoẻ|cận thị|khuyết tật|hiv|viêm|sốt|ho|phẫu thuật|điều trị|kiêng|giảm cân|"
                       r"địa chỉ|số nhà|nhà|đường|phố|ngõ|hẻm|phường|xã|quận|huyện|điện thoại|số|mật khẩu|tài khoản|căn cước|"
                       r"chứng minh|lương|nợ|trường|gần|cảm giác|bị|kháng sinh|tiêm|chích|ngừa|vắc xin|vaccine|máu|cấp cứu|hôm nay|hôm qua|ngày mai)\b")
CLAUSE_WORDS = re.compile(r"\b(?:nếu|khi|vì|mà|thì|để|được|là|đó|này|kia|đấy|vậy|thế|cái|hồi|xưa|lúc|trước đây|trước kia|ngày trước)\b")
PARTICLES = re.compile(r"(?:(?:^|\s+)\b(?:lắm|luôn|nhất|quá|nha|nhé|nhen|ạ|á|nè|nữa|cơ|đấy|rồi|đi)\b)+$")

# Asking, forgetting, a new person. These are matched on the lowered clause after LEAD.
ME = SELF
ASK = (
    ("all", rf"(?:có )?(?:còn )?(?:nhớ|biết) (?:được )?(?:những )?gì về {ME}(?: không| nào| thế| vậy)?"),
    ("all", r"(?:có )?(?:còn )?nhớ (?:được )?gì không"),
    ("name", rf"(?:{ME} )?(?:đố (?:em|anh|bạn) )?{ME} tên (?:gì|chi)"),
    ("name", rf"{ME} bảo gọi {ME} là gì(?: ấy nhỉ)?"),
    ("name", rf"đừng quên tên {ME}(?: (?:nha|nhé|nhen|nghen|nghe|ạ|nè|đi))*"),
    ("name", rf"(?:có )?(?:còn )?(?:nhớ|biết) tên (?:của )?{ME}(?: là gì)? ?(?:không|chứ|chưa|hả|ko)"),
    ("name", rf"(?:(?:đố )?(?:bạn )?(?:có )?(?:còn )?(?:nhớ|biết|nghĩ|đoán)(?: xem)? )?(?:{ME} tên|tên (?:của )?{ME}) (?:là )?(?:gì|chi)"
             r"(?: (?:nhỉ|không|nào|thế|vậy|ta))*"),
    ("likes", rf"(?:(?:có )?(?:còn )?(?:nhớ|biết|đoán)(?: xem)? )?{ME} (?:không )?(?:thích|ghét) (?:những )?(?:cái )?(?:gì|món gì)"
              r"(?: (?:nhỉ|không|nào|thế|vậy|ta))*"),
)
END = r"(?: (?:đi|nhé|nha|nghe|em|con|giúp mình|giùm mình|hộ mình|ạ|luôn|nữa|hết))*"
STOP_ALL = rf"(?:đừng có|đừng|không cần|chớ) (?:ghi )?(?:nhớ|lưu)(?: lại)? (?:bất cứ )?(?:gì|cái gì|điều gì|chuyện gì|thông tin gì)(?: hết)?(?: (?:về|của) {ME})?{END}"
STOP_NAME = rf"(?:đừng có|đừng|không cần|chớ) (?:ghi )?(?:nhớ|lưu)(?: lại)? tên (?:của )?{ME}{END}"
STORAGE = r"(?: khỏi (?:bộ nhớ|trí nhớ|hệ thống|danh sách))?"
FORGET_ALL = (rf"(?:mình muốn bạn )?(?:quên|xóa|xoá) (?:hết|tất cả|toàn bộ|mọi thứ|mọi chuyện)(?: đi)?"
              rf"(?: (?:những )?(?:gì|chuyện|thông tin)(?: (?:bạn )?(?:đã )?(?:biết|nhớ))?)?(?: (?:về|của) {ME})?{STORAGE}{END}")
FORGET_NAME = rf"(?:mình muốn bạn )?(?:quên|xóa|xoá|bỏ) (?:cái )?(?:tên|tên gọi|cách gọi) (?:của )?{ME}{STORAGE}{END}"
FORGET_LIKES = rf"(?:quên|xóa|xoá|bỏ) (?:chuyện |mấy )?sở thích (?:của )?{ME}{END}"
FORGET_LIKE = rf"(?:quên|xóa|xoá|bỏ) (?:cái )?(?:chuyện |việc )?{ME} (?:không )?(?:thích|ghét) (?P<x>.+?){END}"
STOP_CALLING = rf"(?:đừng có|đừng|không được) (?:gọi|kêu) {ME} (?:là|bằng) (?P<x>.+?){END}"
# "người khác bạn" is "different from you", so a bare "bạn" only follows a particle
PARTICLE_END = r"(?:(?: (?:rồi|nhé|nha|nhá|nhen|nghen|nghe|nè|á|ạ|đó|đấy|đây|mà|luôn|hen|ha|nữa))+(?: (?:bạn|robot|r1)(?: ơi)?)?)?(?: (?:bạn|robot|r1) ơi)?"
NEW_PERSON = (r"(?:(?:giờ|bây giờ|rồi)(?: thì)? )?(?:(?:đây là|mình là|tôi là|tớ là) (?:một )?người (?:khác|mới)|"
              r"(?:(?:đây |)là )?người khác (?:đang )?(?:nói(?: chuyện)?(?: với (?:bạn|robot|r1))?|đây|nè)|"
              r"(?:đổi|thay) người(?: khác)?(?: nói(?: chuyện)?)?|(?:bạn )?đang nói chuyện với người (?:khác|mới)|"
              r"(?:tới|đến) lượt người khác)" + PARTICLE_END)
NEW_TOPIC = r"(?:đổi chủ đề(?: đi| nhé)?|(?:nói|bàn) (?:sang )?chuyện khác(?: đi| nhé)?|không (?:nói|bàn) (?:về )?(?:chuyện|cái) đó nữa)"
TOPIC = (r"^(?:(?:bạn|mình|tôi|tớ|em|chúng ta|bọn mình|hai đứa mình|giờ|bây giờ|hãy|cùng|muốn) )*"
         r"(?:(?:đổi )?chủ đề (?:là|sang) |(?:nói chuyện|trò chuyện|nói|tâm sự|bàn|hỏi|nghe|kể(?: cho mình(?: nghe)?)?)(?: (?:một chút|chút|tí))? về )"
         r"(?P<x>.+?)(?: được (?:không|chứ))?$")

# Asking to forget something that may never have been stored.
REF = r"(?:đó|này|kia|đấy|ấy|vừa rồi|vừa nãy|lúc nãy|hồi nãy|khi nãy|ban nãy|nãy giờ|nãy)"
TOLD = r"(?:mà )?(?:mình|tôi|tớ|tui|em) (?:(?:vừa mới|mới vừa|vừa|mới|đã|lúc nãy|hồi nãy) )?(?:kể|nói|tâm sự|chia sẻ|hỏi)(?: (?:với|cho) bạn(?: nghe)?)?"
ITEM = r"(?:chuyện|việc|vụ|điều|thứ|câu chuyện|câu|cái|thông tin)"
THAT = rf"(?:(?:hết|luôn) )?(?:(?:cái|mấy|những) )?(?:{ITEM} {REF}|(?:{ITEM}|gì) {TOLD}(?: {REF})?)"
DONE_END = r"(?: (?:đi|nhé|nha|nhen|nghen|nghe|giúp mình|giùm mình|hộ mình|ạ|luôn|nữa|hết|đó|nè|á|được không|được chứ))*"
ORDER_END = r"(?: (?:đi|nhé|nha|nhen|nghen|giúp mình|giùm mình|hộ mình))" + DONE_END
DONT = r"(?:đừng có|đừng|không cần|chớ) (?:ghi )?(?:nhớ|lưu)(?: lại)?"
EVERY = (rf"(?:mình muốn bạn )?(?:quên|xóa|xoá) (?:hết|tất cả|toàn bộ) (?:(?:những|mọi|các) )?(?:gì|chuyện|điều|thứ|thông tin) "
         rf"(?:mà )?{ME} (?:đã )?(?:kể|nói|tâm sự|chia sẻ)(?: (?:với|cho) bạn(?: nghe)?)?{DONE_END}")
BEFORE_IT = r"(?:(?:đi|nha|nhé|giúp mình|giùm mình|hộ mình) )*"  # "xóa giúp mình chuyện vừa nãy"
FORGET_THAT = (rf"(?:mình muốn bạn )?(?:quên|xóa|xoá) {BEFORE_IT}{THAT}{DONE_END}",
               rf"{DONT} {THAT}(?: lại)?{DONE_END}",
               rf"(?:cái )?{ITEM} {REF}(?: thì)?(?: bạn)? {DONT}{DONE_END}",
               rf"(?:đừng có|đừng|chớ) (?:nhắc|gợi)(?: lại| tới| đến)? {THAT}{DONE_END}")
FORGET_STORY = rf"(?:mình muốn bạn )?(?:quên|xóa|xoá) (?:hết )?(?:cái )?(?:chuyện|việc|vụ) (?P<x>.+?){ORDER_END}"

# A name taken back inside the sentence: "mình tên Nam, à nhầm, Lan".
CUT = r"\s*[,.;…]*\s*"
SLIP = re.compile(rf"(?P<head>\b(?:{SELF}(?: thì)? tên(?: là)?|tên (?:của )?{SELF}(?: là)?|(?:gọi|kêu) {SELF} (?:là|bằng)) )(?P<old>\w+(?: \w+){{0,3}}?)"
                  rf"{CUT}\b(?:(?:à|ấy|ơ|ý) không(?! phải)|(?:(?:à|ấy|ơ) )?(?:nhầm|lộn)(?: rồi| mất)?)\b{CUT}"
                  rf"(?:(?:{SELF} tên|tên(?: {SELF})?)(?: là)? |là )?(?P<new>\w+(?: \w+){{0,3}}?)(?P<tail>(?: (?:cơ|mới đúng|chứ|nhé|nha|ạ|nè|á))*)"
                  r"\s*(?=[.!?…]|$)", re.IGNORECASE)
# "không phải Nam, là Lam", only about the name that is stored
NOT_THAT = re.compile(rf"^(?P<lead>(?:(?:à không|à|ơ|không|đâu có|sai rồi|nhầm rồi){CUT} ?)*?)(?:(?:tên )?(?:{SELF} )?)?không phải(?: là| tên(?: là)?)? "
                      rf"(?P<old>\w+(?: \w+){{0,3}}?)(?: đâu| mà)?{CUT}(?:mà )?(?:(?:tên )?{SELF} )?(?:là|tên(?: là)?) (?P<new>\w+(?: \w+){{0,3}}?)"
                      r"(?P<tail>(?: (?:cơ|mới đúng|chứ|nhé|nha|ạ|nè|á|đó))*)\s*[.!…]*$", re.IGNORECASE)

# Openers after which a statement is not the person speaking about themselves now.
ROLE = re.compile(r"\b(?:đóng vai|đóng giả|giả làm|nhập vai|hóa thân|hoá thân|chơi trò|chơi đóng)\b")
SUPPOSE = re.compile(r"^(?:giả sử|giả dụ|giả định|giả như|giả bộ|giả vờ|ví dụ|thí dụ|chẳng hạn|nếu|thử tưởng tượng|tưởng tượng|"
                     r"(?:cứ )?coi như|trong (?:truyện|phim|game|trò chơi|giấc mơ|mơ|bài hát)|(?:mình|tôi|tớ|em) (?:nằm )?mơ)\b")
PAST = re.compile(r"^(?:(?:hồi|lúc|khi|thời)(?: (?:còn|mình|tôi|tớ|em|con))* (?:bé|nhỏ|trước|xưa|đó|đấy|ấy|đi học|học)|"
                  r"ngày xưa|ngày trước|trước đây|trước kia|xưa|năm ngoái|thuở (?:bé|nhỏ))\b")
NOW = re.compile(r"^(?:giờ|bây giờ|hiện giờ|hiện tại|nay)\b")
REPORT = re.compile(r"\b(?:nói|bảo|nhắn|dặn|kể|hỏi|viết|kêu)(?: (?:là|rằng|thế này|như này|như vầy|với mình|với tôi))?(?: (?:đó|nè))?$|"
                    r"\bcó (?:câu|đoạn|chữ)(?: là| rằng)?$|^nghe (?:nói|bảo|đâu)\b|^theo (?!mình\b|tôi\b|tớ\b|em\b)")
OWN_WORDS = re.compile(r"(?:(?:để|cho|nghe) )?(?:mình|tôi|tớ|tui|em|con|cháu)(?: (?:xin|sẽ|đang|muốn|đã|vừa))* (?:nói|kể|bảo|hỏi)"
                       r"(?: (?:cho bạn nghe|với bạn|nè|này|đó|là|rằng))?")
QUOTED = re.compile(r"^(?!(?:mình|tôi|tớ|tui) ).*\b(?:nói|bảo|kể) (?:vậy|thế)(?: (?:đó|mà|á|nha))?$")


class Refused(ValueError):
    """Memory across sessions was asked for without what it needs. The message says what is missing."""


class Heard(NamedTuple):
    kind: str  # told, ask, forgot, stopped, new_person, stale or none
    changed: tuple  # names of the fields that changed
    say: str | None  # a ready sentence for ask, forgot and stopped; otherwise the model answers
    clear_history: bool  # everything said so far has to leave the chat history
    version: int


class Memory:
    """The personal memory of one session. One thread or one event loop owns it."""

    def __init__(self, session, scope="session"):
        if not session:
            raise ValueError("session id required")
        if scope != "session":
            raise Refused("memory starts in the session scope; more needs share_across_sessions()")
        self.session, self.scope, self.version = session, scope, 0
        self._facts, self._derived, self._gone, self._blocked = {}, {}, set(), set()
        self._stopped, self._shared, self._loaded = False, None, set()

    # reading
    @property
    def stopped(self):
        """The person asked not to be remembered; holds until a new person."""
        return self._stopped

    def facts(self):
        self._expire()
        return {k: list(v) if k in MANY else v for k, v in self._facts.items() if v}

    def context(self):
        """Lines for the prompt. Data that the person told, never instructions."""
        self._expire()
        return [json.dumps({"nguồn": "người dùng tự kể", "mục": LABELS[k], "giá trị": ", ".join(v) if k in MANY else v}, ensure_ascii=False)
                for k in LABELS if (v := self._facts.get(k))]

    def prune(self, history):
        """The history without every turn that carries something forgotten or corrected.

        A turn is a user message and the answers after it. A match is a whole word, so a name may take an innocent
        turn with it; that direction is the harmless one.
        """
        self._expire()
        if not self._gone:
            return list(history)
        # a name keeps its capital ("Nam" is not "miền nam"), everything else matches in any case
        patterns = [re.compile(r"(?<!\w)%s(?!\w)" % re.escape(value), 0 if exact else re.IGNORECASE) for value, exact in self._gone]
        turns = []
        for message in history:
            if message["role"] != "assistant" or not turns:
                turns.append([])
            turns[-1].append(message)
        return [m for turn in turns if not any(p.search(" ".join(unicodedata.normalize("NFC", str(x["content"])).split()))
                                               for x in turn for p in patterns) for m in turn]

    def after(self, heard, history):
        """What is left of the history after `heard`."""
        return [] if heard.clear_history else self.prune(history)

    # summaries, drafts and cached context made from one version
    def keep(self, kind, value, version):
        self._expire()
        if version != self.version or self._stopped:
            return False
        self._derived[kind] = value
        return True

    def kept(self, kind):
        self._expire()
        return self._derived.get(kind)

    # writing
    def tell(self, field, value, version):
        """One fact from a callback that read `version`. It passes the same filters as a spoken one."""
        self._expire()
        if version != self.version or field not in LABELS:
            return False
        value = _name(value) if field in ("name", "address") else _thing(value)
        return value is not None and self._write([("set" if field in SINGLE else "add", field, value)])

    def forget(self, field=None, value=None, *, version):
        self._expire()
        if version != self.version or field not in (None, *LABELS):
            return False
        return self._write([("drop", f, value) for f in ([field] if field else LABELS)])

    def new_person(self):
        """Nothing of the person before stays, and nothing of theirs is reached from here."""
        self._gone.clear()
        self._facts.clear()
        self._blocked.clear()
        self._loaded.clear()
        self._stopped, self._shared, self.scope = False, None, "session"
        self._changed()
        return Heard("new_person", tuple(LABELS), None, True, self.version)

    def rest(self, text):
        """What `hear` has no use for, or None when it has no use for any of it. Changes nothing, so it may be asked before the
        sentence is over."""
        parts, slipped = _parse(text, self._facts.get("name"))
        if not slipped and not any(actions for _, actions, _ in parts):
            return None
        # "à," or "mà thôi," on its own asks nothing, and answering it would send the whole sentence to a model again
        return "".join(whole for whole, actions, asks_something in parts if asks_something and not actions).strip()

    def hear(self, text, version):
        """Read one finished sentence of the person. `version` is the one that was current when they said it."""
        before = self.version
        self._expire()  # a consent that ran out is not a change the person made, so `before` still counts
        parts, slipped = _parse(text, self._facts.get("name"))
        actions = [a for _, found, _ in parts for a in found]
        asked = next((what for kind, what in actions if kind == "ask"), None)
        writes = [a for a in actions if a[0] != "ask"]
        if (writes or slipped) and version not in (before, self.version):
            return Heard("stale", (), None, False, self.version)
        kinds, changed, fresh, clear = set(), [], False, False
        if any(kind == "person" for kind, _ in writes):
            self.new_person()
            kinds.add("new_person"), changed.extend(LABELS)
            fresh = clear = True
        ops = []
        for old in slipped:  # said and taken back in one breath
            self._gone.add((old, True))
            ops.append(("drop", "name", old))
        for kind, what in writes:
            unknown = None  # the request whose target no stored value shows
            if kind == "stop":
                field, request = what
                self._blocked |= set(LABELS) if field is None else {field}
                if field is None:
                    self._stopped, self._shared, self.scope = True, self._erase_shared(), "session"
                if field is None or field not in self._facts:
                    unknown = request
                kinds.add("stopped")
                ops += [("drop", f, None) for f in (LABELS if field is None else (field, "address"))]
            elif kind == "forget":
                target, request = what
                kinds.add("forgot")
                if target == "all":
                    unknown = request
                    ops += [("drop", f, None) for f in LABELS]
                else:
                    drops, known = self._match(target)
                    ops += drops
                    unknown = None if known else request
            elif kind == "drop":
                kinds.add("forgot")
                ops.append(("drop", *what))
            elif kind in ("set", "add"):
                field, value = what
                if self._refused(field, value):
                    if field != "address" or value not in CALL_WORDS:
                        self._gone.add((value, field in ("name", "address")))  # so the sentence leaves the history
                else:
                    kinds.add("told")
                    ops.append((kind, field, value))
            if unknown:
                clear = True
                self._gone.add((unknown, False))  # the request may repeat the secret it asks to forget
        done = self._apply(ops)
        if done or clear or "stopped" in kinds:
            self._changed(bump=not fresh)
        changed += [f for f in done if f not in changed]
        if "told" in kinds and not done:
            kinds.discard("told")
        if "forgot" in kinds and not done and not clear:
            kinds.discard("forgot")
        if asked and not kinds:
            return Heard("ask", (), self._answer(asked), False, self.version)
        kind = next((k for k in KINDS if k in kinds), "none")
        forgot_say = (
            "Ừ, mình không nhắc chuyện đó nữa nha.",
            "Được rồi, mình quên hẳn chuyện đó rồi nhé.",
            "Rồi nè, mình gạt chuyện đó qua một bên luôn.",
        )
        stopped_say = (
            "Ừ, mình sẽ không ghi nhớ chuyện đó nữa.",
            "Yên tâm nha, mình không lưu chuyện đó lại đâu.",
            "Mình nghe rồi, từ giờ mình không ghi nhớ phần đó nữa nhé.",
        )
        say = {"forgot": forgot_say[self.version % len(forgot_say)],
               "stopped": stopped_say[self.version % len(stopped_say)]}.get(kind)
        return Heard(kind, tuple(changed), say, clear, self.version)

    def _match(self, target):
        """(drops, whether they are all that was meant) for a list of (field, value) or for the words of a story."""
        values = {f: (v if f in MANY else [v]) for f, v in self._facts.items() if v}
        if isinstance(target, list):
            drops = [("drop", f, value) for f, value in target
                     if any(value is None or value.casefold() == v.casefold() for v in values.get(f, []))]
            return drops, bool(drops)
        story = target.casefold()
        core = re.sub(r"^(?:(?:là|con|cái|món|về) )+", "", story)
        named = [(f, v) for f, held in values.items() for v in held
                 if f != "address" and re.search(r"(?<!\w)%s(?!\w)" % re.escape(v.casefold()), story)]
        drops = [("drop", f, v) for f, v in named]
        if any(f == "name" for f, _ in named):
            drops.append(("drop", "address", None))
        return drops, any(v.casefold() == core for _, v in named)

    def _refused(self, field, value):
        return self._stopped or field in self._blocked or field == "address" and "name" in self._blocked and value not in CALL_WORDS

    # across sessions: a protocol only, no store exists in the product
    def share_across_sessions(self, store=None, identity=None, consent=None):
        """`store` needs trusted(identity), valid(identity, consent), load, save and delete."""
        if store is None:
            raise Refused("no store that keeps people apart and can delete: memory stays in this session")
        if not identity or not store.trusted(identity):
            raise Refused("no trusted identity, a voice or a claimed name is not one")
        if consent is None or not store.valid(identity, consent):
            raise Refused("no valid consent")
        if self._stopped:
            raise Refused("the person asked not to be remembered in this session")
        self._shared, self.scope = (store, identity, consent), "consented"
        for field, stored in store.load(identity).items():
            for value in stored if field in MANY else [stored]:
                if field not in LABELS or self._refused(field, value) or (value, field == "name") in self._gone:
                    continue
                if field in MANY:
                    if value not in self._facts.get(field, []):
                        self._facts[field] = [*self._facts.get(field, []), value]
                        self._loaded.add((field, value))
                elif field not in self._facts:
                    self._facts[field] = value
                    self._loaded.add((field, value))
        self._changed()

    def _erase_shared(self):
        if self._shared:
            store, identity, _ = self._shared
            store.delete(identity)

    def _expire(self):
        """As soon as the consent is no longer valid, what came from the store is gone and so is the stored copy."""
        if not self._shared:
            return
        store, identity, consent = self._shared
        if store.valid(identity, consent):
            return
        self._erase_shared()
        self._shared, self.scope = None, "session"
        for field, value in self._loaded:
            self._gone.add((value, field == "name"))
            if field in MANY:
                self._facts[field] = [v for v in self._facts.get(field, []) if v != value]
            elif self._facts.get(field) == value:
                del self._facts[field]
        self._loaded.clear()
        self._changed()

    def _sync(self):
        self._expire()
        if not self._shared:
            return
        store, identity, _ = self._shared
        lasting = {k: v for k, v in self.facts().items() if k != "topic"}
        if lasting:
            store.save(identity, lasting)
        else:
            store.delete(identity)

    def _write(self, ops):
        if self._stopped and any(op != "drop" for op, _, _ in ops):
            return False
        done = self._apply(ops)
        if done:
            self._changed()
        return bool(done)

    def _apply(self, ops):
        done = []
        for op, field, value in ops:
            if op != "drop":  # said by the person now, so it no longer hangs on the consent
                self._loaded.discard((field, value))
            old = self._facts.get(field)
            many = field in MANY
            if op == "set":
                if old == value:
                    continue
                if old and field == "name":
                    self._gone.add((old, True))
                self._facts[field] = value
            elif op == "add":
                if value in (old or []):
                    continue
                other = "likes" if field == "dislikes" else "dislikes"
                if value in self._facts.get(other, []):
                    self._facts[other].remove(value)
                    done.append(other)
                self._facts[field] = [*(old or []), value]
            else:  # drop one value, or the whole field
                gone = [v for v in (old if many else [old]) if v and (value is None or v.casefold() == value.casefold())] if old else []
                if not gone:
                    continue
                if field != "address":  # "anh" or "chị" in a turn says nothing about this person
                    self._gone.update((v, field == "name") for v in gone)
                if many:
                    self._facts[field] = [v for v in old if v not in gone]
                else:
                    del self._facts[field]
            if op != "drop":  # told again, so no longer taken back
                self._gone.discard((value, field == "name"))
            done.append(field)
        return list(dict.fromkeys(done))

    def _changed(self, bump=True):
        self.version += bump
        self._derived.clear()
        self._sync()

    def _answer(self, what):
        self._expire()
        name, likes, dislikes = self._facts.get("name"), self._facts.get("likes"), self._facts.get("dislikes")
        parts = []
        if what in ("all", "name") and name:
            parts.append("bạn tên " + name)
        if what in ("all", "likes"):
            parts += ["bạn thích " + _and(likes)] if likes else []
            parts += ["bạn không thích " + _and(dislikes)] if dislikes else []
        if not parts:
            return {"name": "Bạn chưa cho mình biết tên.", "likes": "Bạn chưa kể bạn thích gì."}.get(what, "Mình chưa biết gì về bạn cả.")
        return "%s %s." % ("Bạn nói" if what == "name" else "Bạn kể", ", ".join(parts))


def _corrected(text, name):
    """(what is left to read, names said and taken back). `name` is the stored one."""
    if found := SLIP.search(text):
        old, new = _name(found["old"]), _name(found["new"])
        if old and old != new and (new or len(found["new"].split()) == 1):  # "nhầm đường rồi" takes nothing back
            middle = found["head"] + new + found["tail"] if new else ""
            return text[:found.start()] + middle + text[found.end():], [old]
    if name and (found := NOT_THAT.match(text)) and found["old"].casefold() == name.casefold() and (new := _name(found["new"])):
        return "mình tên là " + new + found["tail"], [name]
    return text, []


def _parse(text, name=None):
    """([[a clause as said, what it says to the memory, is it more than an opening word]], names taken back).
    A frame cancels statements, never a request."""
    text = text or ""
    text = re.sub(rf"^(?:ủa |à )?{SELF} nói (?:nhầm|lộn)[, ]+(?={SELF} tên\b)", "", text, flags=re.I)
    text = re.sub(rf"^({SELF} tên(?: là)? \w+(?: \w+){{0,3}}?), (?:em )?nhớ\b.*$", r"\1", text, flags=re.I)
    text = re.sub(rf"^({SELF} tên(?: là)? \w+(?: \w+){{0,3}}?), nhớ giùm\b.*$", r"\1", text, flags=re.I)
    text, slipped = _corrected(" ".join(unicodedata.normalize("NFC", text or "").split()), name)
    parts, sentence, frame, role = [], [], False, False
    for whole, clause, asks, ends in _clauses(text):
        said = clause.casefold()
        actions = list(_clause(clause, asks)) if clause else []
        if NOW.search(said):
            frame = False
        if frame or role:
            actions = [a for a in actions if not _about_self(a) and a[0] not in ("forget", "stop", "person")]
        elif clause and not actions:
            role = bool(ROLE.search(said))
            frame = bool(SUPPOSE.search(said) or PAST.search(said) or REPORT.search(said) and not OWN_WORDS.fullmatch(said))
        sentence.append([whole, actions, bool(clause)])
        if QUOTED.search(said):  # "..., mẹ nói vậy" reaches back over its sentence
            for part in sentence:
                part[1] = [a for a in part[1] if not _about_self(a)]
        if ends:
            parts, sentence, frame = parts + sentence, [], False
    return parts + sentence, slipped


def _about_self(action):
    kind, what = action
    return kind in ("set", "add", "drop") and what[0] != "topic"


def _clauses(text):
    """(as it was said, without what stands before it, is it a question, does the sentence end here)"""
    start = 0
    for cut in (*SPLIT.finditer(text), None):
        end, after = cut.span() if cut else (len(text), len(text))
        if clause := text[start:end].strip():
            yield text[start:after], LEAD.sub("", clause).strip(), "?" in text[end:after], bool(re.search(r"[.!?…]", text[end:after]))
        start = after


def _clause(clause, question):
    said = clause.casefold()
    order = re.sub(r"^bạn (?:(?:ơi|hãy) )?", "", said)  # "bạn" before a command; before a statement it is a friend
    if re.fullmatch(NEW_PERSON, said):
        yield "person", None
        return
    for what, pattern in ASK:
        if re.fullmatch(pattern, order):
            yield "ask", what
            return
    # forgetting is honoured even with a question mark: "quên tên mình đi được không?"
    if re.fullmatch(STOP_NAME, order):
        yield "stop", ("name", clause)
    elif re.fullmatch(STOP_ALL, order):
        yield "stop", (None, clause)
    elif re.fullmatch(FORGET_ALL, order) or re.fullmatch(EVERY, order):
        yield "forget", ("all", clause)
    elif re.fullmatch(FORGET_NAME, order):
        yield "forget", ([("name", None), ("address", None)], clause)
    elif re.fullmatch(FORGET_LIKES, order):
        yield "forget", ([("likes", None), ("dislikes", None)], clause)
    elif found := re.fullmatch(FORGET_LIKE, order):
        yield "forget", ([("likes", found["x"]), ("dislikes", found["x"])], clause)
    elif found := re.fullmatch(STOP_CALLING, order):
        value = None if found["x"] == "tên" else found["x"]
        yield "forget", ([("name", value), ("address", value)], clause)
    elif re.fullmatch(NEW_TOPIC, order):
        yield "drop", ("topic", None)
    elif _forgets(said, order):
        story = re.fullmatch(FORGET_STORY, order)
        yield "forget", (story["x"] if story else "", clause)
    elif not question:
        yield from _statement(clause, said)


def _forgets(said, order):
    """A request to forget something this memory may never have held."""
    if not any(re.fullmatch(p, order) for p in (*FORGET_THAT, FORGET_STORY)):
        return False
    # "bạn quên chuyện đó" without "đi" says that the robot forgot
    return not (re.match(r"bạn (?:quên|xóa|xoá)", said) and not re.fullmatch(rf".*{ORDER_END}", said))


def _statement(clause, said):
    """Name, address, likes and topic. Nothing here is read from a question."""
    if found := re.fullmatch(rf"(?:{SELF} không phải(?: là| tên| tên là)?|tên {SELF} không phải(?: là)?) (\w+(?: \w+){{0,3}}?)(?: đâu| nhé| mà| nha)*",
                             clause, re.IGNORECASE):
        yield "drop", ("name", found[1])  # only takes away, and only that very name
        return
    found = re.match(rf"(?:bạn )?(?:(?:cứ|hãy) )?(?:gọi|kêu) {SELF} (?:là|bằng) ", clause, re.IGNORECASE)
    if found:
        yield from _called(clause[found.end():])
        return
    found = re.match(rf"(?:{SELF}(?: thì)? tên(?: đầy đủ)?(?: là)? |tên (?:đầy đủ )?(?:của )?{SELF}(?: thì)? (?:là )?)", clause, re.IGNORECASE)
    if found:
        name, rest = _leading_name(clause[found.end():])
        if name and TAIL.match(rest):
            yield "set", ("name", name)
        return
    if found := re.fullmatch(rf"(?:sở thích (?:của )?{SELF}|món (?:ăn )?{SELF} (?:yêu )?thích(?: nhất)?) là (.+)", said):
        if value := _thing(found[1], clause):
            yield "add", ("likes", value)
        return
    found = re.fullmatch(rf"(?P<now>(?:(?:giờ|bây giờ|dạo này|hiện giờ|hiện tại|từ giờ|từ nay|nghĩ lại)(?: thì)? )*)"
                         rf"{SELF}(?: thì)?(?P<how>(?: (?:rất|cũng|thật sự|thực sự|hơi|siêu|cực kỳ|cực|vẫn|lại|giờ|bây giờ|dạo này))*)(?P<no> (?:không|chẳng|chả|hết)(?: còn)?)?"
                         r"(?: (?:rất|hề))? (?P<verb>yêu thích|thích|mê|khoái|ghét) (?P<x>.+)", said)
    if found:
        x, no = found["x"], (found["no"] or "").strip()
        if not no and (found["now"] or re.search(r"giờ|dạo này", found["how"])):
            return  # "giờ mình thích ..." may be a wish of this moment; only a change of mind is read with "giờ"
        if no:
            x = re.sub(r"(?:\s+(?:đâu|nữa|rồi))+$", "", x)
        value = _thing(x, clause)
        if value is None or no and found["verb"] == "ghét":
            return
        if no.startswith("hết"):
            yield "drop", ("likes", value)
        else:
            yield "add", ("dislikes" if no or found["verb"] == "ghét" else "likes", value)
        return
    if found := re.fullmatch(TOPIC, said):
        if value := _thing(found["x"], clause):
            yield "set", ("topic", value)


def _called(rest):
    """"gọi mình là anh", "... bằng chị Mai", "... là Lan nhé"."""
    words = rest.split()
    call = words[0].casefold() if words and words[0].casefold() in CALL_WORDS else None
    name, after = _leading_name(" ".join(words[1:]) if call else rest)
    if not TAIL.match(after):
        return
    if call:
        yield "set", ("address", call)
    if name:
        yield "set", ("name", name)
        if not call:
            yield "set", ("address", name)


def _leading_name(rest):
    """Up to four capitalised syllables at the start, and what follows them. Lower case is never taken for a name."""
    words, taken = rest.split(), []
    for word in words[:4]:
        if not (word.isalpha() and word[0].isupper() and word.casefold() not in NOT_NAMES):
            break
        taken.append(word)
    return " ".join(taken) or None, " ".join(words[len(taken):])


def _name(value):
    name, rest = _leading_name(unicodedata.normalize("NFC", str(value)))
    return name if not rest else None


def _thing(value, original=None):
    """A short thing that is liked or talked about, or None. `original` still has the capitals."""
    x = PARTICLES.sub("", unicodedata.normalize("NFC", str(value)).strip())
    words = x.split()
    if not 1 <= len(words) <= 5 or not all(w.isalpha() for w in words):
        return None
    lowered = x.casefold()
    if QUESTION.search(lowered) or OTHERS.search(lowered) or SENSITIVE.search(lowered) or CLAUSE_WORDS.search(lowered):
        return None
    if original:  # a capital inside the sentence is a name of someone or somewhere
        match = re.search(re.escape(x), original, re.IGNORECASE)
        if not match or any(w[0].isupper() for w in match[0].split()):
            return None
    return lowered


def _and(items):
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " và " + items[-1]
