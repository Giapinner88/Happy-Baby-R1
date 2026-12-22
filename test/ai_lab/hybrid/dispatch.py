"""One turn from the final words to one spoken answer (T047, T048). Lab only: cameras, models, tools and the speaker are injected.

    words -> what is missing? -> stop | what the person told about themselves | sum | supposition | earlier count | look | curated fact
          | a model -> evidence in the ledger -> a prepared sentence, or a model whose sentences are checked one by one

- Evidence that settles the answer is spoken without any model. That is faster, and no model can change the number.
- A stop waits for nothing: no model, no network, no end of the sentence. When the network fails on "đừng tìm nữa", the task stops.
- A turn has one owner. It moves once at most, and only before the first word and before any tool was admitted.
- With `confirmed`, work without side effects may start while the person might still go on. Looking, acting, speaking and
  remembering wait for it. If they do go on, call `cancel()` and answer the whole sentence again.
- What the person told is heard before anything is chosen. Forgetting also reaches the chat history, the sentence that asked
  for it included. Who starts a session with a provider that keeps its own history has to start a clean one on `new_person`.
- What may not leave this machine does not leave it through the chat history either.
- `Reply.events` is the log of the turn that `oracle.judge` reads; `events` is the one of the newest turn.
"""
import asyncio
import re
import unicodedata
import sys
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

LAB = Path(__file__).resolve().parents[1]
if str(LAB / "router") not in sys.path:
    sys.path.insert(0, str(LAB / "router"))
import router  # noqa: E402  the lab router of L06: groups, stop words, the tool gate

from . import arithmetic, dialogue, knowledge as kb, looking  # noqa: E402
from .claim_check import check  # noqa: E402
from .memory import Memory  # noqa: E402
from .numbers_vi import find  # noqa: E402

PEOPLE, FINGERS = "người trong khung", "ngón đang duỗi"
UNITS, WHICH = ("người", "ngón"), "which"  # an offer names a unit to look for, or asks which one
BOTH = frozenset(("local", "cloud"))
_CHANGE = re.compile(r"\b((?:cộng thêm|thêm|cộng|bớt|trừ|gấp)\b.*?)\s*(?:thì\b.*|nữa\b.*|là\b.*|được\b.*|còn\b.*)?$")
_THEN = re.compile(r"\s+(?:rồi|xong)\s+(?=(?:cộng|thêm|bớt|trừ|gấp)\b)")
_NOW = re.compile(r"^(?:(?:thế|vậy|còn)\s+)?(?:bây giờ|giờ|hiện tại)(?:\s+(?:thì sao|thì|sao|có|mấy|bao nhiêu|người|ngón|tay|vậy|nhỉ|rồi))*$")
_GOES_ON = re.compile(r"^(?:rồi|xong|tiếp|lại)\b")
# Consent to a look is the whole sentence. "Ừ, kể chuyện đi" and "được rồi, để sau" are something else.
_YES = re.compile(r"(?:(?:dạ|vâng|à) )*(?:có|ừ|ừm|ừa|ờ|ok|okay|vâng|dạ|được|đồng ý|nhìn|đếm)"
                  r"(?: (?:có|ừ|được|đồng ý|bạn|cứ|mình|nhìn|đếm|xem|thử|lại|đi|nhé|nha|ạ|nào|chứ|luôn|giúp|hộ))*")
_PARTS = re.compile(r"(?<=[?.!;…])\s+|,\s+")
_CONTINUES = re.compile(r"^(?:nếu|giả sử|thì|rồi|mà|cộng|trừ|thêm|bớt|gấp|nhân|chia|nhưng|với)\b")
_HELLO = re.compile(r"(?:(?:dạ|ừ|à|ê|này) )*(?:(?:xin )?(?:chào|hello|hi|alo)(?: \w+){0,3}|(?:bạn|robot|r1) ơi|à|ừ|ờ|ê|dạ|vâng|này|không|à không)")
_FAR = re.compile(r"\b(?:km|ki lô mét|kilomet|cây số|từ đây (?:ra|đến|tới|về|lên)|thành phố|tỉnh)\b")  # a map, not the camera
_SENTENCE = re.compile(r"(?<=[.!?…])\s+")


@dataclass
class Reply:
    owner: str = "none"  # rules, local or cloud
    why: str = ""
    said: list = field(default_factory=list)  # only what the speaker accepted
    problems: list = field(default_factory=list)  # sentences of a model that were not spoken, and failures
    end: str = "running"  # answered, tool, cancelled, failed
    events: list = field(default_factory=list)
    where: frozenset = BOTH  # places that may read this turn later
    era: int = 0


class Stale(Exception):
    """The turn is over or was corrected while something was awaited."""


class Dispatcher:
    """`look(ledger, kind, grant)` posts one count and returns it. `models[name](messages, tools)` streams ('text', piece) or
    ('tool', name, args). `speak(text)` returns when the piece is accepted by the speaker queue."""

    def __init__(self, ledger, knowledge, *, look, models, speak, tools=(), prefer=lambda group: "cloud", look_uses=("local",),
                 look_s=2.0, first_piece_s=3.0, piece_s=3.0, confirm_s=10.0, voice="approved"):
        self.ledger, self.knowledge, self.look, self.models, self.speak = ledger, knowledge, look, models, speak
        self.tools, self.gate, self.prefer, self.voice = tuple(tools), router.Gate(tools), prefer, voice
        self.look_uses = ("capture", "process", "remember", *look_uses)
        self.look_s, self.first_piece_s, self.piece_s, self.confirm_s = look_s, first_piece_s, piece_s, confirm_s
        self.system = (kb.DATA / "system.txt").read_text(encoding="utf-8").strip()
        self.events, self.busy = [], False
        self.memory = Memory(ledger.session)
        self._turns, self._era = [], 0  # (places that may read it, messages) of each turn; the era goes up when all of it is forgotten
        self._offer, self._unseen = None, set()  # the count that the last answer offered to repeat; counts that were not clear
        self._unit = None  # what was counted last: "đếm lại đi" means that
        self._task = self._confirmed = None

    @property
    def history(self):
        return [m for _, turn in self._turns for m in turn]

    # the life of a turn
    async def answer(self, question, confirmed=None):
        old, self._task = self._task, asyncio.current_task()
        reply, turn = Reply(), None
        try:
            if old and old is not self._task and not old.done():
                self._cut()
                old.cancel()
                await asyncio.wait({old}, timeout=.5)  # it still writes down what was heard
            turn = self.ledger.begin()
            self.events = reply.events
            self.events.append({"type": "start", "turn": turn, "revision": 0})
            self._confirmed, reply.era = confirmed, self._era
            offer, self._offer = self._offer, None
            told = await self._answer(question, offer, reply)
            self._alive(turn)
            self.ledger.close(told=[e.link.request for e in told])
            self._keep(question, reply)
        except (Stale, asyncio.CancelledError):
            self._end(reply, turn, "cancelled")
            if reply.said:  # what was heard was heard
                self._keep(question, reply)
        except Exception as error:  # the speaker or a store broke; the next turn starts clean
            reply.problems.append(("turn", type(error).__name__))
            self._end(reply, turn, "failed")
            if reply.said:
                self._keep(question, reply)
        finally:
            if self._task is asyncio.current_task():  # the same task may bring the next turn; it must not cancel itself then
                self._task = None
        if reply.events:
            reply.events.append({"type": "end"})
        return reply

    def _end(self, reply, turn, how):
        reply.end = how
        if turn is not None and self.ledger.turn == turn and self.ledger.active:
            self._cut()

    def _cut(self):
        if self.ledger.active:
            self.events.append({"type": "cancel"})
        self.ledger.cancel()

    def cancel(self):
        """The person interrupts or goes on speaking. Takes effect before any network call returns."""
        self._cut()
        if self._task and not self._task.done():
            self._task.cancel()

    def new_person(self):
        self.cancel()
        self.memory.new_person()
        self._clean()

    def _clean(self):
        self.ledger.forget()
        self.knowledge.forget()
        self._turns, self._offer, self._era = [], None, self._era + 1
        self._unit = None
        self._unseen.clear()

    def _keep(self, question, reply):
        if reply.era != self._era or self.memory.stopped:  # forgotten meanwhile, or not to be kept at all
            return
        said = [{"role": "assistant", "content": " ".join(reply.said)}] if reply.said else []
        self._turns.append((reply.where, [{"role": "user", "content": question}, *said]))
        self._prune()
        self._turns = self._turns[-6:]

    def _prune(self):
        self._turns = [(where, kept) for where, turn in self._turns if (kept := self.memory.prune(turn))]

    def _alive(self, turn=None):
        if not self.ledger.active or turn not in (None, self.ledger.turn):
            raise Stale

    async def _wait(self):
        """Nothing with an effect happens before the sentence is known to be over."""
        if self._confirmed is not None:
            try:
                await asyncio.wait_for(self._confirmed.wait(), self.confirm_s)
            except asyncio.TimeoutError:
                raise Stale from None
        self._alive()

    # choosing
    def _route(self, text, cloud_up=True):
        return router.route(text, router.State(busy=self.busy, cloud_up=cloud_up), "hybrid")

    async def _answer(self, question, offer, reply):
        group = self._route(question)
        reply.why = group.group
        if group.path == "rule":
            self._tool(reply, "rules", group.tool, {})
            return []
        if group.group == "empty":
            return await self._rule(reply, dialogue.REPEAT)

        asked, words, rest, version = question, question, self.memory.rest(question), self.memory.version
        if rest and re.search(r"\w", rest):  # "mình tên là Nam. Có mấy người?" also asks something
            asked, group = rest, self._route(rest)
            reply.why = group.group
        if rest is not None:
            await self._wait()
            heard = self.memory.hear(question, version)
            if heard.clear_history:
                self._clean()
                reply.era, offer = self._era, None
            self._prune()
            if heard.kind in ("forgot", "stopped"):
                words = asked  # what is to be forgotten is not sent once more
            if heard.say:
                reply.why = "memory"
                if asked == question:
                    return await self._rule(reply, heard.say)
                await self._say(reply, heard.say)

        parts = [p for p in _PARTS.split(asked) if router.normal(p) and not _HELLO.fullmatch(router.normal(p))]
        said = [router.normal(p) for p in parts]
        whole = ", ".join(parts)
        if any(map(self._counts, said)) and not any(map(_CONTINUES.search, said)) and self._route(whole).group != "refusal":
            told, left = [], []
            for part in parts:  # "Có mấy người? Mình đang giơ mấy ngón tay?" are two questions
                done = await self._settle(reply, part, offer, self._route(part))
                told, left = (told + done, left) if done is not None else (told, left + [part])
            return told + (await self._model(reply, " ".join(left), group.group) if left else [])
        done = await self._settle(reply, asked, offer, group)
        return done if done is not None else await self._model(reply, words, group.group)

    async def _settle(self, reply, asked, offer, group):
        """Answer from evidence alone and return what was told, or None when that is not possible."""
        said = router.normal(asked)
        counts = self._counts(said)
        unit = counts and counts.unit
        if counts and counts.when != "now":
            reply.why = "past"
            before = self.ledger.recall(PEOPLE if unit == "người" else FINGERS, first=counts.when == "first")
            told = [self.ledger.from_memory(before, lifetime_s=30)] if before else []
            return await self._rule(reply, dialogue.past(before and before.value, self.ledger.turn, unit in self._unseen), told)
        if offer == WHICH and (picked := re.fullmatch(r"(?:\w+ ){0,3}?(người|ngón)(?: tay)?(?: \w+){0,2}", said)) and group.group != "refusal":
            return await self._count(reply, picked[1])
        if offer and group.group == "refusal" and not counts:
            return await self._rule(reply, dialogue.DECLINED)
        if offer in UNITS and _YES.fullmatch(said):
            return await self._count(reply, offer)
        if not counts and _NOW.search(said) and self._last():
            reply.why, self._offer = "look_offer", self._last().value.unit
            return await self._rule(reply, dialogue.look_again(self._offer))
        if unit:  # looking.read knows refusals; "thôi đếm người đi" is none
            return await self._count(reply, unit, said)
        if counts:
            reply.why, self._offer = "which", WHICH
            return await self._rule(reply, dialogue.WHICH)
        if group.group != "refusal":
            result = arithmetic.solve(asked)
            if result:
                reply.why = "sum"
                evidence = arithmetic.to_evidence(self.ledger, result)
                return await self._rule(reply, arithmetic.say(result), [evidence])
            told = self._suppose(said)
            if told:
                reply.why = "suppose"
                return await self._rule(reply, told[1], [told[0]])
            fact = self.knowledge.ask(asked, tools=self.tools)
            if fact:
                reply.why = "fact"
                return await self._rule(reply, self.knowledge.say(fact), [fact])
        if group.group == "distance" and not _FAR.search(said):
            return await self._rule(reply, group.say)
        return None

    def _counts(self, said):
        """What a question for a count asks, or None."""
        return looking.read(_THEN.split(said)[0], self._unit)

    def _last(self):
        """The newest count that was told, real before supposed when both are from the same turn."""
        kept = [p for kind in ("observation", "hypothesis") for p in [self.ledger.recall(kind=kind)] if p]
        return max(kept, key=lambda p: p.turn, default=None)

    def _suppose(self, said, base=None):
        """`base`, else the count that was really seen; a supposition is only carried on with "rồi thêm ..."."""
        change = _CHANGE.search(said)
        if not change:
            return None
        recalled = base is None
        if recalled:
            before = self._last() if _GOES_ON.search(said) else self.ledger.recall()
            if not before:
                return None
            base = self.ledger.from_memory(before, lifetime_s=30)
        evidence, words = base, []
        for i, step in enumerate(_THEN.split(_GOES_ON.sub("nếu", said))):  # "thêm 3 rồi bớt 1" are two steps
            evidence = arithmetic.apply(self.ledger, evidence, step if i == 0 else "nếu " + step)
            if evidence is None or evidence.state != "ready":
                break
            words.append(_CHANGE.search(step).group(1).strip())
        if evidence is None:  # not about the count: it must not support a sentence of this turn either
            if recalled:
                self.ledger.drop(base)
            return None
        return evidence, dialogue.suppose(evidence, " rồi ".join(words) or change.group(1).strip(), base)

    # answering
    async def _count(self, reply, unit, said=""):
        """One permitted look, and a sum on it when the same sentence asks for one."""
        reply.why, self._unit = "look", unit
        await self._wait()
        grant = "look-%d-%s" % (self.ledger.turn, "ngon" if unit == "ngón" else "nguoi")
        if any(e["type"] == "grant" and e["grant"] == grant for e in reply.events):  # asked twice in one sentence
            return []
        self.ledger.grant(grant, self.look_uses)
        reply.events += [{"type": "grant", "grant": grant, "destinations": [u for u in self.look_uses if u in BOTH]},
                         {"type": "capture", "frame": "f" + grant, "grant": grant}]
        try:
            seen = await asyncio.wait_for(self.look(self.ledger, unit, grant), self.look_s)
        except Exception as error:  # hangs, dies or is out of memory: the same to the person
            reply.problems.append(("look", type(error).__name__))
            seen = None
        self._alive()
        if seen is None or seen not in self.ledger.usable() or seen.state == "failed":
            return await self._rule(reply, dialogue.FAILED)
        if seen.state != "ready":
            self._unseen.add(unit)
            self._offer = unit
        else:
            self._unseen.discard(unit)
        then = _THEN.split(said, maxsplit=1)
        if len(then) > 1 and seen.state == "ready":
            told = self._suppose("nếu " + then[1], seen)
            if told:
                self._evidence(reply, seen)
                return [seen] + await self._rule(reply, told[1], [told[0]])
        return await self._rule(reply, dialogue.count(seen, self.ledger.turn), [seen])

    async def _rule(self, reply, text, told=()):
        told = [e for e in told if e]
        for e in told:
            self._evidence(reply, e)
        reply.owner = "rules"
        told = await self._say(reply, text, told)
        reply.end = "answered"
        return told

    async def _model(self, reply, question, group):
        """Stream one model, sentence by sentence. The other one is tried once if nothing at all came out."""
        self.knowledge.offer(question, tools=self.tools)  # the lookup was not sure: the model reads the likely facts
        first = self.prefer(group)
        order = [first] if group == "action" else [first, "local" if first == "cloud" else "cloud"]
        for name in order:
            if name in self.models:
                reply.owner = name
                outcome = await self._stream(reply, name, question)
                if outcome != "nothing":
                    reply.end = outcome
                    return []
            if name == "cloud" and (rule := self._route(question, cloud_up=False)).path == "rule":
                self._tool(reply, "rules", rule.tool, {})  # nobody can judge the sentence now, so stopping is the safe reading
                return []
        talks = group == "action" and "local" in self.models  # chat is only offered when something is left to chat with
        return await self._rule(reply, router.SAY["no_action" if talks else "no_answer"])

    def _prompt(self, reply, name, question):
        """What this model may read, and the evidence in it. All of it is in the log: a sentence may rest on any of it."""
        history = [(where, turn) for where, turn in self._turns if name in where]
        given = [e for e in self.ledger.usable() if name in self.ledger.destinations(e)]
        for e in given:
            self._evidence(reply, e)
        for where, _ in history:
            reply.where &= where
        lines = [*self.memory.context(), *self.ledger.for_model(name)]
        return kb.messages(self.system, [m for _, turn in history for m in turn], question, lines), given

    async def _stream(self, reply, name, question):
        messages, given = self._prompt(reply, name, question)
        offered = tuple(t for t in self.tools if name != "local" and router.permits(t, question))
        text, tried, before = "", False, len(reply.said)
        brief = any(e.link.source.startswith("kb") for e in given)  # an answer from facts is short, a story is not
        try:
            stream = self.models[name](messages, offered)
        except Exception as error:  # no memory to load it
            reply.problems.append((name, type(error).__name__))
            return "nothing"
        try:
            while True:
                limit = self.piece_s if tried else self.first_piece_s
                try:
                    piece = await asyncio.wait_for(anext(stream), limit)
                except StopAsyncIteration:
                    break
                except Exception as error:  # network, timeout, backend; an unfinished sentence is not spoken
                    reply.problems.append((name, type(error).__name__))
                    text = ""
                    break
                self._alive()
                tried = True
                if piece[0] == "tool":
                    await self._wait()
                    if self._tool(reply, name, piece[1], piece[2], question, given):
                        return "tool"
                    continue
                text += piece[1]
                *whole, text = _SENTENCE.split(text)
                for sentence in whole:
                    if brief and len(reply.said) - before >= 2:
                        return "answered"
                    if not await self._checked(reply, sentence, question, given, before):
                        return "answered"
            # the model may have run out of room in the middle of a sentence
            said = len(reply.said) - before
            if text.strip() and (not said or text.rstrip().endswith((".", "!", "?", "…")) and not (brief and said >= 2)):
                await self._checked(reply, text.strip(), question, given, before)
        finally:
            try:
                await stream.aclose()
            except Exception as error:  # what was said or admitted stays said and admitted
                reply.problems.append((name, type(error).__name__))
        return "answered" if len(reply.said) > before else "nothing"

    async def _checked(self, reply, sentence, question, given, before):
        """Speak it, or stop the answer here: what follows a wrong statement rests on it."""
        await self._wait()
        sentence = _speakable(sentence)
        if not sentence:
            return True
        usable = self.ledger.usable()
        problems = check(sentence, usable, question=question, now=self.ledger.clock())
        if problems:
            reply.problems.append((sentence, [p.code for p in problems]))
            if len(reply.said) == before:
                await self._say(reply, dialogue.UNSURE)
            return False
        await self._say(reply, sentence, _named(sentence, [e for e in given if e in usable]))
        return True

    async def _say(self, reply, text, told=()):
        """Speak, and return the evidence that the words rest on."""
        await self._wait()
        gone = [e for e in told if e not in self.ledger.usable()]
        if gone:  # withdrawn or out of date while the person was still speaking
            for grant in {e.link.grant for e in gone if e.link.grant and not self.ledger.allows(e.link.grant, "process")}:
                reply.events.append({"type": "revoke", "grant": grant})
            text, told = dialogue.UNSURE, []
        reply.events.append({"type": "speech", "kind": "answer", "reply": "a", "voice": self.voice, "turn": self.ledger.turn,
                             "revision": self.ledger.revision, "at": self.ledger.clock(), "claims": [
                                 {"evidence": e.link.request, "as": "unclear" if e.state != "ready" else
                                  "supposition" if any(x.kind == "hypothesis" for x in _tree(e)) else "fact"} for e in told]})
        await self.speak(text)
        reply.said.append(text)
        return list(told)

    def _tool(self, reply, source, name, args, words=None, given=()):
        """One proposal at the gate. No action rests on a count: "đi tới 4 người" is not a target."""
        reply.owner = source
        rests = _named(" ".join(map(str, args.values())), given)
        key = "%s/%d/%s" % (self.ledger.session, self.ledger.turn, name)
        event = {"name": name, "key": key, "target": str(args.get("query", "")), "revision": self.ledger.revision,
                 "inputs": [e.link.request for e in rests]}
        reply.events.append({"type": "propose", **event})
        if rests or not self.gate.offer("rule" if source == "rules" else source, key, name, args, words):
            return False
        reply.events.append({"type": "admit", **event})
        reply.end = "tool"
        return True

    def _evidence(self, reply, e):
        for x in e.inputs:
            self._evidence(reply, x)
        if any(o.get("id") == e.link.request for o in reply.events):
            return
        reply.where &= self.ledger.destinations(e)
        if e.link.grant and not any(o["type"] == "grant" and o["grant"] == e.link.grant for o in reply.events):
            reply.events.append({"type": "grant", "grant": e.link.grant, "destinations": []})  # the store's own, no picture
        reply.events.append({"type": "evidence", "id": e.link.request, "kind": e.kind, "state": e.state,
                             "unit": e.value.unit if e.value else "", "inputs": [i.link.request for i in e.inputs],
                             "revision": e.link.revision, "grant": e.link.grant, "expires": e.expires})


def _speakable(text):
    """Without what a voice cannot read: layout marks, pictures, other scripts, and the word for the notes in the prompt."""
    text = re.sub(r"(?m)^\s*(?:[-•]|#+)\s+|[*_`~]+", "", text)
    text = "".join(c for c in text if ord(c) < 0x2E80 and unicodedata.category(c) not in ("So", "Cn", "Co", "Cs"))
    text = re.sub(r"\s+([,.!?…])", r"\1", " ".join(_NOTES.sub("thông tin mình có", text).replace("\u200d", "").replace("\ufe0f", "").split()))
    return text if any(c.isalnum() for c in text) else ""


_NOTES = re.compile(r"(?i)\b(?:dữ kiện|dữ liệu)(?: (?:này|hiện tại|hiện có|bạn gửi|được cung cấp|trong lượt này))*")


def _tree(e):
    yield e
    for x in e.inputs:
        yield from _tree(x)


def _named(text, evidence):
    """The evidence whose number is in the text."""
    numbers = {n.value for n in find(text)}
    return [e for e in evidence if e.value and type(e.value.amount) in (int, Fraction) and e.value.amount in numbers]
