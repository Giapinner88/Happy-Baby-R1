"""The robot counts fingers and reads numbers itself: the real turn chain, a stand-in camera, and a real worker process with a fake model.

What matters everywhere: the server never gets a picture for a question that the robot has answered, and nobody hears a guess."""
import asyncio
import json
import socket
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_local_talk import rig_with  # noqa: E402
from test_turn_taking import ACT, LONG, run  # noqa: E402
from hb_voice import local_look, turn_wire, vision_tools  # noqa: E402
from hb_voice.camera_consent import CameraConsent, about_bodies, requests_look  # noqa: E402
from hb_voice.kb002 import counting  # noqa: E402
from hb_voice.kb002.counting import Worker  # noqa: E402
from hb_voice.local_look import LocalLook  # noqa: E402
from hb_voice.local_talk import LocalTalk  # noqa: E402

VOICE = str(Path(local_look.__file__).resolve().parents[1])
FINGERS, NUMBER = "mình đang giơ mấy ngón tay", "đây là số mấy"
UNSURE, NOBODY, SHEET, DEAD, SLOW, LATE, BROKEN = 100, 101, 102, 103, 104, 105, None  # pictures; below 50: so many fingers, 50 to 99: that number
FAKE = r"""
import os, socket, sys, time
LATE_S = 8
sys.path.insert(0, %r)
from hb_voice.kb002.counting import Reading, serve
WHY = {100: "disagree", 101: "no_hand", 102: "holds_something"}
def load():
    def run(kind, shape, payload, stop):
        n = payload[2]
        if n == 103: os._exit(1)
        while n == 104 and not stop(): time.sleep(.002)
        if n == 105: time.sleep(LATE_S); n = 9
        if n >= 100: return Reading(None, WHY.get(n, "cancelled"))
        return Reading(n, "clear" if n >= 50 else "one_hand" if n <= 5 else "two_hands:5+" + str(n - 5), of="number" if n >= 50 else "fingers")
    return run
serve(socket.socket(fileno=int(sys.argv[1])), load)
""" % VOICE


class Camera:
    def __init__(self, *pictures):
        self.left, self.taken = list(pictures), 0

    async def picture(self):
        self.taken += 1
        n = self.left.pop(0)
        if n is BROKEN:
            raise RuntimeError("camera worker did not start")
        return SimpleNamespace(jpeg=b"\xff\xd8" + bytes([n]))


@pytest.fixture
def looking(tmp_path):
    with Worker([sys.executable, "-c", FAKE]) as worker:
        assert worker.warm(20)

        def rig(*pictures):
            made = rig_with(tmp_path)
            made.camera = Camera(*pictures)
            made.local.look = LocalLook(made.camera, made.consent, worker)
            obeys(made.server)
            return made
        yield rig


def obeys(server):
    """Like the real one: asked for the tool, it calls it."""
    create = server.on_response_create

    def on_response_create(event, event_id):
        choice = (event.get("response") or {}).get("tool_choice")
        if isinstance(choice, dict):
            server.script[[text for role, text in server.conversation if role == "user"][-1]] = [{"call": choice["name"]}]
        create(event, event_id)
    server.on_response_create = on_response_create


async def asked(rig, words, wait=ACT):
    await rig.say(words)
    await rig.quiet(wait)
    await rig.robot_done()


def no_picture_left(rig):
    return "input_image" not in str(rig.server.sent)


@pytest.mark.parametrize("words", [FINGERS, "đây là mấy ngón tay", "đếm xem mấy ngón", "nhìn tay mình xem số mấy nè"])
def test_fingers_are_counted_and_nothing_is_sent(words, looking):
    async def story(rig):
        await asked(rig, words, LONG)
        assert len(rig.said) == 1 and "3 ngón" in rig.said[0]
        assert rig.camera.taken == 1 and rig.ran == [] and rig.server.asked == [] and no_picture_left(rig)
    run(looking(3), story)


@pytest.mark.parametrize("picture,said", [(3, "3 ngón"), (77, "77")])
def test_which_number_is_a_sheet_or_fingers(picture, said, looking):
    async def story(rig):
        await asked(rig, NUMBER, LONG)
        assert len(rig.said) == 1 and said in rig.said[0] and ("ngón" in rig.said[0]) == (picture < 50)
        assert rig.ran == [] and rig.server.asked == []
    run(looking(picture), story)


@pytest.mark.parametrize("picture,one", [(3, True), (8, False), (0, False)])
def test_one_hand_is_told_as_one_hand(picture, one, looking):
    """The second hand may be missed. Then the robot has said what it saw, and no wrong sum."""
    async def story(rig):
        for _ in range(2):  # also when the count has changed nothing
            await asked(rig, FINGERS)
        assert all(("bàn tay" in said) == one for said in rig.said) and len(rig.said) == 2
    run(looking(picture, picture), story)


def test_an_unclear_look_is_repeated_once_without_a_word(looking):
    async def story(rig):
        await asked(rig, FINGERS)
        assert len(rig.said) == 1 and "4 ngón" in rig.said[0] and rig.camera.taken == 2 and rig.server.asked == []
    run(looking(UNSURE, 4), story)


def test_two_unclear_looks_ask_for_the_hand_and_never_guess(looking):
    async def story(rig):
        await asked(rig, FINGERS)
        assert len(rig.said) == 1 and ("ngón" in rig.said[0] or "tay" in rig.said[0])
        assert not any(c.isdigit() for c in rig.said[0]) and rig.camera.taken == 2 and rig.server.asked == []
        await asked(rig, "còn bây giờ")
        assert "2 ngón" in rig.said[1] and rig.server.asked == []
    run(looking(UNSURE, UNSURE, 2), story)


@pytest.mark.parametrize("words,picture", [(FINGERS, NOBODY), (FINGERS, SHEET), (FINGERS, DEAD), (FINGERS, BROKEN),
                                           (NUMBER, UNSURE), (NUMBER, NOBODY), (NUMBER, BROKEN)])
def test_what_the_robot_cannot_tell_goes_to_the_model_as_before(words, picture, looking):
    async def story(rig):
        await asked(rig, words)
        assert rig.camera.taken == 1 and rig.ran == ["inspect_camera"] and rig.said == ["xong việc"]
    run(looking(picture), story)


def test_a_look_that_hangs_ends_with_the_model(looking, monkeypatch):
    async def story(rig):
        rig.local.look._eyes.budget_s = .4
        await asked(rig, FINGERS)
        assert rig.ran == ["inspect_camera"] and rig.said == ["xong việc"]
    run(looking(SLOW), story)


def test_a_late_picture_does_not_hold_up_the_next_question(looking):
    """The process keeps its models. While it is still at the late picture, a question goes to the model at once."""
    async def story(rig):
        worker = rig.local.look._worker
        rig.local.look._eyes.budget_s = .4
        await asked(rig, FINGERS)
        assert rig.ran == ["inspect_camera"] and rig.camera.taken == 1 and worker.starts == 1 and not worker.free
        await asked(rig, FINGERS)
        assert rig.ran == ["inspect_camera"] * 2 and rig.camera.taken == 1
        await rig.until(lambda: worker.warm(.01), 10)
        await asked(rig, FINGERS)
        assert "3 ngón" in rig.said[-1] and "9" not in rig.said[-1] and worker.starts == 1
    run(looking(LATE, 3), story)


@pytest.mark.parametrize("again", ["còn bây giờ", "giờ thì sao", "đếm lại đi"])
def test_the_next_count_needs_no_full_question(again, looking):
    async def story(rig):
        await asked(rig, FINGERS)
        await asked(rig, again)
        assert "3 ngón" in rig.said[0] and "5 ngón" in rig.said[1] and rig.camera.taken == 2 and rig.server.asked == []
    run(looking(3, 5), story)


def test_a_question_that_is_taken_back_takes_no_picture(looking):
    async def story(rig):
        await asked(rig, FINGERS + " à thôi đừng nhìn")
        assert rig.camera.taken == 0 and "inspect_camera" not in rig.ran
    run(looking(3), story)


def test_the_robot_does_not_count_its_own_hand(looking, monkeypatch):
    """Its arm may still be up in front of the camera."""
    async def story(rig):
        rig.server.script["vẫy tay đi"] = [{"call": "perform_gesture"}]
        await asked(rig, "vẫy tay đi")
        await asked(rig, FINGERS)
        assert rig.camera.taken == 0 and rig.ran == ["perform_gesture", "inspect_camera"]
        monkeypatch.setattr(turn_wire, "GESTURE_RUNS_S", 0.0)
        await asked(rig, FINGERS)
        assert rig.camera.taken == 1 and "3 ngón" in rig.said[-1]
    run(looking(3), story)


def test_who_speaks_on_during_the_look_never_hears_that_count(looking):
    """The first picture belongs to half a question. The whole one gets a picture of its own."""
    async def story(rig):
        await rig.say(FINGERS)
        await rig.quiet(.7)
        await rig.until(lambda: rig.camera.taken == 1)
        await rig.say("vậy bạn")
        await rig.quiet(LONG)
        await rig.robot_done()
        assert len(rig.said) == 1 and "3 ngón" in rig.said[0] and rig.camera.taken == 2 and rig.server.asked == []
    run(looking(SLOW, 3), story)


# ---------------------------------------------------------------- what is a look
@pytest.mark.parametrize("words", ["Một bàn tay có mấy ngón?", "Con người có mấy ngón tay?", "Bạn có mấy ngón tay?", "Mỗi bàn tay có bao nhiêu ngón vậy?",
                                   "Hai ngón cộng ba ngón là mấy?", "Nhà bạn số mấy?", "Số điện thoại của bạn là số mấy?"])
def test_what_everybody_knows_opens_no_camera(words):
    talk = LocalTalk()
    talk.look = SimpleNamespace(UNITS=LocalLook.UNITS)
    assert not requests_look(words) and talk._core.shown(words) is None and not talk.needs_look(words)


@pytest.mark.parametrize("words,unit", [("Bàn tay này có mấy ngón?", "ngón"), ("Mình giơ hai tay, tổng cộng mấy ngón?", "ngón"),
                                        ("Bạn đếm ngón tay của mình đi", "ngón"), ("Tờ giấy này ghi số mấy?", "số"),
                                        ("Mình đang giơ số mấy đây?", "số"), ("Trước mặt có mấy người?", None), ("Mình đang cầm cái gì?", None)])
def test_what_the_robot_can_judge_itself(words, unit):
    talk = LocalTalk()
    assert talk._core.shown(words) is None  # without the models every picture goes to the model
    talk.look = SimpleNamespace(UNITS=LocalLook.UNITS)
    assert talk._core.shown(words) == unit and requests_look(words) and not about_bodies(words)


def test_the_permission_of_a_turn_is_one_picture():
    async def go():
        consent = CameraConsent(wait_s=.05)
        consent.open_turn()
        assert not await consent.lets_robot_look(FINGERS)  # no words yet
        asyncio.get_running_loop().call_later(.01, consent.observe, FINGERS)
        assert await consent.lets_robot_look(FINGERS)
        assert not await consent.lets_robot_look(NUMBER)  # of another turn
        consent.spend()
        assert not await consent.lets_robot_look(FINGERS)
        consent.open_turn()
        consent.observe(FINGERS)
        consent.revoke()  # the operator's stop
        assert not await consent.lets_robot_look(FINGERS)
    asyncio.run(go())


def test_the_model_gets_the_picture_that_was_just_taken(monkeypatch):
    """Otherwise the person holds up the hand for a second one."""
    vision = vision_tools.VisionToolController(network_interface="lo", camera_worker=SimpleNamespace(restart_if_failed=lambda: None))
    taken, sent = [], []

    async def capture():
        taken.append(1)
        return SimpleNamespace(jpeg=b"\xff\xd8%d" % len(taken), sha256="0" * 64, elapsed_ms=1., rpc_ms=1.)
    monkeypatch.setattr(vision, "_capture_serialized", capture)

    async def complete(**call):
        sent.append(call["result"]["jpeg_bytes"])
    vision.reply = SimpleNamespace(complete_image_call=complete, invalidate_turn=lambda _: None)
    params = SimpleNamespace(tool_call_id="c", arguments={}, result_callback=None)

    async def go():
        await vision.picture()
        await vision.inspect_camera(params)
        assert len(taken) == 1 and len(sent) == 1
        await vision.inspect_camera(params)  # that picture is used up
        await vision.picture()
        vision.stop_captures()  # and one of an earlier turn is never sent
        await vision.inspect_camera(params)
        assert len(taken) == 4 and len(sent) == 3
    asyncio.run(go())


def test_without_the_models_nothing_is_started(tmp_path, monkeypatch):
    monkeypatch.setenv("HB_YOLOE_WORDS", str(tmp_path / "yoloe26m"))
    assert local_look.worker(tmp_path) is None
    for name in local_look.FILES:
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).touch()
    worker = local_look.worker(tmp_path)
    assert worker.process is None and worker.command[-3:] == [str(tmp_path), "", "2"]  # without YOLO, from near by only
    (tmp_path / "yoloe26m").mkdir()
    (tmp_path / "yoloe26m/yoloe.classes.json").touch()
    assert local_look.worker(tmp_path).command[-2] == str(tmp_path / "yoloe26m")


def test_changed_models_are_not_loaded(tmp_path):
    for name in local_look.FILES:
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_bytes(b"another model")
    ours, theirs = socket.socketpair()
    with ours, pytest.raises(ValueError, match="wrong SHA-256"):
        counting.main([str(tmp_path), "", "2", str(theirs.detach())])


@pytest.mark.skipif(not all((local_look.MODELS / name).is_file() for name in local_look.FILES), reason="the model files are not in git")
def test_the_real_models_are_the_tested_ones(monkeypatch):
    monkeypatch.delenv("HB_YOLOE_WORDS", raising=False)
    with local_look.worker() as worker:
        assert worker.warm(30)


def test_the_models_stay_loaded_from_one_session_to_the_next(looking, tmp_path):
    """The first question after a reconnect found a process that was still loading."""
    seen = []

    async def story(rig):
        seen.append(rig.local.look._worker)
        await asked(rig, FINGERS)
        assert "3 ngón" in rig.said[0]
        seen[0].forget()  # what run_bot does at its end
    for _ in range(2):
        run(looking(3), story)
    assert seen[0] is seen[1] and seen[0].starts == 1 and seen[0].ready


def test_a_process_that_died_loads_again_at_once(looking):
    async def story(rig):
        worker = rig.local.look._worker
        await asked(rig, FINGERS)
        assert rig.ran == ["inspect_camera"] and worker.starts == 2 and worker.process is not None
    run(looking(DEAD), story)


def test_the_service_has_one_process(tmp_path, monkeypatch):
    made = []
    monkeypatch.setattr(local_look, "worker", lambda: made.append(1) or object())
    local_look.service_worker.cache_clear()
    try:
        assert local_look.service_worker() is local_look.service_worker() and made == [1]
    finally:
        local_look.service_worker.cache_clear()


def test_a_process_that_cannot_load_costs_no_time(tmp_path):
    """A broken model file. The question goes to the model at once."""
    async def story(rig):
        with Worker([sys.executable, "-c", "raise SystemExit(1)"]) as broken:
            rig.camera = Camera()
            rig.local.look = LocalLook(rig.camera, rig.consent, broken)
            obeys(rig.server)
            for _ in range(2):
                await asked(rig, FINGERS)
        assert rig.ran == ["inspect_camera"] * 2 and rig.camera.taken == 0
    run(rig_with(tmp_path), story)



def test_a_question_about_bodies_is_answered_in_talk(looking):
    """"Một bàn tay có mấy ngón?" opened the camera."""
    from test_v3 import _fake_hier_llm

    async def story(rig):
        rig.local._core.v3_llm = _fake_hier_llm(domain="social", chat_reply="Một bàn tay có năm ngón nè.")
        await asked(rig, "một bàn tay có mấy ngón")
        assert rig.said == ["Một bàn tay có năm ngón nè."] and rig.camera.taken == 0 and rig.ran == []
    run(looking(3), story)


@pytest.mark.parametrize("end", ["whole", "short", "nobody"])
def test_the_detector_of_the_robot_is_asked_over_its_socket(end, tmp_path):
    """The protocol of yolo_engine.py serve: a line with the shapes, the picture, two arrays."""
    np = pytest.importorskip("numpy")
    image = pytest.importorskip("PIL.Image").new("RGB", (1280, 720))
    from hb_voice.kb002.people import SIZE, Finder
    words = ["cup", "person", "sheet of paper"]
    (tmp_path / "yoloe.classes.json").write_text(json.dumps(words))
    logits, boxes = np.full((1, 4, 3), -9, np.float32), np.zeros((1, 4, 4), np.float32)
    logits[0, 0, 1], boxes[0, 0] = 3, (.5, .5, .25, .5)
    logits[0, 1, 1], boxes[0, 1] = 2, (.51, .5, .25, .5)  # the same person again
    logits[0, 2, 2], boxes[0, 2] = 0, (.5, .4, .05, .05)
    path, got = str(tmp_path / "yolo.sock"), []

    def serve(listener):
        sock, _ = listener.accept()
        with sock, sock.makefile("rb") as stream:
            sock.sendall(json.dumps({"shapes": [logits.shape, boxes.shape]}).encode() + b"\n")
            got.append(len(stream.read(4 * 3 * SIZE * SIZE)))
            answer = logits.tobytes() + boxes.tobytes()
            sock.sendall(answer if end == "whole" else answer[:20])
    with socket.socket(socket.AF_UNIX) as listener:
        if end != "nobody":
            listener.bind(path)
            listener.listen()
            threading.Thread(target=serve, args=(listener,), daemon=True).start()
        find = Finder(words=tmp_path, path=path)
        if end != "whole":
            with pytest.raises(OSError):
                find(image)
            return
        people, sheets = find(image)
        assert got == [4 * 3 * SIZE * SIZE] and len(people) == len(sheets) == 1
        assert people[0][1:] == pytest.approx((480, 40, 800, 680), abs=1)  # the picture is wider than high, so it has a border


def test_the_one_in_front_is_found_although_people_sit_behind(tmp_path):
    """The video of 2026-12-25: the person at the desk is cut off below, so the detector is less sure than for the small people behind,
    whose boxes lie in the large one."""
    np = pytest.importorskip("numpy")
    image = pytest.importorskip("PIL.Image").new("RGB", (1280, 720))
    from hb_voice.kb002.people import Finder
    (tmp_path / "yoloe.classes.json").write_text(json.dumps(["person", "shirt"]))
    find = Finder(words=tmp_path)

    def seen(*rows):
        logits, boxes = np.full((1, len(rows), 2), -9, np.float32), np.zeros((1, len(rows), 4), np.float32)
        for i, (word, score, x0, y0, x1, y1) in enumerate(rows):
            logits[0, i, word] = np.log(score / (1 - score))
            boxes[0, i] = (x0 + x1) / 2560, (y0 + y1 + 560) / 2560, (x1 - x0) / 1280, (y1 - y0) / 1280
        find._run = lambda x: (logits, boxes)
        return [round(p.x0) for p in find(image)[0]]
    behind, front, shirt = (0, .7, 819, 269, 946, 454), (0, .19, 444, 205, 911, 718), (1, .4, 445, 371, 909, 718)
    assert seen(behind, front, shirt) == [444, 819]
    assert seen(behind, front) == [819]  # without clothes nobody knows
    assert seen(front[:1] + (.8,) + front[2:], (0, .5, 440, 200, 905, 700)) == [444]  # the same person again
