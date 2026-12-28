"""The voice without OpenAI: nothing ends, nothing is forgotten, and orders still go the usual way. See voice/hb_voice/link.py."""
import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest
import websockets
from test_local_words import rig_with
from test_turn_taking import check

from hb_voice import inner_text, link, sayings, talk_models

GONE = websockets.ConnectionClosedError(None, None)


class Wire:
    """One connection to the fake server. `net.up = False` cuts it, `net.silent = True` lets it take everything and say nothing."""

    def __init__(self, net):
        self.net, self.queue, self.open = net, asyncio.Queue(), True
        net.server.queue = self.queue
        net.server.active = None
        net.server.items.clear()
        net.server.buffer.clear()
        net.server.emit("session.created", session={})

    def __aiter__(self):
        return self

    async def __anext__(self):
        while True:
            if not self.net.up or not self.open:
                raise GONE
            if self.net.silent or self.queue.empty():
                await asyncio.sleep(0.002)
                continue
            return self.queue.get_nowait()

    async def send(self, text):
        if not self.net.up or not self.open:
            raise GONE
        if not self.net.silent:
            await self.net.server.send(text)

    async def close(self):
        self.open = False


class Net:
    def __init__(self, rig, up=True):
        self.server, self.up, self.silent, self.count = rig.server, up, False, 0

    async def connect(self, **_):
        if not self.up:
            raise OSError("no route to host")
        self.count += 1
        return Wire(self)


@asynccontextmanager
async def voice(rig, *, up=True):
    net = Net(rig, up)
    rig.connect = net.connect
    with patch.multiple(link, FIRST_S=0.05, ACK_S=0.3, RETRY_S=0.02, RETRY_MAX_S=0.05):
        async with rig.run():
            yield net
            await rig.settle(0.05)
            assert rig.errors == [] and not rig.llm._disconnecting


def go(rig, story, **kwargs):
    async def all_of_it():
        async with voice(rig, **kwargs) as net:
            await story(net)
    asyncio.run(asyncio.wait_for(all_of_it(), 60))


def rig_here(tmp_path, answers=None, **kwargs):
    rig = rig_with(tmp_path, answers, verdict=1.0, **kwargs)
    rig.unclean = True
    rig.llm.set_transcript_observer(rig.consent.observe)
    rig.consent._local_turns = True
    return rig


async def says(rig, words, wait=2.6):
    """What the robot says and does after these words."""
    ran, said = len(rig.ran), len(rig.said)
    await rig.say(words)
    await rig.quiet(wait)
    await rig.settle(0.1)
    return rig.ran[ran:], rig.said[said:]


async def online(rig, yes=True):
    await rig.until(lambda: rig.llm.cloud_ready is yes)


# ---------------------------------------------------------------- the connection is lost
def test_a_walk_goes_on_and_a_stop_still_stops_it(tmp_path):
    rig = rig_here(tmp_path)
    rig.server.script["đi tới cái ghế"] = [{"call": "approach_object"}]

    async def story(net):
        await online(rig)
        rig.tool_wait = asyncio.Event()
        await rig.say("đi tới cái ghế")
        await rig.quiet(2.6)
        assert rig.ran == ["approach_object"]
        jobs = list(rig.turns.wire._object_jobs)
        net.up = False
        await online(rig, False)
        await rig.quiet(0.5)
        assert not any(job.done() for job in jobs)
        assert rig.mic._conversation_mode_ready
        ran, _ = await says(rig, "dừng lại")
        assert ran == ["cancel_task"]
        rig.tool_wait.set()
    go(rig, story)


@pytest.mark.parametrize("words, tool", [("đi tới cái bàn", "approach_object"), ("tìm cái ghế", "find_and_point"),
                                         ("dừng lại", "cancel_task")])
def test_an_order_without_the_server_does_what_it_says(tmp_path, words, tool):
    rig = rig_here(tmp_path)

    async def story(net):
        ran, _ = await says(rig, words)
        assert ran == [tool]
    go(rig, story, up=False)


def test_a_thing_that_is_not_known_is_asked_back(tmp_path):
    rig = rig_here(tmp_path)

    async def story(net):
        ran, said = await says(rig, "đi tới cái mồ côi")
        assert ran == [] and len(said) == 1 and said[0].endswith("?")
    go(rig, story, up=False)


def test_talk_is_answered_here_and_then_there_again(tmp_path):
    rig = rig_here(tmp_path, {"chào bạn": "Chào bạn nha!"})

    async def story(net):
        assert await says(rig, "chào bạn") == ([], ["Chào bạn nha!"])
        ran, said = await says(rig, "kể tên các tổng thống")
        assert ran == [] and said and said[0] in (*sayings.NOT_DONE, inner_text.NOT_HEARD)
        net.up = True
        await online(rig)
        assert ("user", "chào bạn") in rig.server.conversation and ("assistant", "Chào bạn nha!") in rig.server.conversation
        assert await says(rig, "mấy giờ rồi") == ([], ["trả lời: mấy giờ rồi"])
        check(rig)
    go(rig, story, up=False)


def test_a_question_that_the_server_did_not_answer_any_more(tmp_path):
    """It took the words and then went silent, as a dead network does."""
    rig = rig_here(tmp_path, {"chào bạn": "Chào bạn nha!"})

    async def story(net):
        await online(rig)
        net.silent = True
        await rig.say("bạn thấy sao")
        await rig.quiet(0.8)
        await online(rig, False)  # after ACK_S
        await rig.until(lambda: rig.said)
        await rig.quiet(1.0)
        assert rig.ran == [] and len(rig.said) == 1
    go(rig, story)


@pytest.mark.parametrize("words", [5, 40])
def test_a_half_written_answer(tmp_path, words):
    """A short one is made again, a long one ends where it is; in both cases the next turn works."""
    rig = rig_here(tmp_path, {"chào bạn": "Chào bạn nha!"})
    rig.server.script["kể chuyện"] = [{"say": " ".join(["một"] * words)}]

    async def story(net):
        await online(rig)
        rig.server.paused = True
        await rig.say("kể chuyện")
        await rig.quiet(0.6)
        rig.server.start_outputs()
        active = rig.server.active
        rig.server.emit("response.output_text.delta", response_id=active.id, item_id=active.made[0]["id"], output_index=0, content_index=0,
                        delta=active.outputs[0]["say"])
        await rig.settle(0.05)
        net.up = False
        await online(rig, False)
        await rig.quiet(2.5)
        assert await says(rig, "chào bạn") == ([], ["Chào bạn nha!"])
    go(rig, story)


def test_the_server_ends_the_session_and_nobody_notices(tmp_path):
    rig = rig_here(tmp_path)

    async def story(net):
        await online(rig)
        for code in ("session_expired", "server_error"):
            before = net.count
            rig.server.emit("error", error={"type": "invalid_request_error", "code": code, "message": code})
            await rig.until(lambda: net.count > before)
            await online(rig)
            assert await says(rig, f"câu {code}") == ([], [f"trả lời: câu {code}"])
    go(rig, story)


def test_a_sound_that_was_being_spoken_reaches_the_new_connection_whole(tmp_path):
    rig = rig_here(tmp_path)

    async def story(net):
        await online(rig)
        rig.voices += 1
        import numpy as np
        value = 2000 + 10 * rig.voices
        half = 10 * 1024
        rig.server.phrases[value] = ("câu dài", 2 * half)
        await rig.play(np.full(half, value))
        before = net.count
        net.up = False
        await online(rig, False)
        net.up = True
        await rig.until(lambda: net.count > before)
        await online(rig)
        await rig.play(np.full(half, value))
        await rig.quiet(1.5)
        await rig.settle(0.1)
        assert rig.said == ["trả lời: câu dài"]
    go(rig, story)


def test_the_result_of_an_order_is_told_by_either_side(tmp_path):
    rig = rig_here(tmp_path)
    rig.answers["inspect_camera"] = {"ok": True, "answer": "Mình thấy một cái ghế."}
    rig.server.script["trước mặt có gì"] = [{"call": "inspect_camera"}]

    async def story(net):
        await online(rig)
        rig.tool_wait = asyncio.Event()
        await rig.say("trước mặt có gì")
        await rig.quiet(2.6)
        assert rig.ran == ["inspect_camera"]
        net.up = False
        await online(rig, False)
        rig.tool_wait.set()
        await rig.quiet(1.0)
        await rig.settle(0.2)
        assert rig.said[-1:] == ["Mình thấy một cái ghế."]
    go(rig, story)


# ---------------------------------------------------------------- the block by itself
class Cloud:
    def __init__(self):
        self.sent, self.queue = [], asyncio.Queue()

    def __aiter__(self):
        return self

    async def __anext__(self):
        message = await self.queue.get()
        if message is None:
            raise GONE
        return json.dumps(message)

    async def send(self, text):
        self.sent.append(json.loads(text))
        if self.sent[-1]["type"] == "session.update":
            self.queue.put_nowait({"type": "session.updated", "session": {}})

    async def close(self):
        self.queue.put_nowait(None)


def test_words_do_not_wait_for_an_answer():
    """"Dừng lại" while the robot still thinks about the sentence before."""
    async def story():
        thinking = asyncio.Event()

        async def connect():
            raise OSError("away")

        async def answer(request):
            await thinking.wait()
            return {"say": "xong"}

        async def words(audio):
            return "dừng lại"
        with patch.object(link, "FIRST_S", 0.0):
            block = link.Link(connect, words, answer)
            block.open()
            got = []

            async def read():
                async for message in block:
                    got.append(json.loads(message))
            reader = asyncio.create_task(read())
            await block.send(json.dumps({"type": "response.create", "event_id": "a"}))
            await asyncio.sleep(0.01)
            await block.send(json.dumps({"type": "input_audio_buffer.append", "audio": "AAAA" * 3200}))
            await block.send(json.dumps({"type": "input_audio_buffer.commit", "event_id": "b"}))
            await asyncio.sleep(0.02)
            assert [event["transcript"] for event in got if "transcript" in event] == ["dừng lại"]
            await block.send(json.dumps({"type": "response.cancel", "event_id": "c"}))
            await asyncio.sleep(0.02)
            assert [event["response"]["status"] for event in got if event["type"] == "response.done"] == ["cancelled"]
            await block.close()
            await reader
    asyncio.run(asyncio.wait_for(story(), 10))


def test_the_result_of_a_call_that_the_new_connection_does_not_know():
    async def story():
        clouds = []

        async def connect():
            clouds.append(Cloud())
            clouds[-1].queue.put_nowait({"type": "session.created", "session": {}})
            return clouds[-1]

        async def nothing(_):
            return None
        with patch.object(link, "RETRY_S", 0.01):
            block = link.Link(connect, nothing, nothing)
            block.open()
            await block.send(json.dumps({"type": "session.update", "session": {}}))
            while not block.online:
                await asyncio.sleep(0.005)
            clouds[0].queue.put_nowait({"type": "conversation.item.added", "item": {
                "id": "f1", "type": "function_call", "name": "approach_object", "call_id": "c1", "arguments": "{}"}})
            await asyncio.sleep(0.02)
            block.renew("test")
            while not (block.online and len(clouds) == 2):
                await asyncio.sleep(0.005)
            await block.send(json.dumps({"type": "conversation.item.create", "item": {
                "type": "function_call_output", "call_id": "c1", "output": "{}"}}))
            kinds = [event["item"]["type"] for event in clouds[1].sent if event["type"] == "conversation.item.create"]
            assert kinds == ["function_call", "function_call_output"]
            await block.close()
    asyncio.run(asyncio.wait_for(story(), 10))


def test_kb002_does_not_wait_for_a_model_that_cannot_be_reached():
    asked = []

    def model(name):
        def ask(messages, **kwargs):
            asked.append(name)
            return name
        return ask
    models = talk_models.Models(("openai", model("openai")), ("qwen", model("qwen")))
    assert models([{"role": "user", "content": "chào"}]) == "openai"
    models.cloud_there = lambda: False
    assert models([{"role": "user", "content": "chào"}]) == "qwen" and asked == ["openai", "qwen"]


@pytest.mark.parametrize("words, stops", [("dư này", True), ("đừng like", True), ("đúng rồi", False), ("đường này", False), ("đừng lo", False), ("ghế này", False), ("thùng này", False)])
def test_what_sounds_like_a_stop_is_one_while_the_robot_walks(tmp_path, words, stops):
    rig = rig_here(tmp_path)

    async def story(net):
        rig.tool_wait = asyncio.Event()
        await says(rig, "đi tới cái bàn")
        assert rig.ran == ["approach_object"]
        ran, _ = await says(rig, words)
        assert ("cancel_task" in ran) is stops
        rig.tool_wait.set()
        await rig.quiet(0.5)
        if stops:
            ran, _ = await says(rig, "ghế này")
            assert ran == []
    go(rig, story, up=False)


def test_a_thing_that_is_asked_back_is_heard_with_kb002_too(tmp_path):
    """KB002 hands the order over and asks for the one tool. The robot asks back instead, and that is the answer, not a text beside a tool."""
    rig = rig_here(tmp_path)

    async def hands_over(text, over):
        return None, "action"
    rig.local.answer = hands_over

    async def story(net):
        ran, said = await says(rig, "đi tới thay thế")
        assert ran == [] and len(said) == 1 and "thay thế" in said[0] and "?" in said[0]
        ran, _ = await says(rig, "đi tới cái ghế")
        assert ran == ["approach_object"]
    go(rig, story, up=False)
