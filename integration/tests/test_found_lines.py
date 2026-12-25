"""The robot's own sentences as a whole, and "đây nè" or "đằng kia" by the distance that is really known. No model, no motion, no Internet."""
import asyncio
import json
import math
from pathlib import Path
import re
import sys
import threading
import types

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "assistant/runtime"), str(ROOT / "assistant/app"), str(ROOT / "voice")]
from r1_assistant import backends, trouble, voice, way_lines  # noqa: E402

ANSWERS = backends._SEARCH_ANSWERS
FLOOR, THING = "ground_plane", {"thing": {"on": "floor"}}


@pytest.mark.parametrize("source,metres,sample,distance", [
    (FLOOR, .99, None, "near"),                 # a table at 0.25 m: the floor range is too long, so near is true all the more
    (FLOOR, 1.3, None, "near"), (FLOOR, 1.31, None, None),
    (FLOOR, 10.57, None, None),                 # a TV at 4.6 m, and it could be a table at 1 m
    (FLOOR, 3.2, THING, "far"), ("support_plane", 4.1, THING, "far"), ("support_plane", .6, THING, "near"), ("support_plane", 2.9, THING, None),
    ("ground_plane_limit", .9, None, None), ("ground_plane_limit", 4., THING, None),
    ("local_depth", 1.1, None, None),           # it read 1.1 to 1.6 m for things at 1.3 to 6.5 m
    ("assumed_not_measured", 1., None, None), (FLOOR, None, None, None), (FLOOR, math.nan, None, None), (None, None, None, None)])
def test_near_and_far_only_when_it_is_known(source, metres, sample, distance):
    assert backends._distance({"range_source": source, "range_used_m": metres}, sample) == distance
    said = backends._search_answer({"request_id": "r"}, "found", distance)
    assert said in ANSWERS["found" + ("_" + distance if distance else "")]


def view(folder, observation, metres, sample=None):
    (folder / "bbox").mkdir(parents=True)
    (folder / "bbox/result.json").write_text(json.dumps({"observation_id": observation}))
    (folder / "geometry.json").write_text(json.dumps({"details": {"range_source": FLOOR, "range_used_m": metres}}))
    if sample:
        (folder / "range_sample.json").write_text(json.dumps(sample))


def robot(output):
    made = object.__new__(backends.RobotBackends)
    made.search = types.SimpleNamespace(ACTIVE={"output": output})
    return made


def test_the_distance_is_the_one_of_the_view_that_was_accepted(tmp_path):
    made = robot(tmp_path)
    assert made._found_distance() is None                     # nothing written yet
    view(tmp_path / "view_001", "a", .8)
    view(tmp_path / "view_002", "b", 4., THING)
    assert made._found_distance() is None                     # nothing accepted yet
    events = tmp_path / "events.jsonl"
    events.write_text(json.dumps({"state": "LOOK_AND_POINT", "observation_id": "a"}) + "\n")
    assert made._found_distance() == "near"
    with events.open("a") as log:
        log.write(json.dumps({"state": "LOOK_AND_POINT", "observation_id": "b"}) + "\n")
    assert made._found_distance() == "far"
    with events.open("a") as log:
        log.write('{"state": "WAIST_TO')                      # half written
    assert made._found_distance() is None
    made.search.ACTIVE = None
    assert made._found_distance() is None


def test_the_result_repeats_the_sentence_that_was_said(tmp_path):
    made, said = robot(tmp_path), []
    view(tmp_path / "view_001", "a", .8)
    (tmp_path / "events.jsonl").write_text(json.dumps({"state": "LOOK_AND_POINT", "observation_id": "a"}) + "\n")
    made.config, made.look_ahead = {"mode": "execute", "poll_s": .01}, lambda: None
    done = threading.Event()
    made._agent = lambda method, *_, **__: {"phase": "moving", "max_joint_error_deg": 1.}

    def search(*_, **__):
        assert done.wait(5)
        return {"status": "found", "action": {"range_source": None, "max_joint_error_deg": 1.}}
    made._search = search

    def progress(state):
        said.append(state["say"]["answer"])
        done.set()
    result = made.run({"action": "find_and_point", "query": "bàn", "request_id": "r"}, threading.Event(), progress)
    assert said == [result["answer"]] and said[0] in ANSWERS["found_near"] and "said" not in result


def everything():
    from hb_voice import own_lines
    return (*(line for lines in (*voice.TAKEN.values(), *voice.WAITING, voice.STOPPED, backends.PREPARED, way_lines.PREPARED, voice.KEPT.values(),
                                 trouble.LINES, trouble.NOT_POINTED) for line in lines), *own_lines.OURS)


def test_every_sentence_is_one_piece_and_all_of_them_are_ready():
    pytest.importorskip("pipecat")
    from hb_voice import own_lines
    from hb_voice.tts import FirstClauseAggregator
    lines = set(everything())
    assert 150 <= len(lines) <= own_lines.FILL_MOST
    source = (ROOT / "assistant/runtime/r1_assistant/voice.py").read_text(encoding="utf-8")
    assert "*TAKEN.values(), *WAITING, STOPPED, FOUND, PREPARED, KEPT.values(), trouble.LINES, trouble.NOT_POINTED" in source

    async def pieces(text):
        aggregator = FirstClauseAggregator()
        return [part.text async for part in aggregator.aggregate(text + " ")] + [part.text for part in [await aggregator.flush()] if part]
    before = own_lines.LINES
    try:
        own_lines.LINES = tuple(lines)
        for line in sorted(lines):
            assert asyncio.run(pieces(line)) == [line]
        assert len(asyncio.run(pieces("Mình thấy hai cái ghế, một cái màu đỏ."))) == 2   # another sentence still begins early
    finally:
        own_lines.LINES = before


def test_the_paid_calls_have_a_limit(monkeypatch):
    pytest.importorskip("pipecat")
    from hb_voice import own_lines
    class Broken:   # its sentences never come out right
        def missing(self):
            return list(own_lines.LINES)
        def asks(self, text, count=1):
            return True
    monkeypatch.setattr(own_lines, "FILL_QUIET_S", 0)
    monkeypatch.setattr(own_lines.asyncio, "sleep", lambda seconds, real=asyncio.sleep: real(0))
    for count, most in ((40, 40), (own_lines.FILL_MOST + 50, own_lines.FILL_MOST)):
        asked = []
        async def make(text):
            asked.append(text)
        monkeypatch.setattr(own_lines, "LINES", tuple(map(str, range(count))))
        asyncio.run(own_lines.fill(Broken(), make, lambda: True))
        assert len(asked) == len(set(asked)) == most


def test_the_rules_for_the_sentences():
    from hb_voice import own_lines
    for line in everything():
        assert not re.search(r"[–—;:]|\.\.\.", line) and line[-1] in (".!?" if line in own_lines.WHICH_SIDE else ".!") and line == line.strip(), line
        assert not re.search(r"tác vụ|yêu cầu|xác nhận|trạng thái|hệ thống|tay cầm|quyền", line, re.I), line
    for lines in voice.TAKEN.values():
        assert len(set(lines)) == len(lines) >= 10
        for line in lines:
            assert len(line.split()) <= 7 and not re.search(r"\bthấy\b|tới nơi|\?", line), line
    for status in ("found", "found_near", "found_far", "arrived", "arrived_again"):
        assert not any(re.search(r"\bnó\b", line) for line in ANSWERS[status])   # it may be a person
    assert not any("đằng kia" in line for status in ("found", "found_near", "arrived") for line in ANSWERS[status])
    assert not any("gần" in line for status in ("found", "found_far") for line in ANSWERS[status])
