"""The head follows the person who talks with the robot: gaze.py, and its place behind the word of manners.py."""
import asyncio
import base64
import io
import math
import time
from types import SimpleNamespace as Some

import pytest
from hb_voice import gaze, manners, settings
from hb_voice.gaze import PITCH, YAW, Gaze, Lens, Person

LENS = Lens()


def pixel(yaw, pitch, head_yaw=0., head_pitch=0.):
    """Where something in this direction from the waist lies in the picture: the way of Lens.angles, forwards."""
    a, b, c = math.cos(yaw) * math.cos(pitch), math.sin(yaw), -math.cos(yaw) * math.sin(pitch)
    a, c = math.cos(head_pitch) * a - math.sin(head_pitch) * c, math.sin(head_pitch) * a + math.cos(head_pitch) * c
    a, b = math.cos(head_yaw) * a + math.sin(head_yaw) * b, math.cos(head_yaw) * b - math.sin(head_yaw) * a
    x, y, z = (sum(LENS.mount[i][j] * v for i, v in enumerate((a, b, c))) for j in range(3))
    angle, wide = math.acos(z), math.hypot(x, y)
    s = angle * angle
    bent = angle * (1 + s * (LENS.k[0] + s * (LENS.k[1] + s * (LENS.k[2] + s * LENS.k[3]))))
    return (LENS.cx + LENS.fx * bent * x / wide) / LENS.size[0], (LENS.cy + LENS.fy * bent * y / wide) / LENS.size[1]


@pytest.mark.parametrize("head", [(0., 0.), (.4, -.1), (-.5, .2)])
def test_a_pixel_gives_the_direction_from_the_waist_whatever_the_head_does(head):
    for yaw, pitch in ((0., 0.), (.4, -.1), (-.5, .1), (.1, -.3)):
        assert LENS.angles(*pixel(yaw, pitch, *head), *head) == pytest.approx((yaw, pitch), abs=1e-6)


def test_left_is_positive_and_up_is_negative():
    middle = pixel(0., 0.)
    assert LENS.angles(middle[0] - .1, middle[1], 0., 0.)[0] > .1 and LENS.angles(middle[0], middle[1] - .1, 0., 0.)[1] < -.1
    assert middle[1] < .4   # the camera looks down: straight ahead lies above the middle


class Room:
    """A picture and the watcher, both invented. faces: directions; bodies: boxes of the watcher."""

    def __init__(self, **more):
        from PIL import Image
        out = io.BytesIO()
        Image.new("RGB", (1280, 720)).save(out, "JPEG")
        self.jpeg, self.now, self.faces, self.told, self.head, self.teleop, self.asked = base64.b64encode(out.getvalue()).decode(), 100., [], {}, (0., 0.), False, 0
        self.gaze = Gaze(self.find, lens=LENS, glance=self.glance, bodies=lambda: self.told, quest=lambda: self.teleop, clock=lambda: self.now, **more)
        self.gaze._on = True

    def glance(self):
        self.asked += 1
        return {"jpeg": self.jpeg, "record": {"state_near_rpc_midpoint_proxy": {"q_rad": {"head_yaw_joint": self.head[0], "head_pitch_joint": self.head[1]}}}}

    def find(self, picture):
        wide, high = picture.size
        boxes = []
        for yaw, pitch, share in self.faces:
            u, v = pixel(yaw, pitch, *self.head)
            boxes.append(Some(box=((u - share / 2) * wide, (v - share / 2) * high, (u + share / 2) * wide, (v + share / 2) * high)))
        return boxes

    def body(self, x0, y0, x1, y1, score=.9):
        self.told = {"captured_at_s": self.now, "yaw_rad": self.head[0], "pitch_rad": self.head[1], "people": [[score, [x0, y0, x1, y1]]]}

    def nobody(self):
        self.told = {"captured_at_s": self.now, "yaw_rad": self.head[0], "pitch_rad": self.head[1], "people": []}

    def look(self, after=.2):
        self.now += after
        found = self.gaze.people()
        if found is not None:
            self.gaze.choose(*found)
        return self.gaze.aim


def test_the_head_turns_to_the_face_and_stays_there():
    room = Room()
    assert room.look() is None
    room.faces = [(.3, -.05, .06)]
    assert room.look() == pytest.approx((.3, -.05), abs=.01)
    for _ in range(10):      # the head is there now and sees the face in the middle: no swinging
        room.head = room.gaze.aim
        assert room.look() == pytest.approx((.3, -.05), abs=.01)


def test_a_shake_or_a_nod_does_not_lead_the_look_away():
    room = Room()
    room.faces = [(.1, 0., .06)]
    room.look()
    real = room.head = room.gaze.aim
    for step in range(12):                 # the picture is older than the pose: the face seems to lie elsewhere
        room.head = (real[0] + .35 * (-1) ** step, real[1])
        room.faces = [(.1 + .35 * (-1) ** step, 0., .06)]
        u, _ = pixel(.6, 0.)
        room.told = {"captured_at_s": room.now, "yaw_rad": 0., "pitch_rad": 0., "people": [[.9, [u - .1, .1, u + .1, .95]]]}
        assert room.look() == real
    room.head, room.faces, room.told = real, [(.1, 0., .06)], {}
    assert room.look() == real and room.look() == real


def test_the_limits_of_the_head():
    room = Room()
    room.faces = [(.9, -.4, .06)]
    assert room.look() == (YAW[1], PITCH[0])


def test_a_small_step_moves_nothing_and_a_large_one_is_followed():
    room = Room()
    room.faces = [(.1, 0., .06)]
    first = room.look()
    room.faces = [(.13, 0., .06)]
    assert room.look() == first
    room.faces = [(.25, 0., .06)]
    assert room.look()[0] == pytest.approx(.25, abs=.01)


def test_it_does_not_jump_between_two_people():
    room = Room()
    room.faces = [(.3, 0., .05), (-.3, 0., .04)]
    assert room.look()[0] > .25           # the nearer one
    room.faces = [(.3, 0., .04), (-.3, 0., .06)]
    for _ in range(20):
        assert room.look()[0] > .25       # the other one is nearer now, and it stays
    room.faces = [(-.3, 0., .06)]
    assert room.look()[0] > .25           # a missed face is no reason either
    for _ in range(9):
        room.look()
    assert room.gaze.aim[0] < -.25        # gone


def test_far_faces_are_not_the_one_who_talks():
    room = Room()
    room.faces = [(.3, 0., .015)]
    assert room.look() is None


def test_somebody_without_a_face_is_found_by_the_watcher():
    room = Room()
    room.body(.2, .02 - .01, .45, .99)     # very near: the box goes on above the picture
    yaw, pitch = room.look()
    assert yaw > .3 and pitch == PITCH[0]
    room.body(.4, .3, .5, .5)              # far away
    room.gaze._forget()
    assert room.look() is None
    room.body(.4, .1, .6, .9, score=.2)
    assert room.look() is None
    room.body(.4, .1, .6, .9)
    room.now += 5                          # an old picture
    assert room.look() is None


def test_a_person_who_turns_away_keeps_the_look_while_somebody_else_shows_a_face():
    room = Room()
    room.faces = [(.3, 0., .08)]
    room.look()
    u, _ = pixel(.3, 0.)
    room.faces = [(-.4, 0., .04)]
    for _ in range(20):
        room.body(u - .1, .1, u + .1, .95)
        assert room.look()[0] == pytest.approx(.3, abs=.03)


def test_the_look_stays_when_the_person_is_missed_and_ends_with_the_conversation():
    room = Room()
    room.faces = [(.3, 0., .06)]
    aim = room.look()
    room.faces = []
    for _ in range(40):
        room.nobody()
        assert room.look() == aim
    room.faces = [(-.3, 0., .06)]          # somebody else is there
    assert room.look()[0] < -.25
    room.faces = []
    assert room.gaze.look(False) is None
    room.gaze.look(True)
    room.nobody()
    assert room.look() is None


def test_no_new_picture_of_the_watcher_is_not_an_empty_room():
    room = Room()
    room.body(.2, .01, .6, .99)
    aim = room.look()
    assert aim is not None
    for _ in range(30):                    # Qwen works, the watcher stands aside
        assert room.look() == aim
    room.body(.2, .01, .6, .99, score=.33) # hardly recognised, but it is the one looked at
    assert room.look() == aim


def test_quest_has_the_camera_and_the_head_for_itself(tmp_path):
    room = Room()
    room.faces, room.teleop = [(.3, 0., .06)], True
    assert room.look() is None and room.asked == 0
    status = tmp_path / "status.env"
    assert gaze.quest(status) is False
    status.write_text("high_armed=1\nhigh_teleop=1\n")
    assert gaze.quest(status) is True


def test_no_picture_in_silence_and_none_beside_a_picture_for_an_answer():
    held = [False]
    room = Room(held=lambda: held[0])
    room.gaze._on = False
    room.gaze._clock = time.monotonic
    room.faces = [(.3, 0., .06)]

    async def talk():
        task = asyncio.create_task(room.gaze.run())
        await asyncio.sleep(.3)
        assert room.asked == 0
        room.gaze.look(True)
        await asyncio.sleep(.7)
        assert 2 <= room.asked <= 5 and room.gaze.look(True)[0] == pytest.approx(.3, abs=.01)
        held[0] = True
        await asyncio.sleep(.05)
        asked = room.asked
        await asyncio.sleep(.4)
        assert room.asked == asked and room.gaze.aim is not None     # it stands still, on the person
        held[0] = False
        assert room.gaze.look(False) is None
        await asyncio.sleep(.3)
        asked = room.asked
        await asyncio.sleep(.4)
        assert room.asked == asked
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(talk())


def test_nothing_reachable_is_no_error(monkeypatch):
    monkeypatch.setattr(gaze, "AGENT", ("127.0.0.1", 9))
    monkeypatch.setattr(gaze, "SEEN", "/nowhere/seen.sock")
    assert gaze.glance() is None and gaze.bodies() == {}


class Aim:
    """Stands for Gaze in manners.follow."""

    def __init__(self):
        self.on, self.holds, self.owes = False, False, False

    def held(self):
        return self.holds

    def due(self):
        return self.owes

    def look(self, on):
        self.on = on
        return (.25, -.1) if on else None


def test_the_look_stands_behind_the_word_and_ends_after_the_last_sound(tmp_path, monkeypatch):
    monkeypatch.setattr(gaze, "AFTER_S", .5)
    path, word, aim, busy = tmp_path / "voice_manner", [""], Aim(), [False]

    async def is_busy():
        return busy[0]

    async def talk():
        task = asyncio.create_task(manners.follow(lambda: word[0], path, lambda: True, busy=is_busy, gaze=aim))
        await asyncio.sleep(.25)
        assert not path.exists() and not aim.on           # silence: nothing at all
        word[0] = "listen"
        await asyncio.sleep(.25)
        assert path.read_text() == "listen head\n0.250 -0.100\n"
        word[0] = ""
        await asyncio.sleep(.25)
        assert path.read_text() == "\n0.250 -0.100\n"
        aim.holds = True                                   # a picture for the answer takes longer than that
        await asyncio.sleep(.6)
        await manners.still()
        assert path.read_text() == "\n0.250 -0.100\n"
        aim.holds = False
        await asyncio.sleep(.8)
        assert not path.exists() and not aim.on
        word[0], busy[0] = "short", True                   # a walk or a search has the head
        await asyncio.sleep(.5)
        assert not path.exists() and not aim.on
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert not path.exists()
    asyncio.run(talk())


def test_it_does_not_turn_away_while_the_answer_is_on_its_way(tmp_path, monkeypatch):
    monkeypatch.setattr(gaze, "AFTER_S", .3)
    monkeypatch.setattr(gaze, "ANSWER_S", 1.2)
    path, word, aim = tmp_path / "voice_manner", [""], Aim()

    async def talk():
        aim.owes = True
        task = asyncio.create_task(manners.follow(lambda: word[0], path, lambda: True, gaze=aim))
        await asyncio.sleep(.3)
        assert not aim.on              # nobody has spoken
        word[0] = "listen"
        await asyncio.sleep(.2)
        word[0] = ""
        await asyncio.sleep(.8)
        assert aim.on
        await asyncio.sleep(1.1)       # the answer never came
        assert not aim.on and not path.exists()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(talk())


@pytest.mark.parametrize("why, text, expected", [
    ("identity_check", "Ui giời, anh Khánh chứ ai!", "agree"), ("identity_check", "Ôi, chị Lan đây mà, sao mà quên được!", "agree"),
    ("identity_check", "Ơ, mình chưa nhận ra bạn. Bạn cho mình biết tên nha?", "decline"),
    ("identity_check", "Ui, mình chịu rồi, chưa nhận ra bạn. Bạn tên gì vậy?", "decline"),
    ("chat", "Có chứ, em nhớ anh mà!", "agree"), ("chat", "Mình cũng không biết nữa, bạn kể mình nghe đi!", "decline"),
    ("chat", "Cái đó mình chưa làm được đâu, để lần sau nha.", "decline"), ("trouble", "Lần này chưa được rồi, bạn nói lại nha.", "decline"),
    ("chat", "Hôm nay trời đẹp ghê. Mình không biết bạn thích đi đâu nhỉ?", "short"),      # not how the answer begins
    ("chat", "Bạn có biết không, voi là con vật to nhất trên cạn đó!", "short"), ("chat", "Bạn khỏe không?", "short"),
    ("chat", "Không sao, mình nói chuyện tiếp nha!", "short"), ("chat", "Không, mình không ăn được đâu.", "decline")])
def test_a_nod_for_yes_and_a_shake_for_no(why, text, expected):
    assert manners.classify_talk(why=why, text=text) == expected


def test_every_answer_to_do_you_know_me_nods_or_shakes():
    from hb_voice import sayings
    for text in sayings.YES_KNOWN:
        assert manners.classify_talk(why="identity_check", text=text.format(name="chị Hoa")) == "agree", text
    for text in sayings.NOT_KNOWN:
        assert manners.classify_talk(why="identity_check", text=text) == "decline", text


def test_one_line_switches_the_look_off_while_it_runs(tmp_path, monkeypatch):
    conf, path = tmp_path / "giong_noi.conf", tmp_path / "voice_manner"
    monkeypatch.setenv("HB_VOICE_SETTINGS", str(conf))
    asked = []

    class Aim:
        held = due = staticmethod(lambda: False)

        def look(self, on):
            asked.append(on)
            return (.2, .1) if on else None

    def set_to(value):
        conf.write_text(f"nhin_theo_nguoi = {value}\n", encoding="utf-8")
        for tell in settings.TOLD:
            tell()

    async def talk():
        task = asyncio.create_task(manners.follow(lambda: "short", path, lambda: True, gaze=Aim()))
        await asyncio.sleep(.25)
        assert path.read_text().split() == ["short", "0.200", "0.100"]   # on without a line about it
        for value, words in ((0, ["short"]), (1, ["short", "0.200", "0.100"])):
            set_to(value)
            await asyncio.sleep(.25)
            assert path.read_text().split() == words and asked[-1] is bool(value)   # off: nobody asks the camera, the motions stay
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    try:
        asyncio.run(talk())
    finally:
        monkeypatch.undo()
        for tell in settings.TOLD:
            tell()
