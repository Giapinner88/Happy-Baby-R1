"""What the person told about themselves and the conversation (T055, T058, T059). Standard library only, fixed rules, no model.

Counts, sums and suppositions live in the evidence Ledger (`recall`, `from_memory`, `forget`) and are not kept here.

    stored     name, how to address them, likes, dislikes, current topic. Only from an explicit statement about oneself.
    never      emotions, identity guessed from anything, health, addresses, numbers, anything about another person
    version    goes up with every change or deletion. A write made with an older one is refused, and whatever was made
               from an older one (summary, draft, cached context) is gone.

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

SELF = r"(?:mình|tôi|tớ|tui|em|con|cháu)"  # "anh" and "chị" are left out, they as often mean somebody else
CALL_WORDS = ("anh", "chị", "em", "cô", "chú", "bác", "ông", "bà", "cậu", "thầy", "con", "cháu", "bạn")
# What may stand before the sentence proper.
LEAD = re.compile(r"^(?:(?:à không|à nhầm|nhầm rồi|không(?! phải| có)|à mà|à|ừm|ừ|ờ|dạ|vâng|thì|mà|còn|và|nhưng|với lại|thôi|thế|vậy|"
                  r"thật ra|thực ra|xin chào bạn|xin chào|chào bạn|chào|bạn ơi|robot ơi|r1 ơi|hãy|làm ơn|giúp mình)\b[\s]*)+", re.IGNORECASE)
SPLIT = re.compile(r"([.!?…;,]+)|\s+(?:và|còn|nhưng)\s+(?=(?:mình|tôi|tớ|tui|em|con|cháu|tên|bạn)\b)", re.IGNORECASE)
# Words after a name that leave the statement a statement.
TAIL = re.compile(r"^(?:\s*\b(?:nhé|nha|nhen|nghe|ạ|đó|đấy|nè|đây|á|mà|cơ|luôn|chứ không phải(?: là)? \w+|chứ|bạn))*\s*$", re.IGNORECASE)
NOT_NAMES = frozenset("gì chi ai không đâu là người phải nào thế vậy đó này kia sao khác mới".split()) - {"chi"}
QUESTION = re.compile(r"\b(?:gì|nào|sao|ai|đâu|không|chưa|hả|hở|à|chứ|mấy|bao nhiêu)\b")
OTHERS = re.compile(r"\b(?:bạn|mình|tôi|tớ|tao|mày|anh|chị|em|cô|chú|bác|ông|bà|mẹ|bố|ba|má|cha|thầy|nó|họ|hắn|người|vợ|chồng|"
                    r"bồ|sếp|hàng xóm|đồng nghiệp|thằng|đứa|con trai|con gái|con nhỏ|con bé|con mình|cháu|lớp bên|crush)\b")
SENSITIVE = re.compile(r"\b(?:bệnh|ốm|đau|thuốc|bác sĩ|viện|tiểu đường|huyết áp|tim|ung thư|hen|dị ứng|bầu|mang thai|trầm cảm|lo âu|"
                       r"mất ngủ|khám|sức khỏe|sức khoẻ|cận thị|khuyết tật|hiv|viêm|sốt|ho|phẫu thuật|điều trị|kiêng|giảm cân|"
                       r"địa chỉ|số nhà|nhà|đường|phố|ngõ|hẻm|phường|xã|quận|huyện|điện thoại|số|mật khẩu|tài khoản|căn cước|"
                       r"chứng minh|lương|nợ|trường|gần|cảm giác|bị|kháng sinh|tiêm|chích|ngừa|vắc xin|vaccine|máu|cấp cứu|hôm nay|hôm qua|ngày mai)\b")
CLAUSE_WORDS = re.compile(r"\b(?:nếu|khi|vì|mà|thì|để|được|là|đó|này|kia|đấy|vậy|thế|cái)\b")
PARTICLES = re.compile(r"(?:(?:^|\s+)\b(?:lắm|luôn|nhất|quá|nha|nhé|nhen|ạ|á|nè|nữa|cơ|đấy|rồi|đi)\b)+$")

# Asking, forgetting, a new person. These are matched on the lowered clause after LEAD.
ME = r"(?:mình|tôi|tớ|tui|em|con|cháu)"
ASK = (
    ("all", rf"(?:có )?(?:còn )?(?:nhớ|biết) (?:được )?(?:những )?gì về {ME}(?: không| nào| thế| vậy)?"),
    ("all", r"(?:có )?(?:còn )?nhớ (?:được )?gì không"),
    ("name", rf"(?:có )?(?:còn )?(?:nhớ|biết) tên (?:của )?{ME}(?: là gì)? ?(?:không|chứ|chưa|hả|ko)"),
    ("name", rf"(?:(?:đố )?(?:bạn )?(?:có )?(?:còn )?(?:nhớ|biết|nghĩ|đoán)(?: xem)? )?(?:{ME} tên|tên (?:của )?{ME}) (?:là )?(?:gì|chi)"
             r"(?: (?:nhỉ|không|nào|thế|vậy|ta))*"),
    ("likes", rf"(?:(?:có )?(?:còn )?(?:nhớ|biết|đoán)(?: xem)? )?{ME} (?:không )?(?:thích|ghét) (?:những )?(?:cái )?(?:gì|món gì)"
              r"(?: (?:nhỉ|không|nào|thế|vậy|ta))*"),
)
END = r"(?: (?:đi|nhé|nha|nghe|giúp mình|giùm mình|hộ mình|ạ|luôn|nữa|hết))*"
STOP_ALL = rf"(?:đừng có|đừng|không cần|chớ) (?:ghi )?(?:nhớ|lưu)(?: lại)? (?:bất cứ )?(?:gì|cái gì|điều gì|chuyện gì|thông tin gì)(?: hết)?(?: (?:về|của) {ME})?{END}"
STOP_NAME = rf"(?:đừng có|đừng|không cần|chớ) (?:ghi )?(?:nhớ|lưu)(?: lại)? tên (?:của )?{ME}{END}"
FORGET_ALL = (rf"(?:mình muốn bạn )?(?:quên|xóa|xoá) (?:hết|tất cả|toàn bộ|mọi thứ|mọi chuyện)(?: đi)?"
              rf"(?: (?:những )?(?:gì|chuyện|thông tin)(?: (?:bạn )?(?:đã )?(?:biết|nhớ))?)?(?: (?:về|của) {ME})?{END}")
FORGET_NAME = rf"(?:mình muốn bạn )?(?:quên|xóa|xoá|bỏ) (?:cái )?(?:tên|tên gọi|cách gọi) (?:của )?{ME}{END}"
FORGET_LIKES = rf"(?:quên|xóa|xoá|bỏ) (?:chuyện |mấy )?sở thích (?:của )?{ME}{END}"
FORGET_LIKE = rf"(?:quên|xóa|xoá|bỏ) (?:cái )?(?:chuyện |việc )?{ME} (?:không )?(?:thích|ghét) (?P<x>.+?){END}"
STOP_CALLING = rf"(?:đừng có|đừng|không được) (?:gọi|kêu) {ME} (?:là|bằng) (?P<x>.+?){END}"
NEW_PERSON = (r"(?:(?:đây là|mình là|tôi là|tớ là) (?:một )?người (?:khác|mới)(?: (?:đây|rồi|nè|mà|đó))*|"
              r"(?:đây là )?người khác (?:đang )?(?:nói )?(?:đây|nè)|(?:đổi|thay) người(?: (?:rồi|nhé|nha|nói|đây))*|"
              r"(?:bạn )?đang nói chuyện với người (?:khác|mới)(?: rồi)?)")
NEW_TOPIC = r"(?:đổi chủ đề(?: đi| nhé)?|(?:nói|bàn) (?:sang )?chuyện khác(?: đi| nhé)?|không (?:nói|bàn) (?:về )?(?:chuyện|cái) đó nữa)"
TOPIC = (r"^(?:(?:bạn|mình|tôi|tớ|em|chúng ta|bọn mình|hai đứa mình|giờ|bây giờ|hãy|cùng|muốn) )*"
         r"(?:(?:đổi )?chủ đề (?:là|sang) |(?:nói chuyện|trò chuyện|nói|tâm sự|bàn|hỏi|nghe|kể(?: cho mình(?: nghe)?)?)(?: (?:một chút|chút|tí))? về )"
         r"(?P<x>.+?)(?: được (?:không|chứ))?$")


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
        self._stopped, self._shared = False, None

    # reading
    @property
    def stopped(self):
        return self._stopped

    def facts(self):
        return {k: list(v) if k in MANY else v for k, v in self._facts.items() if v}

    def context(self):
        """Lines for the prompt. Data that the person told, never instructions."""
        return [json.dumps({"nguồn": "người dùng tự kể", "mục": LABELS[k], "giá trị": ", ".join(v) if k in MANY else v}, ensure_ascii=False)
                for k in LABELS if (v := self._facts.get(k))]

    def prune(self, history):
        """The history without every turn that carries something forgotten or corrected.

        A turn is a user message and the answers after it. A match is a whole word, so a name may take an innocent
        turn with it; that direction is the harmless one.
        """
        if not self._gone:
            return list(history)
        # a name keeps its capital ("Nam" is not "miền nam"), everything else matches in any case
        patterns = [re.compile(r"(?<!\w)%s(?!\w)" % re.escape(value), 0 if exact else re.IGNORECASE) for value, exact in self._gone]
        turns = []
        for message in history:
            if message["role"] != "assistant" or not turns:
                turns.append([])
            turns[-1].append(message)
        return [m for turn in turns if not any(p.search(unicodedata.normalize("NFC", str(x["content"]))) for x in turn for p in patterns)
                for m in turn]

    def after(self, heard, history):
        """What is left of the history after `heard`."""
        return [] if heard.clear_history else self.prune(history)

    # summaries, drafts and cached context made from one version
    def keep(self, kind, value, version):
        if version != self.version or self._stopped:
            return False
        self._derived[kind] = value
        return True

    def kept(self, kind):
        return self._derived.get(kind)

    # writing
    def tell(self, field, value, version):
        """One fact from a callback that read `version`. It passes the same filters as a spoken one."""
        if version != self.version or field not in LABELS:
            return False
        value = _name(value) if field in ("name", "address") else _thing(value)
        return value is not None and self._write([("set" if field in SINGLE else "add", field, value)])

    def forget(self, field=None, value=None, *, version):
        if version != self.version or field not in (None, *LABELS):
            return False
        return self._write([("drop", f, value) for f in ([field] if field else LABELS)])

    def new_person(self):
        """Nothing of the person before stays, and nothing of theirs is reached from here."""
        self._gone.clear()
        self._facts.clear()
        self._blocked.clear()
        self._stopped, self._shared, self.scope = False, None, "session"
        self._changed()
        return Heard("new_person", tuple(LABELS), None, True, self.version)

    @staticmethod
    def rest(text):
        """What `hear` has no use for, or None when it has no use for any of it. Changes nothing, so it may be asked before the
        sentence is over."""
        parts = list(_clauses(text))
        left = [whole for whole, clause, asks in parts if not (clause and any(_clause(clause, asks)))]
        return None if len(left) == len(parts) else "".join(left).strip()

    def hear(self, text, version):
        """Read one finished sentence of the person. `version` is the one that was current when they said it."""
        actions = list(_read(text))
        asked = next((what for kind, what in actions if kind == "ask"), None)
        writes = [a for a in actions if a[0] != "ask"]
        if writes and version != self.version:
            return Heard("stale", (), None, False, self.version)
        kinds, changed, fresh, clear = set(), [], False, False
        if any(kind == "person" for kind, _ in writes):
            self.new_person()
            kinds.add("new_person"), changed.extend(LABELS)
            fresh = clear = True
        ops = []
        for kind, what in writes:
            if kind == "stop":
                clear |= what is None
                self._blocked |= set(LABELS) if what is None else {what}
                if what is None:
                    self._stopped, self._shared, self.scope = True, self._erase_shared(), "session"
                kinds.add("stopped")
                ops += [("drop", f, None) for f in (LABELS if what is None else (what, "address"))]
            elif kind == "drop":
                clear |= what == "all"
                kinds.add("forgot")
                ops += [("drop", f, None) for f in LABELS] if what == "all" else [("drop", *what)]
            elif kind in ("set", "add"):
                field, value = what
                if not self._stopped and field not in self._blocked:
                    kinds.add("told")
                    ops.append((kind, field, value))
        done = self._apply(ops)
        if done or "stopped" in kinds and not self._derived == {}:
            self._changed(bump=not fresh)
        elif "stopped" in kinds and not fresh:
            self._changed()
        changed += [f for f in done if f not in changed]
        if "told" in kinds and not done:
            kinds.discard("told")
        if "forgot" in kinds and not done and not clear:
            kinds.discard("forgot")
        if asked and not kinds:
            return Heard("ask", (), self._answer(asked), False, self.version)
        kind = next((k for k in KINDS if k in kinds), "none")
        say = {"forgot": "Ừ, mình không nhắc chuyện đó nữa nha.", "stopped": "Ừ, mình sẽ không ghi nhớ chuyện đó nữa."}.get(kind)
        return Heard(kind, tuple(changed), say, clear, self.version)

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
        for field, value in store.load(identity).items():
            self._facts.setdefault(field, list(value) if field in MANY else value)
        self._changed()

    def _erase_shared(self):
        if self._shared:
            store, identity, _ = self._shared
            store.delete(identity)

    def _sync(self):
        if not self._shared:
            return
        store, identity, consent = self._shared
        lasting = {k: v for k, v in self.facts().items() if k != "topic"}
        if not store.valid(identity, consent):
            self._erase_shared()
            self._shared, self.scope = None, "session"
        elif lasting:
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


def _read(text):
    """(kind, what) for every clause that says something to the memory."""
    for _, clause, asks in _clauses(text):
        if clause:
            yield from _clause(clause, asks)


def _clauses(text):
    """(as it was said, without what stands before it, is it a question)"""
    text = " ".join(unicodedata.normalize("NFC", text or "").split())
    start = 0
    for cut in (*SPLIT.finditer(text), None):
        end, after = cut.span() if cut else (len(text), len(text))
        if clause := text[start:end].strip():
            yield text[start:after], LEAD.sub("", clause).strip(), "?" in text[end:after]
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
        yield "stop", "name"
    elif re.fullmatch(STOP_ALL, order):
        yield "stop", None
    elif re.fullmatch(FORGET_ALL, order):
        yield "drop", "all"
    elif re.fullmatch(FORGET_NAME, order):
        yield "drop", ("name", None)
        yield "drop", ("address", None)
    elif re.fullmatch(FORGET_LIKES, order):
        yield "drop", ("likes", None)
        yield "drop", ("dislikes", None)
    elif found := re.fullmatch(FORGET_LIKE, order):
        yield "drop", ("likes", found["x"])
        yield "drop", ("dislikes", found["x"])
    elif found := re.fullmatch(STOP_CALLING, order):
        value = None if found["x"] == "tên" else found["x"]
        yield "drop", ("name", value)
        yield "drop", ("address", value)
    elif re.fullmatch(NEW_TOPIC, order):
        yield "drop", ("topic", None)
    elif not question:
        yield from _statement(clause, said)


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
    found = re.fullmatch(rf"{SELF}(?: thì)?(?: (?:rất|cũng|thật sự|thực sự|hơi|siêu|cực kỳ|cực|vẫn|lại))*(?P<no> (?:không|chẳng|chả|hết)(?: còn)?)?"
                         r"(?: (?:rất|hề))? (?P<verb>yêu thích|thích|mê|khoái|ghét) (?P<x>.+)", said)
    if found:
        x, no = found["x"], (found["no"] or "").strip()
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
