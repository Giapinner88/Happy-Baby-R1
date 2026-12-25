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
    ({"things": []}, True), ({"things": [{"distance_m": .9}]}, True), ({"things": [{"distance_m": .3, "low": True}]}, True),
    ({"things": [{"distance_m": .3}]}, False), ({}, False)])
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


def test_the_file_follows_the_conversation(tmp_path):
    path, word = tmp_path / "voice_manner", ["listen"]

    async def talk():
        task = asyncio.create_task(manners.follow(lambda: word[0], path, lambda: word[0] != "think"))
        await asyncio.sleep(.15)
        assert path.read_text() == "listen\n"
        os.utime(path, (0, 0))
        await asyncio.sleep(.6)
        assert time.time() - path.stat().st_mtime < .7   # kept fresh
        word[0] = "think"
        await asyncio.sleep(1.2)
        assert path.read_text() == "think head\n"
        word[0] = ""
        await asyncio.sleep(.25)
        assert not path.exists()
        word[0] = "talk"
        await asyncio.sleep(.25)
        assert path.exists()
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


@pytest.mark.parametrize("why", ["stopped", "lowered", "called_off"])
def test_no_motion_while_it_says_that_it_stands_still(why):
    turn = Some(thinking=None, **{**dict(stopped=False, lowered=False, called_off=False), why: True})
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
