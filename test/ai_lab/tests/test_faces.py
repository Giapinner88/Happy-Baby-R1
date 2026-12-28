"""Who asked to be remembered is greeted by name later: the real turn chain with a stand-in camera and a stand-in model.

What matters everywhere: nobody is kept without a clear yes, no picture goes to the server, and an unsure look says no name."""
import asyncio
import json
import math
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_local_talk import rig_with  # noqa: E402
from test_quick_gesture import STARTED  # noqa: E402
from test_turn_taking import ACT, LONG, run  # noqa: E402
from hb_voice import faces, sayings  # noqa: E402
from hb_voice.kb002 import face_model  # noqa: E402
from hb_voice.kb002.person_identity import FaceSample, call_name, classify_identity_intent, introduces, is_confirm_no, is_confirm_yes  # noqa: E402

AN, BINH, CROWD, BLUR, BROKEN = "an", "binh", "crowd", "blur", None
VECTORS = {AN: [1., .1, 0.], BINH: [0., 1., .1]}
MODELS_HERE = all((faces.MODELS / faces.FOLDER / name).is_file() for name in faces.FILES)


def look(picture):
    if picture == CROWD:
        return face_model.Seen(2, 0., None, "several")
    if picture == BLUR:
        return face_model.Seen(1, 0., None, "blurred")
    return face_model.Seen(1, .9, VECTORS[picture], "ok")


class Camera:
    def __init__(self, *pictures):
        self.left, self.taken, self.forgotten = list(pictures), 0, 0

    async def picture(self):
        self.taken += 1
        shown = self.left.pop(0) if len(self.left) > 1 else self.left[0]
        if shown is BROKEN:
            raise RuntimeError("camera worker did not start")
        return SimpleNamespace(jpeg=shown)

    def forget_picture(self):
        self.forgotten += 1


@pytest.fixture
def meet(tmp_path, monkeypatch):
    def sample(model, picture, purpose):
        seen = look(picture)
        return FaceSample(seen.faces, seen.quality, seen.vector, face_model.VERSION)
    monkeypatch.setattr(faces, "sample_of", sample)
    path = tmp_path / faces.NAME

    def rig(*pictures, known=()):
        store = faces.open_store(path)
        for who, name in known:
            store.import_admin(admin_id=who, display_name=name, samples=[FaceSample(1, .9, VECTORS[who], face_model.VERSION)])
        made = rig_with(tmp_path, answers=STARTED)
        made.camera = Camera(*pictures)
        made.local.faces = faces.Faces(made.camera, faces.Memory(faces.open_store(path), load=lambda: None))
        made.people = lambda: [p.display_name for p in faces.open_store(path).active_profiles()]
        return made
    return rig


async def says(rig, *lines):
    for line in lines:
        await rig.say(line)
        await rig.quiet(LONG)
        await rig.robot_done()


def test_asked_agreed_kept_and_greeted_by_name_after_a_restart(meet):
    async def first(rig):
        await says(rig, "Mình là An, nhớ mặt mình nhé")
        assert "lần" in rig.said[-1] and "An" in rig.said[-1] and rig.camera.taken == 0 and rig.people() == []
        await says(rig, "Ừ, được")
        assert "An" in rig.said[-1] and rig.people() == ["An"] and rig.camera.taken == rig.camera.forgotten == 1
        assert rig.server.asked == []
    run(meet(AN), first)

    async def second(rig):
        await says(rig, "Chào R1")
        await rig.until(lambda: rig.ran)
        assert "An" in rig.said[-1] and rig.server.asked == [] and rig.camera.taken == 1
        assert rig.ran == ["perform_gesture"] and len(rig.said) == 1  # the name, and one wave beside it
    run(meet(AN), second)


@pytest.mark.parametrize("answer", ["Không", "Thôi", "Hôm nay trời đẹp quá"])
def test_without_a_yes_nothing_is_kept(meet, answer):
    async def story(rig):
        await says(rig, "Mình là An, nhớ mặt mình nhé", answer, "Ừ")
        assert rig.camera.taken == 0 and rig.people() == []
    run(meet(AN), story)


def test_a_yes_long_after_the_question_is_not_for_it(meet):
    async def story(rig):
        await says(rig, "Mình là An, nhớ mặt mình nhé")
        rig.local._core.v3_state.pending_enrollment["at"] -= 60
        await says(rig, "Ừ, được")
        assert rig.camera.taken == 0 and rig.people() == []
    run(meet(AN), story)


@pytest.mark.parametrize("shown", [CROWD, BLUR, BROKEN])
def test_a_bad_picture_is_never_called_saved(meet, shown):
    async def story(rig):
        await says(rig, "Mình là An, nhớ mặt mình nhé", "Ừ, được")
        assert ("chưa" in rig.said[-1] or "nhiều người" in rig.said[-1]) and rig.people() == []
    run(meet(shown), story)


def test_a_blink_gets_a_second_picture(meet):
    async def story(rig):
        await says(rig, "Mình là An, nhớ mặt mình nhé", "Ừ, được")
        assert rig.people() == ["An"] and rig.camera.taken == 2
    run(meet(BLUR, AN), story)


@pytest.mark.parametrize("shown", [BINH, CROWD, BLUR, BROKEN])
def test_an_unsure_look_says_no_name(meet, shown):
    async def story(rig):
        await says(rig, "Chào R1")
        assert rig.said and "An" not in rig.said[-1].split() and rig.camera.taken == 1
    run(meet(shown, known=[(AN, "An")]), story)


def test_nobody_known_means_no_picture(meet):
    async def story(rig):
        rig.server.script["Chào R1"] = [{"call": "perform_gesture"}]
        await rig.say("Chào R1")
        await rig.quiet(ACT)
        await rig.until(lambda: rig.said)
        assert rig.camera.taken == 0 and rig.ran == ["perform_gesture"]
    run(meet(AN), story)


def test_other_talk_takes_no_picture(meet):
    async def story(rig):
        await says(rig, "2 cộng 3 bằng mấy", "Con nhớ bà quá", "Tạm biệt")
        assert rig.camera.taken == 0
    run(meet(AN, known=[(AN, "An")]), story)


def test_asked_who_it_is(meet):
    async def story(rig):
        await says(rig, "Bạn có nhận ra mình không?")
        assert "An" in rig.said[-1] and rig.server.asked == []
    run(meet(AN, known=[(AN, "An")]), story)


def test_words_that_are_not_certain_keep_nobody(meet):
    """KB002 begins before the end of the turn is known."""
    async def story(rig):
        await says(rig, "Mình là An, nhớ mặt mình nhé")
        over = asyncio.Event()
        rig.local.faces.may_look = lambda: asyncio.sleep(0, True)
        task = asyncio.create_task(rig.local.prepare("Ừ, được", over))
        await asyncio.sleep(.2)
        assert rig.camera.taken == 0 and rig.people() == []
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        rig.local.undo()
        assert (await rig.local.answer("Không", None))[0] and rig.people() == []
    run(meet(AN), story)


def test_taken_back_before_it_was_heard(meet):
    async def story(rig):
        rig.local.faces.may_look = lambda: asyncio.sleep(0, True)
        await rig.local.answer("Mình là An, nhớ mặt mình nhé", None)
        await rig.local.answer("Ừ, được", None)
        assert rig.people() == ["An"]
        rig.local.undo()
        assert rig.people() == []
    run(meet(AN), story)


@pytest.mark.parametrize("words, intent", [
    ("Nhớ mặt mình nhé", "request_enroll"), ("Nhớ tên mình nhé", "request_enroll"), ("Lưu khuôn mặt của tôi đi", "request_enroll"),
    ("Mình là Bình, nhớ mình nhé", "request_enroll"), ("Bạn có nhận ra tôi không", "check_recognition"), ("Bạn còn nhớ mình không?", "check_recognition"),
    ("Bạn có biết mình là ai không", "check_recognition"), ("Con nhớ bà quá", None), ("Nhớ tên cô ấy", None), ("Bạn có nhớ tên mình không?", None),
    ("Mình không nhớ mặt anh ấy", None), ("Đừng quên tên con nha", None), ("Nhớ tên anh thôi, đừng chụp", "session_only"),
    ("Chụp và lưu mặt mình để lần sau nhận ra nhé", "direct_enroll")])
def test_what_asks_to_be_remembered(words, intent):
    assert classify_identity_intent(words)[0] == intent


def test_the_store_sees_what_the_admin_tool_writes(tmp_path):
    running, admin = (faces.open_store(tmp_path / faces.NAME) for _ in range(2))
    assert not running.has_active_profiles()
    assert admin.import_admin(admin_id="1", display_name="An", samples=[FaceSample(1, .9, VECTORS[AN], face_model.VERSION)])["status"] == "created"
    assert running.has_active_profiles()
    admin.delete_profile(admin.admin_to_person["1"], verified=True)
    assert not running.has_active_profiles()
    assert "jpeg" not in json.dumps(json.loads((tmp_path / faces.NAME).read_text(encoding="utf-8")))


def test_no_state_folder_or_no_model_leaves_everything_as_it_was(tmp_path, monkeypatch):
    faces.service_memory.cache_clear()
    monkeypatch.delenv("STATE_DIRECTORY", raising=False)
    assert faces.service_memory() is None
    faces.service_memory.cache_clear()
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    monkeypatch.setattr(faces, "MODELS", tmp_path)
    assert faces.service_memory() is None
    faces.service_memory.cache_clear()


def test_points_are_turned_upright():
    import numpy as np
    turn = np.array([[0., -2.], [2., 0.]])
    a, b, c, d, e, f = face_model.upright(np.array(face_model.UPRIGHT) @ turn.T + [300, 200])
    assert np.allclose([a, b, c, d, e, f], [0, -2, 300, 2, 0, 200], atol=1e-6)


@pytest.mark.skipif(not MODELS_HERE, reason="the model files are not in git")
def test_the_real_models_are_the_tested_ones_and_see_nobody_in_an_empty_picture():
    from PIL import Image
    model = faces.load_model()
    assert model(Image.new("RGB", (1280, 720))).why == "nobody"
    assert len(model.describe(Image.new("RGB", (112, 112), "gray"))) == 512


# ---------------------------------------------------------------- somebody says who they are
def test_a_name_alone_leads_to_the_question_and_any_yes_will_do(meet):
    async def story(rig):
        await says(rig, "Chào robot, mình là An")
        assert "An" in rig.said[-1] and "lần" in rig.said[-1] and rig.camera.taken == 0 and rig.ran == []
        await says(rig, "Đúng rồi, mình là An đây")
        assert rig.people() == ["An"] and "lưu" not in " ".join(rig.said) and rig.server.asked == []
    run(meet(AN), story)


def test_a_name_is_asked_about_once(meet):
    async def story(rig):
        await says(rig, "Mình là An", "Thôi khỏi", "Mình là An")
        assert rig.camera.taken == 0 and rig.people() == [] and sum("lần sau" in line or "lần tới" in line for line in rig.said) == 1
    run(meet(AN), story)


def test_another_name_is_asked_again_before_it_is_kept(meet):
    async def story(rig):
        await says(rig, "Mình là An", "Không, mình là Ân")
        assert "Ân" in rig.said[-1] and rig.people() == []
        await says(rig, "Ừ chuẩn rồi")
        assert rig.people() == ["Ân"]
    run(meet(AN), story)


def test_an_unclear_face_may_be_shown_again(meet):
    async def story(rig):
        await says(rig, "Mình là An", "Ừ")
        assert rig.people() == [] and rig.camera.taken == 3
        rig.camera.left = [AN]
        await says(rig, "Rồi nè")
        assert rig.people() == ["An"]
    run(meet(BLUR), story)


def test_the_greeting_for_an_elder_is_em(meet):
    async def story(rig):
        rig.local.faces.store.update_profile(rig.local.faces.store.admin_to_person[AN], call_name="anh Khánh")
        await says(rig, "Chào R1")
        assert "m chào anh" in rig.said[-1] and "anh Khánh" in rig.said[-1] and "bạn" not in rig.said[-1]
    run(meet(AN, known=[(AN, "Khánh")]), story)


@pytest.mark.parametrize("words", [
    "Ừ", "Ừ đúng rồi", "Mình là Nam", "Nam đây", "Đúng rồi bạn ơi, mình tên là Nam", "Chuẩn luôn", "Ok nhìn đi", "Được chứ, không sao đâu", "Vâng ạ", "Dạ phải ạ",
    "Có chứ sao lại không", "Thoải mái đi", "Không vấn đề gì", "Tất nhiên rồi", "Đồng ý", "Ừ, nhớ mặt mình nhé"])
def test_many_ways_to_agree(words):
    assert is_confirm_yes(words, "Nam") and not (is_confirm_no(words) and not is_confirm_yes(words, "Nam"))


@pytest.mark.parametrize("words", [
    "Không", "Thôi", "Đừng nhìn", "Không được đâu", "Mình không thích", "Để sau đi", "Ừ nhưng mà để lúc khác", "Mình ngại lắm", "Sai rồi", "Chưa được", "Khoan đã",
    "Nam không muốn đâu", "Mấy giờ rồi", "Ừ, 2 cộng 3 bằng mấy", "Kể chuyện đi", "Hôm nay trời đẹp quá", "Nam là tên gì vậy"])
def test_what_is_no_yes(words):
    assert not is_confirm_yes(words, "Nam")


@pytest.mark.parametrize("words, name", [
    ("Mình là Nam", "Nam"), ("Chào robot, mình tên là Nam nhé", "Nam"), ("Xin chào, anh là Khánh", "Khánh"), ("Mình là anh Khánh nè", "Khánh"), ("Tôi tên Nguyễn Văn Nam", "Nguyễn Văn Nam"),
    ("Con tên là Bo", None), ("Mình là Nam, hôm nay có gì vui", None), ("Mình là người Việt", None), ("Đây là bạn Nam", None), ("Mình không phải là Nam", None), ("Hôm nay vui quá", None)])
def test_who_introduces_themselves(words, name):
    assert introduces(words) == name


def test_how_somebody_wants_to_be_called():
    assert [call_name(*x) for x in (("Mình là Nam", "Nam"), ("Anh là Nam", "Nam"), ("Mình là anh Nam", "Nam"), ("Cô tên là Lan", "Lan"))] == ["Nam", "anh Nam", "anh Nam", "cô Lan"]


def test_every_sentence_fits_every_name():
    for name in ("Nam", "anh Khánh", "cô Lan"):
        for _ in range(12):
            assert name.split()[-1] in sayings.known(name) and "{" not in sayings.known(name)
    assert sayings.known("cô Lan").lower().count("cháu") >= 1
    assert all("lần" in line for line in (*sayings.FACE_ASK, *sayings.FACE_RENAMED))
    assert not any("lưu" in line for group in (sayings.FACE_ASK, sayings.FACE_KEPT, sayings.FACE_RENAMED, sayings.FACE_UNCLEAR) for line in group)


def test_greetings_differ_and_do_not_guess_how_long_ago_it_was():
    for name in ("Nam", "anh Khánh"):
        said = [sayings.known(name) for _ in range(8)]
        assert len(set(said[:7])) == 7
    lines = [line for group in (*sayings.KNOWN.values(), sayings.YES_KNOWN) for line in group]
    assert not any(word in line.lower() for line in lines for word in ("lâu", "hôm qua", "lúc nãy", "hồi nãy"))


def test_not_known_asks_for_the_name_and_goes_on_from_there(meet):
    async def story(rig):
        await says(rig, "Bạn có nhận ra mình không?")
        assert "tên" in rig.said[-1] and rig.people() == []
        await says(rig, "Nam")
        assert "Nam" in rig.said[-1] and "lần" in rig.said[-1] and rig.people() == []
        await says(rig, "Đúng rồi")
        assert rig.people() == ["Nam"] and rig.server.asked == []
    run(meet(AN), story)


def test_a_yes_is_no_name(meet):
    async def story(rig):
        await says(rig, "Bạn có nhận ra mình không?", "Đúng", "Ừ")
        assert rig.people() == [] and rig.camera.taken == 0
    run(meet(AN), story)


def test_photos_from_both_sides_are_one_person_but_a_stranger_among_them_is_not(tmp_path):
    def at(degrees, other=0.0):
        a = math.radians(degrees)
        return FaceSample(1, 1.0, [math.cos(a), math.sin(a), other], "v")

    store = faces.open_store(tmp_path / "people.json")
    # left and right are too far from each other (cos 100 deg < 0), the front view matches both; any order works
    sides = [at(-50), at(0), at(50)]
    assert store.import_admin(admin_id="a", display_name="Khánh", samples=sides)["status"] == "created"
    mixed = faces.open_store(tmp_path / "other.json").import_admin(admin_id="b", display_name="Nam", samples=[*sides, at(0, 9.0)])
    assert mixed["reason"] == "inconsistent_samples"


HOUR, NOW = 3600., 1_800_000_000.


def kind_of(line):
    return "long" if "lâu" in line.lower() else "today" if "hôm nay" in line.lower() and "lại" in line.lower() else "plain"


@pytest.mark.parametrize("name", ["Nam", "anh Khánh", "cô Lan"])
@pytest.mark.parametrize("away, kind", [(None, "plain"), (60., "plain"), (11.9 * HOUR, "plain"), (12 * HOUR, "today"), (23.9 * HOUR, "today"), (24 * HOUR, "long"), (900 * HOUR, "long")])
def test_the_greeting_fits_how_long_somebody_was_away(name, away, kind):
    for _ in range(25):
        line = sayings.known(name, away)
        assert kind_of(line) == kind and name.split()[-1] in line and "{" not in line
        assert ("chào" in line.lower() or name == "Nam" or kind == "long") and line[0].isupper()


def test_every_greeting_of_a_known_person_is_a_cheerful_one():
    """The user wanted it livelier (2026-12-28): each of them shows joy or an invitation, none is a bare "Chào Nam!"."""
    joy = ("vui", "mừng", "thích", "phấn khởi", "nhớ", "hay quá", "tươi", "chơi", "nhận ra", "ôi", "!")
    for group in (sayings.KNOWN, sayings.KNOWN_AGAIN, sayings.KNOWN_TODAY, sayings.KNOWN_LONG, sayings.NAMED, sayings.KNOWN_SHORT):
        for kind, lines in group.items():
            for line in lines:
                assert any(word in line.lower() for word in joy[:-1]) and "!" in line and "{name}" in line and len(line.split()) <= 18, line
                assert kind == "friend" or "bạn" not in line and "mình nhớ" not in line and "{you}" in line or "{name}" in line, line
    assert not any(word in line for lines in sayings.NAMED.values() for line in lines for word in ("nhận ra", "nhớ", "gặp lại"))


def test_a_name_that_was_only_told_is_used_but_not_for_the_next_visitor(meet):
    async def story(rig):
        core, now = rig.local._core, [1000.]
        core.ledger.clock = lambda: now[0]
        core.memory._facts["name"] = "Khánh"
        first, _ = await rig.local.answer("Chào R1", None)
        assert "Khánh" in first
        core.v3_state.user_honorific = "anh"
        second, _ = await rig.local.answer("Chào R1", None)
        assert "m chào anh" in second and "bạn" not in second
        now[0] += 200
        later, _ = await rig.local.answer("Chào R1", None)
        assert "Khánh" not in later
    run(meet(AN), story)


def reopened(path, now, tick=0.):
    """The store of a service that has just started."""
    store = faces.open_store(path)
    store.clock, store.steady = (lambda: now), (lambda: tick)
    return store


def test_the_last_meeting_survives_a_restart_and_a_wrong_clock_claims_nothing(tmp_path):
    path = tmp_path / "people.json"
    store = reopened(path, NOW)
    who = store.import_admin(admin_id="k", display_name="Khánh", samples=[FaceSample(1, .9, VECTORS[AN], face_model.VERSION)])["person_id"]
    assert store.met(who) is None  # added from photos, never met
    assert reopened(path, NOW + 30 * HOUR).met(who) == 30 * HOUR
    unset = reopened(path, 5000.)
    assert unset.met(who) is None  # 1970, and the right time stays
    unset.clock, unset.steady = (lambda: NOW + 90 * HOUR), (lambda: 60.)
    assert unset.met(who) == 60.  # the clock was set in between, it is one minute all the same
    assert reopened(path, NOW + 80 * HOUR).met(who) is None  # before the last meeting
    broken = reopened(path, NOW + 200 * HOUR)
    broken._inject_write_error = True
    assert broken.met(who) == 120 * HOUR


def test_a_long_absence_is_greeted_once_and_again_when_nobody_heard_it(meet):
    async def story(rig):
        rig.local.faces.may_look = lambda: asyncio.sleep(0, True)
        store = rig.local.faces.store
        who = store.active_profiles()[0].person_id
        store.clock = lambda: NOW
        store.met(who)
        store._met.clear()  # restarted
        store.clock = lambda: NOW + 50 * HOUR
        first, _ = await rig.local.answer("Chào R1", None)
        assert kind_of(first) == "long"
        rig.local.undo()
        again, _ = await rig.local.answer("Chào R1", None)
        assert kind_of(again) == "long"
        after, _ = await rig.local.answer("Chào R1", None)
        assert kind_of(after) == "plain"
    run(meet(AN, known=[(AN, "anh An")]), story)


def test_a_small_or_soft_face_is_known_again_but_not_kept(monkeypatch):
    class Model(face_model.FaceModel):
        def __init__(self, width):
            self.width = width

        def find(self, image):
            return [face_model.Face(.9, (0., 0., self.width, self.width), ((10., 10.), (20., 10.), (15., 15.), (11., 20.), (19., 20.)))]

        cut = describe = lambda self, *_: [1.]
    monkeypatch.setattr(face_model, "sharpness", lambda face: 3.)
    assert [Model(60)(None, limits).why for limits in (face_model.KEEP, face_model.ADD, face_model.KNOW)] == ["blurred", "blurred", "ok"]
    monkeypatch.setattr(face_model, "sharpness", lambda face: 30.)
    assert [Model(30)(None, limits).why for limits in (face_model.KEEP, face_model.KNOW)] == ["small", "ok"]
    assert Model(20)(None, face_model.KNOW).why == "small"


def test_the_model_is_ready_before_anybody_is_known(tmp_path):
    """Loaded and run once at the start, and only once: no greeting pays for it."""
    ran = []

    class Model:
        def find(self, image):
            ran.append("find")

        def describe(self, image):
            ran.append("describe")

    def load():
        ran.append("load")
        return Model()

    async def twice():
        memory = faces.Memory(faces.open_store(tmp_path / "people.json"), load=load)
        await memory.warm()
        await memory.warm()

    asyncio.run(twice())
    assert ran == ["load", "find", "describe"]
