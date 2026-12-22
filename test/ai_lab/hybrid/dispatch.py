"""One turn from the final words to one spoken answer (T047, T048). Lab only: cameras, models, tools and the speaker are injected.

    words -> what is missing? -> stop | what the person told about themselves | sum | supposition | earlier count | look | curated fact | a model
          -> evidence in the ledger -> a prepared sentence, or a model whose sentences are checked one by one

- Evidence that settles the answer is spoken without any model. That is faster, and no model can change the number.
- A turn has one owner. It moves once at most, and only before the first word and before any tool was admitted.
- With `confirmed`, work without side effects may start while the person might still go on. Looking, acting, speaking and
  remembering wait for it. If they do go on, call `cancel()` and answer the whole sentence again.
- What the person told is heard before anything is chosen. Forgetting also reaches the chat history, the sentence that asked
  for it included. Who starts a session with a provider that keeps its own history has to start a clean one on `new_person`.
- `events` is the log that `oracle.judge` reads.
"""
import asyncio
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

LAB = Path(__file__).resolve().parents[1]
if str(LAB / "router") not in sys.path:
    sys.path.insert(0, str(LAB / "router"))
import router  # noqa: E402  the lab router of L06: groups, stop words, the tool gate

from . import arithmetic, dialogue, knowledge as kb  # noqa: E402
from .claim_check import check  # noqa: E402
from .memory import Memory  # noqa: E402

PEOPLE, FINGERS = "người trong khung", "ngón đang duỗi"
_COUNT = re.compile(r"\b(?:mấy|bao nhiêu)\s+(người|bạn|ngón(?:\s+tay)?)\b|\bđếm\s+(?:\w+\s+){0,3}?(người|ngón(?:\s+tay)?)\b")
# Any other word ("mấy người mặc áo đỏ", "gia đình bạn có mấy người") makes it a different question.
_PLAIN = frozenset("""có thấy bạn mình đang giơ duỗi xòe đưa ở đây trong khung hình trước mặt đếm giúp xem bây giờ hiện tại vậy thế nhỉ hả ạ nhé
    tất cả tổng cộng cho nhìn thử là được không robot ơi này nè đi với hết r1 lên tay ngón người coi lại nào rồi mấy bao nhiêu""".split())
_CHANGE = re.compile(r"\b((?:cộng thêm|thêm|cộng|bớt|trừ|gấp)\b.*?)\s*(?:thì\b.*|nữa\b.*|là\b.*|được\b.*|còn\b.*)?$")
_THEN = re.compile(r"\s+(?:rồi|xong)\s+(?=(?:cộng|thêm|bớt|trừ|gấp)\b)")
_BEFORE = re.compile(r"\b(?:lúc nãy|hồi nãy|khi nãy|vừa nãy|ban nãy|lúc trước)\b")
_NOW = re.compile(r"^(?:(?:thế|vậy|còn)\s+)?(?:bây giờ|giờ|hiện tại)(?:\s+(?:thì sao|thì|sao|có|mấy|bao nhiêu|người|ngón|tay|vậy|nhỉ|rồi))*$")
_GOES_ON = re.compile(r"^(?:rồi|xong|tiếp|lại)\b")
_YES = re.compile(r"^(?:dạ |vâng |à )?(?:có|ừ|ừm|ờ|ok|vâng|dạ|được|đồng ý)\b(?!.*\b(?:không|đừng|thôi)\b)")
_SENTENCE = re.compile(r"(?<=[.!?…])\s+")


@dataclass
class Reply:
    owner: str = "none"  # rules, local or cloud
    why: str = ""
    said: list = field(default_factory=list)
    problems: list = field(default_factory=list)  # sentences of a model that were not spoken
    end: str = "running"  # answered, tool, cancelled


class Stale(Exception):
    """The turn is over or was corrected while something was awaited."""


class Dispatcher:
    """`look(ledger, kind, grant)` posts one count and returns it. `models[name](messages, tools)` streams ('text', piece) or
    ('tool', name, args). `speak(text)` returns when the piece is accepted by the speaker queue."""

    def __init__(self, ledger, knowledge, *, look, models, speak, tools=(), prefer=lambda group: "cloud", look_uses=("local",),
                 look_s=2.0, first_piece_s=3.0, piece_s=3.0, voice="approved"):
        self.ledger, self.knowledge, self.look, self.models, self.speak = ledger, knowledge, look, models, speak
        self.tools, self.gate, self.prefer, self.voice = tuple(tools), router.Gate(tools), prefer, voice
        self.look_uses = ("capture", "process", "remember", *look_uses)
        self.look_s, self.first_piece_s, self.piece_s = look_s, first_piece_s, piece_s
        self.system = (kb.DATA / "system.txt").read_text(encoding="utf-8").strip()
        self.history, self.events, self.busy = [], [], False
        self.memory = Memory(ledger.session)
        self._offer = None  # the count that the last answer offered to repeat
        self._task = self._confirmed = None

    # the life of a turn
    async def answer(self, question, confirmed=None):
        if self._task and not self._task.done():
            self.cancel()
        turn = self.ledger.begin()
        self.events = [{"type": "start", "turn": turn, "revision": 0}]
        self._confirmed, reply = confirmed, Reply()
        self._task = asyncio.current_task()
        offer, self._offer = self._offer, None
        try:
            told = await self._answer(question, offer, reply)
            self._alive(turn)
            self.ledger.close(told=[e.link.request for e in told])
            self._keep(question, reply)
        except (Stale, asyncio.CancelledError):
            reply.end = "cancelled"
            if self.ledger.turn == turn and self.ledger.active:
                self.cancel(running=False)
            if reply.said:  # what was heard was heard
                self._keep(question, reply)
        finally:
            if self._task is asyncio.current_task():  # the same task may bring the next turn; it must not cancel itself then
                self._task = None
        self.events.append({"type": "end"})
        return reply

    def cancel(self, running=True):
        """The person interrupts or goes on speaking. Takes effect before any network call returns."""
        if self.ledger.active:
            self.events.append({"type": "cancel"})
        self.ledger.cancel()
        if running and self._task and not self._task.done():
            self._task.cancel()

    def new_person(self):
        self.cancel()
        self.memory.new_person()
        self._clean()

    def _clean(self):
        self.ledger.forget()
        self.knowledge.forget()
        self.history, self._offer = [], None

    def _keep(self, question, reply):
        said = [{"role": "assistant", "content": " ".join(reply.said)}] if reply.said else []
        self.history = self.memory.prune([*self.history, {"role": "user", "content": question}, *said])[-12:]

    def _alive(self, turn=None):
        if not self.ledger.active or turn not in (None, self.ledger.turn):
            raise Stale

    async def _wait(self):
        """Nothing with an effect happens before the sentence is known to be over."""
        if self._confirmed is not None:
            await self._confirmed.wait()
        self._alive()

    # choosing
    async def _answer(self, question, offer, reply):
        said = router.normal(question)
        group = router.route(question, router.State(busy=self.busy), "hybrid")
        asked, rest, version = question, self.memory.rest(question), self.memory.version
        if group.path != "rule" and rest and re.search(r"\w", rest):  # "mình tên là Nam. Có mấy người?" also asks something
            asked, said = rest, router.normal(rest)
            group = router.route(rest, router.State(busy=self.busy), "hybrid")
        reply.why = group.group
        if group.path == "rule":
            await self._wait()
            self._tool(reply, "rules", group.tool, {})
            return []
        if group.group == "empty":
            return await self._rule(reply, dialogue.REPEAT)

        if rest is not None:
            await self._wait()
            heard = self.memory.hear(question, version)
            if heard.clear_history:
                self._clean()
                offer = None
            self.history = self.memory.prune(self.history)
            if heard.say:
                reply.why = "memory"
                if asked == question:
                    return await self._rule(reply, heard.say)
                await self._say(reply, heard.say)

        unit = self._counts(said)
        if _BEFORE.search(said) and unit:
            reply.why = "past"
            before = self.ledger.recall(PEOPLE if unit == "người" else FINGERS)
            told = [self.ledger.from_memory(before, lifetime_s=30)] if before else []
            return await self._rule(reply, dialogue.past(before and before.value, self.ledger.turn), told)
        if offer and _YES.search(said):
            return await self._count(reply, offer)
        if offer and group.group == "refusal":
            return await self._rule(reply, dialogue.DECLINED)
        if not unit and _NOW.search(said) and self._last():
            reply.why, self._offer = "look_offer", self._last().value.unit
            return await self._rule(reply, dialogue.look_again(self._offer))
        if group.group != "refusal":
            if unit:
                return await self._count(reply, unit, said)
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
        if group.path == "fixed" and group.group == "distance":
            return await self._rule(reply, group.say)
        return await self._model(reply, question, group.group)

    def _counts(self, said):
        """The unit of a plain question for a count, or None."""
        found = _COUNT.search(_THEN.split(said)[0])
        if not found:
            return None
        rest = _BEFORE.sub(" ", _THEN.split(said)[0]).split()
        if not set(rest) <= _PLAIN | {"lúc", "nãy"}:
            return None
        return "ngón" if "ngón" in (found.group(1) or found.group(2)) else "người"

    def _last(self):
        """The newest count that was told, real before supposed when both are from the same turn."""
        kept = [p for kind in ("observation", "hypothesis") for p in [self.ledger.recall(kind=kind)] if p]
        return max(kept, key=lambda p: p.turn, default=None)

    def _suppose(self, said, base=None):
        """`base`, else the count that was really seen; a supposition is only carried on with "rồi thêm ..."."""
        change = _CHANGE.search(said)
        if not change:
            return None
        if base is None:
            before = self._last() if _GOES_ON.search(said) else self.ledger.recall()
            if not before:
                return None
            base = self.ledger.from_memory(before, lifetime_s=30)
        evidence = arithmetic.apply(self.ledger, base, _GOES_ON.sub("nếu", said))
        return evidence and (evidence, dialogue.suppose(evidence, change.group(1).strip()))

    # answering
    async def _count(self, reply, unit, said=""):
        """One permitted look, and a sum on it when the same sentence asks for one."""
        reply.why = "look"
        await self._wait()
        grant = "look-%d" % self.ledger.turn
        self.ledger.grant(grant, self.look_uses)
        self.events.append({"type": "grant", "grant": grant, "destinations": [u for u in self.look_uses if u in ("local", "cloud")]})
        self.events.append({"type": "capture", "frame": "f" + grant, "grant": grant})
        try:
            seen = await asyncio.wait_for(self.look(self.ledger, unit, grant), self.look_s)
        except asyncio.TimeoutError:
            seen = None
        self._alive()
        if seen is None or seen not in self.ledger.usable():
            return await self._rule(reply, dialogue.FAILED)
        then = _THEN.split(said)
        if len(then) > 1 and seen.state == "ready":
            told = self._suppose("nếu " + then[1], seen)
            if told:
                self._evidence(seen)
                return [seen] + await self._rule(reply, told[1], [told[0]])
        return await self._rule(reply, dialogue.count(seen, self.ledger.turn), [seen])

    async def _rule(self, reply, text, told=()):
        told = [e for e in told if e]
        for e in told:
            self._evidence(e)
        reply.owner = "rules"
        await self._say(reply, text, told)
        reply.end = "answered"
        return told

    async def _model(self, reply, question, group):
        """Stream one model, sentence by sentence. The other one is tried once if nothing at all came out."""
        first = self.prefer(group)
        order = [first] if group == "action" else [first, "local" if first == "cloud" else "cloud"]
        for name in [n for n in order if n in self.models]:
            reply.owner = name
            messages = kb.messages(self.system, self.history, question, [*self.memory.context(), *self.ledger.for_model(name)])
            outcome = await self._stream(reply, name, messages, question)
            if outcome != "nothing":
                reply.end = outcome
                return []
        return await self._rule(reply, router.SAY["no_action" if group == "action" else "no_answer"])

    async def _stream(self, reply, name, messages, question):
        stream, text, tried, before = self.models[name](messages, self.tools), "", False, len(reply.said)
        try:
            while True:
                limit = self.piece_s if tried else self.first_piece_s
                try:
                    piece = await asyncio.wait_for(anext(stream), limit)
                except (StopAsyncIteration, asyncio.CancelledError) as over:
                    if isinstance(over, asyncio.CancelledError):
                        raise
                    break
                except Exception as error:  # network, timeout, backend; an unfinished sentence is not spoken
                    reply.problems.append((name, type(error).__name__))
                    text = ""
                    break
                self._alive()
                tried = True
                if piece[0] == "tool":
                    if self._confirmed is not None:
                        await self._wait()
                    if self._tool(reply, name, piece[1], piece[2]):
                        return "tool"
                    continue
                text += piece[1]
                *whole, text = _SENTENCE.split(text)
                for sentence in whole:
                    if not await self._checked(reply, sentence, question):
                        return "answered"
            if text.strip():
                await self._checked(reply, text.strip(), question)
        finally:
            await stream.aclose()
        return "answered" if len(reply.said) > before else "nothing"

    async def _checked(self, reply, sentence, question):
        """Speak it, or stop the answer here: what follows a wrong statement rests on it."""
        problems = check(sentence, self.ledger.usable(), question=question, now=self.ledger.clock())
        if problems:
            reply.problems.append((sentence, [p.code for p in problems]))
            if not reply.said:
                await self._say(reply, dialogue.UNSURE)
            return False
        await self._say(reply, sentence)
        return True

    async def _say(self, reply, text, told=()):
        await self._wait()
        self.events.append({"type": "speech", "kind": "answer", "reply": "a", "voice": self.voice, "turn": self.ledger.turn,
                            "revision": self.ledger.revision, "at": self.ledger.clock(), "claims": [
                                {"evidence": e.link.request, "as": "unclear" if e.state != "ready" else
                                 "supposition" if e.kind == "hypothesis" else "fact"} for e in told]})
        reply.said.append(text)
        await self.speak(text)

    def _tool(self, reply, source, name, args):
        reply.owner = source
        key = "%s/%d/%s" % (self.ledger.session, self.ledger.turn, name)
        event = {"name": name, "key": key, "target": str(args.get("query", "")), "revision": self.ledger.revision, "inputs": []}
        self.events.append({"type": "propose", **event})
        if not self.gate.offer(source, key, name, args):
            return False
        self.events.append({"type": "admit", **event})
        reply.end = "tool"
        return True

    def _evidence(self, e):
        for x in (*e.inputs, e):
            if not any(o.get("id") == x.link.request for o in self.events):
                if x.link.grant and not any(o["type"] == "grant" and o["grant"] == x.link.grant for o in self.events):
                    self.events.append({"type": "grant", "grant": x.link.grant, "destinations": []})  # the store's own, no picture
                self.events.append({"type": "evidence", "id": x.link.request, "kind": x.kind, "state": x.state,
                                    "unit": x.value.unit if x.value else "", "inputs": [i.link.request for i in x.inputs],
                                    "revision": x.link.revision, "grant": x.link.grant, "expires": x.expires})
