import asyncio
import json
import os
import socket
import threading
import time
from types import SimpleNamespace as Some

import pytest
from hb_voice import manners, settings
from hb_voice.turn_wire import TurnWire


def watcher(tmp_path, answer):
    path = str(tmp_path / "seen.sock")
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(path)
    server.listen()

    def serve():
        with server.accept()[0] as s:
            s.makefile().readline()
            s.sendall(json.dumps(answer).encode() + b"\n")
    threading.Thread(target=serve, daemon=True).start()
    return path


@pytest.mark.parametrize("answer, free", [
    ({"things": []}, True), ({"things": [{"distance_m": .9}]}, True), ({"things": [{"distance_m": .45}]}, True),
    ({"things": [{"distance_m": .3, "low": True}]}, True),
    ({"things": [{"distance_m": .35}]}, False), ({"things": [{"distance_m": .3}]}, False), ({}, False)])
def test_room_for_the_arms(tmp_path, answer, free):
    assert manners.room_for_arms(watcher(tmp_path, answer)) is free


def test_no_watcher_means_the_head_only(tmp_path):
    assert manners.room_for_arms(str(tmp_path / "none")) is False


def test_one_line_switches_them_off_while_it_runs(tmp_path, monkeypatch):
    conf, path = tmp_path / "giong_noi.conf", tmp_path / "voice_manner"
    monkeypatch.setenv("HB_VOICE_SETTINGS", str(conf))

    async def talk():
        task = asyncio.create_task(manners.follow(lambda: "talk", path, lambda: True))
        await asyncio.sleep(.15)
        assert path.exists()   # on without a line about it
        for value, there in (("0", False), ("1", True)):
            conf.write_text(f"cu_chi_khi_noi = {value}\n", encoding="utf-8")
            for tell in settings.TOLD:
                tell()
            await asyncio.sleep(.25)
            assert path.exists() is there
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(talk())


def test_the_file_follows_the_conversation(tmp_path, monkeypatch):
    monkeypatch.setattr(manners, "FRONT_ROOM_CHECK_ENABLED", True)
    path, word, room_calls = tmp_path / "voice_manner", ["listen"], []

    def room():
        room_calls.append(word[0])
        return True

    async def talk():
        task = asyncio.create_task(manners.follow(lambda: word[0], path, room))
        await asyncio.sleep(.15)
        assert path.read_text() == "listen head\n"
        os.utime(path, (0, 0))
        await asyncio.sleep(.6)
        assert time.time() - path.stat().st_mtime < .7   # kept fresh
        word[0] = "think"
        await asyncio.sleep(.25)
        assert path.read_text() == "think head\n"
        assert room_calls == []   # listen and think never need room_for_arms
        word[0] = ""
        await asyncio.sleep(.25)
        assert not path.exists()
        word[0] = "talk"
        await asyncio.sleep(.25)
        assert path.read_text() == "talk\n" and room_calls == ["talk"]
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert not path.exists()
    asyncio.run(talk())


@pytest.mark.parametrize("tool, hearing, thinks, speaking, word", [
    (True, True, True, True, ""),   # a tool may look, point, walk or gesture: nothing at all
    (False, True, True, True, "listen"), (False, False, True, True, "think"), (False, False, True, False, "think"),
    (False, False, False, True, "talk"), (False, False, False, False, "")])
def test_the_word_comes_from_the_state_of_the_turn(tool, hearing, thinks, speaking, word):
    turn = Some(thinking=Some(began=1. if thinks else None, answered=False), stopped=False, lowered=False, called_off=False)
    wire = Some(_running={"id": time.monotonic()} if tool else {}, hearing=hearing, on=True, current=turn, _pressed=None,
                _still_thinks=lambda _: True, speaking=lambda: speaking)
    assert TurnWire.manner(wire) == word
    turn.thinking = None
    if thinks and not tool and not hearing:
        assert TurnWire.manner(wire) == ("talk" if speaking else "")   # the answer is there


@pytest.mark.parametrize("why", ["stopped", "lowered", "called_off", "taken"])
def test_no_motion_while_it_says_that_it_stands_still(why):
    turn = Some(thinking=None, **{**dict(stopped=False, lowered=False, called_off=False, taken=False), why: True})
    wire = Some(_running={}, hearing=False, on=True, current=turn, _pressed=None, speaking=lambda: True)
    assert TurnWire.manner(wire) == ""


def test_a_picture_waits_until_the_head_is_home(tmp_path, monkeypatch):
    monkeypatch.setattr(manners, "HOME_S", .3)
    monkeypatch.setattr(manners, "_moved_at", float("-inf"))
    word = ["think"]

    async def waited():
        began = time.monotonic()
        await manners.still()
        return time.monotonic() - began

    async def talk():
        assert await waited() < .05   # nothing has moved
        task = asyncio.create_task(manners.follow(lambda: word[0], tmp_path / "voice_manner", lambda: True))
        await asyncio.sleep(.15)
        word[0] = ""
        assert .15 < await waited() < .4
        assert await waited() < .1
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(talk())


def test_front_room_check_is_off_by_default_so_talking_arms_always_run(tmp_path):
    assert manners.FRONT_ROOM_CHECK_ENABLED is False
    path, called = tmp_path / "voice_manner", []

    def never_called():
        called.append(True)
        return False

    async def talk():
        task = asyncio.create_task(manners.follow(lambda: "short", path, never_called))
        await asyncio.sleep(.15)
        assert path.read_text() == "short\n"
        assert called == []
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(talk())


def test_stale_talk_is_not_written_after_room_check(tmp_path, monkeypatch):
    monkeypatch.setattr(manners, "FRONT_ROOM_CHECK_ENABLED", True)
    path = tmp_path / "voice_manner"
    word = ["talk"]
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(manners, "_moved_at", float("-inf"))

    def slow_room():
        entered.set()
        release.wait(1.)
        return True

    async def talk():
        task = asyncio.create_task(manners.follow(lambda: word[0], path, slow_room))
        assert await asyncio.to_thread(entered.wait, 1.)
        word[0] = ""   # e.g. vision_controller.looking became True while room_for_arms ran
        release.set()
        await asyncio.sleep(.15)
        assert not path.exists()
        assert manners._moved_at == float("-inf")
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(talk())


def test_manners_stay_off_while_assistant_task_is_busy(tmp_path, monkeypatch):
    path = tmp_path / "voice_manner"
    active = [True]
    monkeypatch.setattr(manners, "BUSY_S", .08)
    monkeypatch.setattr(manners, "_moved_at", float("-inf"))

    async def is_busy():
        return active[0]

    async def talk():
        task = asyncio.create_task(manners.follow(lambda: "talk", path, lambda: True, busy=is_busy))
        await asyncio.sleep(.2)
        assert not path.exists()
        assert manners._moved_at == float("-inf")
        active[0] = False
        await asyncio.sleep(.25)
        assert path.read_text() == "talk\n"
        active[0] = True
        await asyncio.sleep(.25)
        assert not path.exists()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(talk())


@pytest.mark.parametrize("why, text, question, elapsed_s, expected", [
    # Safety / emergency stays completely still
    ("lost_person", "Mình sẽ gọi nhân viên hỗ trợ tìm gia đình giúp bé ngay.", "", 0.0, ""),
    ("unsafe_motion", "Nguy hiểm lắm, mình không làm vậy đâu.", "", 0.0, ""),
    ("stop", "Mình dừng rồi nhé.", "", 0.0, ""),
    # Agreement: opening -> agree, follow-up short/story after hold
    ("correction_ack", "Đúng rồi, mình nhớ rồi nha!", "", 0.2, "agree"),
    ("chat", "Đúng rồi nha!", "Bạn là robot phải không?", 3.2, "agree"),
    ("chat", "Đúng rồi, để mình giải thích kỹ hơn cho bạn nghe về cách robot giữ thăng bằng nhé!", "Bạn đứng vững được không?", 0.5, "agree"),
    ("chat", "Đúng rồi, để mình giải thích kỹ hơn cho bạn nghe về cách robot giữ thăng bằng nhé!", "Bạn đứng vững được không?", 3.0, "short"),
    ("story", "Được chứ, nghe nè. Ngày xửa ngày xưa có một chú thỏ rất thông minh sống ở bìa rừng xanh.", "Kể chuyện đi", 0.5, "agree"),
    ("story", "Được chứ, nghe nè. Ngày xửa ngày xưa có một chú thỏ rất thông minh sống ở bìa rừng xanh.", "Kể chuyện đi", 3.0, "story"),
    # Decline / refusal / unknown (both standard & Nghe An)
    ("refusal", "Cái đó mình chưa tự làm giúp bạn được rồi.", "", 0.2, "decline"),
    ("no_scene_vision", "Mắt mình vừa nhìn hơi mờ một chút nên chưa thấy rõ món đó.", "", 0.2, "decline"),
    ("no_gesture", "Tay mình đang hơi vướng chút nên chưa làm động tác đó ngay được.", "", 0.2, "decline"),
    ("chat", "Mình là robot nên hông ăn uống gì được, hết năng lượng là mình đi nạp điện thôi. Bạn ăn gì chưa nè?", "Bạn ăn cơm chưa?", 0.5, "decline"),
    ("chat", "Mình là robot nên nỏ ăn uống chi được mô, hết năng lượng là mình đi nạp điện thôi. Bạn ăn chi chưa hè?", "Bạn ăn cơm chưa?", 3.2, "short"),
    ("chat", "Câu này hơi khó với mình rồi, mình nghĩ mãi chưa ra.", "Vì sao bầu trời màu xanh?", 0.5, "decline"),
    # Short normal answers stay in short (head + 1 arm only, no 2-arm)
    ("sum", "5 cộng 3 bằng 8 nè!", "5 cộng 3 bằng mấy?", 0.2, "short"),
    ("identity", "Mình tên là Hạnh Phúc R1 nha.", "Bạn tên gì?", 0.2, "short"),
    ("chat", "Nếu bé thích ôm ngủ thì mình nghiêng về mèo bông hơn nha!", "Chọn cái nào?", 0.2, "short"),
    # Long answers / stories / streaming > 3.5s promote to story
    ("story", "Nghe nè. Có một chú mèo rất thích ngắm sao vào mỗi buổi tối.", "Kể chuyện đi", 0.2, "story"),
    ("riddle", "Đố bạn con gì đi bằng bốn chân buổi sáng, hai chân buổi trưa?", "Đố vui đi", 0.2, "story"),
    ("chat", "Để mình kể cho bạn nghe một câu chuyện ngắn rất vui.", "Nói gì đó đi", 4.0, "story"),
])
def test_classify_talk_groups(why, text, question, elapsed_s, expected):
    assert manners.classify_talk(why=why, text=text, question=question, elapsed_s=elapsed_s) == expected


@pytest.mark.parametrize("group, free, expected", [
    ("agree", True, "agree\n"),
    ("agree", False, "agree head\n"),
    ("decline", True, "decline\n"),
    ("decline", False, "decline head\n"),
    ("short", True, "short\n"),
    ("short", False, "short head\n"),
    ("story", True, "story\n"),
    ("story", False, "story head\n"),
])
def test_grouped_talk_states_respect_room_for_arms(tmp_path, monkeypatch, group, free, expected):
    monkeypatch.setattr(manners, "FRONT_ROOM_CHECK_ENABLED", True)
    path = tmp_path / "voice_manner"

    async def run():
        task = asyncio.create_task(manners.follow(lambda: group, path, lambda: free))
        await asyncio.sleep(.15)
        assert path.read_text() == expected
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


def test_turn_wire_manner_uses_groups_and_keeps_tool_guard():
    turn = Some(
        thinking=None, stopped=False, lowered=False, called_off=False, taken=False,
        answer_why="refusal", answer_text="Cái đó mình chưa tự làm được rồi.",
        text="Cầm cốc giúp mình", local_text=None, talk_started=None,
    )
    wire = Some(_running={}, hearing=False, on=True, current=turn, _pressed=None,
                _asks=[], _still_thinks=lambda _: False, speaking=lambda: True)
    assert TurnWire.manner(wire) == "decline"
    # Tool running or order taken must still suppress every talk group completely
    wire._running = {"search": time.monotonic()}
    assert TurnWire.manner(wire) == ""
    wire._running = {}
    turn.taken = True
    assert TurnWire.manner(wire) == ""

    # After inspect_camera finishes capturing, speaking the visual answer may use conversational gestures
    look_turn = Some(
        thinking=None, stopped=False, lowered=False, called_off=False, taken=True, acted=True,
        answer_why="", answer_text="Trước mặt mình là một chiếc ghế gấp và một cái bàn gỗ rất gọn gàng.",
        text="Trước mặt bạn có gì?", local_text=None, talk_started=None,
    )
    look_wire = Some(_running={}, hearing=False, on=True, current=look_turn, _pressed=None,
                     _last_tool="inspect_camera", _asks=[], _still_thinks=lambda _: False, speaking=lambda: True)
    assert TurnWire.manner(look_wire) in ("short", "story")
    # While inspect_camera is still running (or before acted), stay still so photo is sharp
    look_wire._running = {"look1": time.monotonic()}
    assert TurnWire.manner(look_wire) == ""
    look_wire._running = {}
    look_turn.acted = False
    assert TurnWire.manner(look_wire) == ""
    # Body tasks (find_and_point / approach_object) still keep conversational gestures off
    look_turn.acted = True
    for body_tool in ("find_and_point", "approach_object", "perform_gesture"):
        look_wire._last_tool = body_tool
        assert TurnWire.manner(look_wire) == ""


def test_tro_chuyen_assets_have_no_chin_think_and_have_head_fallbacks():
    import numpy as np
    from pathlib import Path

    folder = Path(__file__).resolve().parents[2] / "controller/policies/gestures/tro_chuyen"
    assert folder.is_dir()
    files = sorted(folder.glob("*.npz"))
    names = [p.stem for p in files]
    assert not any(n.startswith("think_nghi_tay_cam") for n in names)

    def_arm = np.array([.35, .18, 0, .87, 0, .35, -.18, 0, .87, 0], dtype=np.float32)
    head_only_by_prefix = {"listen": 0, "think": 0, "agree": 0, "decline": 0, "talk": 0}
    total_by_prefix = {k: 0 for k in head_only_by_prefix}
    for p in files:
        prefix = p.stem.split("_", 1)[0]
        assert prefix in total_by_prefix, f"Unexpected manner prefix: {p.name}"
        total_by_prefix[prefix] += 1
        data = np.load(p)
        q = data["joint_pos"]
        assert float(data["fps"][0]) == pytest.approx(50.0)
        assert q.ndim == 2 and q.shape[1] == 24 and data["head_pos"].shape == (len(q), 2)
        if float(np.abs(q[:, 14:24] - def_arm).max()) < 1e-2:
            head_only_by_prefix[prefix] += 1

    for prefix in ("listen", "think", "agree", "decline", "talk"):
        assert total_by_prefix[prefix] >= 6, f"Too few clips for {prefix}"
        assert head_only_by_prefix[prefix] >= 3, f"Missing head-only fallback clips for {prefix}"
