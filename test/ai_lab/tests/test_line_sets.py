"""The standard and the Nghe An set of sentences: never mixed, changed without a restart. And the settings file of the voice."""
import ast
import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path[:0] = [str(ROOT / "voice"), str(ROOT / "assistant/runtime"), str(ROOT / "assistant/app"), str(ROOT / "integration/scripts")]
from hb_voice import deeds, inner_text, line_switch, lines, movement, own_lines, sayings, settings  # noqa: E402
from hb_voice.openai_reader import INSTRUCTIONS, OpenAIReader  # noqa: E402

APPROVED = "32c30f01bae06470c035316ecfc9f15aba0272054fa193df6fe304551adcf94a"
COMMAND = ROOT / "integration/scripts/giong_noi.py"


@pytest.fixture(autouse=True)
def standard_again(monkeypatch, tmp_path):
    monkeypatch.setenv("HB_VOICE_SETTINGS", str(tmp_path / "giong_noi.conf"))
    monkeypatch.setenv("HB_LINES_STATUS", str(tmp_path / "status.json"))
    monkeypatch.delenv("HB_LINE_SET", raising=False)
    monkeypatch.delenv("STATE_DIRECTORY", raising=False)
    lines.use(None)
    yield
    lines.use(None)


def nghe_an():
    return lines.load("nghe_an", own_lines.LINES)


# ---------------------------------------------------------------- the sets
def test_the_standard_set_changes_nothing():
    said = {"answer": "Mình dừng rồi nhé."}
    assert lines.active() == "mac_dinh" and lines.out("Tuân lệnh!") == "Tuân lệnh!" and lines.in_result(said) is said
    assert lines.style() == "" and lines.plain("mần nì") == "mần nì" and nghe_an() is not None and lines.active() == "mac_dinh"


def test_the_sound_that_was_paid_for_is_found_again(monkeypatch, tmp_path):
    """The user had 194 sentences made and approved them on 2026-12-24. Another word in them would be paid again."""
    found = nghe_an()
    needed = found.sound_needed(found.kept)
    assert len(needed) == 194 and hashlib.sha256("\n".join(sorted(needed)).encode()).hexdigest() == APPROVED
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    reader = OpenAIReader(api_key="x")
    instructions, store = reader.store_of(found)
    assert hashlib.sha256(instructions.encode()).hexdigest()[:12] == "dd7aeb3c2e15" and instructions == INSTRUCTIONS.replace("giọng miền Bắc", "giọng Nghệ An")
    name = hashlib.sha256("openai/gpt-realtime-2.1-mini/marin/dd7aeb3c2e15\x0024000\0Tuân lệnh nghe!".encode()).hexdigest()[:32] + ".pcm"
    assert store._path("Tuân lệnh nghe!") == tmp_path / "own_lines_nghe_an" / name
    assert reader.store_of(None)[1]._path("Tuân lệnh!").parent == tmp_path / "own_lines"
    assert store.get("Tuân lệnh!") is None and not store.wants("Tuân lệnh!") and store.wants("Tuân lệnh nghe!")


def spoken():
    """Every whole sentence in the modules that only hold what the robot says."""
    letters = re.compile(r"[ăâđêôơưáàảãạắằẳẵặấầẩẫậéèẻẽẹếềểễệíìỉĩịóòỏõọốồổỗộớờởỡợúùủũụứừửữựýỳỷỹỵ]", re.I)
    for file in ("assistant/runtime/r1_assistant/service.py", "assistant/runtime/r1_assistant/backends.py", "voice/hb_voice/sayings.py",
                 "assistant/runtime/r1_assistant/way_lines.py", "assistant/runtime/r1_assistant/far_lines.py", "voice/hb_voice/waiting.py",
                 "voice/hb_voice/movement.py", "voice/hb_voice/social_gesture.py", "voice/hb_voice/kb002/router.py", "voice/hb_voice/kb002/gestures.py"):
        tree = ast.parse((ROOT / file).read_text(encoding="utf-8"))
        inside = {id(part) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr) for part in node.values}
        inside |= {id(node.body[0].value) for node in ast.walk(tree) if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                   and node.body and isinstance(node.body[0], ast.Expr)}
        for node in ast.walk(tree):
            if id(node) not in inside and (isinstance(node, ast.JoinedStr) or isinstance(node, ast.Constant) and isinstance(node.value, str)):
                text = node.value if isinstance(node, ast.Constant) else "".join(
                    part.value if isinstance(part, ast.Constant) else "{" + ast.unparse(part.value) + "}" for part in node.values)
                text = text.strip()
                if letters.search(text) and text[-1] in ".!?" and text[0].isupper() and not re.search(r"[\\|]", text):
                    yield file, text


def test_no_sentence_is_missing_in_the_set():
    found = nghe_an()
    assert not found.missing(own_lines.LINES)
    everything = json.loads((lines.FOLDER / "nghe_an.json").read_text(encoding="utf-8"))
    known = {lines._clean(line) for part in ("kept", "new", "other") for line in everything[part]}
    assert not [(file, text) for file, text in spoken() if lines._clean(text) not in known]


def test_every_sentence_of_the_robot_is_changed_as_a_whole_and_only_once():
    lines.use(nghe_an())
    dialect = set(lines.current().lines(own_lines.LINES))
    for line in own_lines.LINES:
        said = lines.out(line)
        assert said in dialect and lines.out(said) == said and lines.back(said) == line
    two = lines.out("Mình dừng rồi nhé. Tuân lệnh!")
    assert "Tuân lệnh nghe!" in two and "nhé" not in two
    assert lines.out("Con voi nặng khoảng năm tấn.") == "Con voi nặng khoảng năm tấn."


def groups():
    """(name, sentences) of every group of the standard set."""
    for name, value in vars(sayings).items():
        if name.isupper() and name != "PREPARED":
            for key, group in value.items() if isinstance(value, dict) else value._asdict().items() if isinstance(value, sayings.Search) else [("", value)]:
                if isinstance(group, tuple):
                    yield f"{name} {key}", group


def test_every_group_and_every_entry_can_be_said_again_and_again():
    found = nghe_an()
    chosen = dict(groups())
    assert {"TAKEN look", "SEARCHING long", "WAY_PERSON "} <= set(chosen)
    for name, group in (*chosen.items(), *found.whole.items(), ("one sentence twice", ("Tuân lệnh!",) * 2), ("two sentences", ("a", "b", "a", "b"))):
        said = [sayings.pick(group) for _ in range(30)]
        assert set(said) <= set(group), name
        assert len(set(group)) == 1 or not any(one == next_ for one, next_ in zip(said, said[1:])), name


def test_no_sentence_stands_twice_in_its_group():
    assert not [name for name, group in (*groups(), *nghe_an().whole.items()) if len(set(group)) != len(group)]


def misplaced(standard, said):
    """Whether these words cannot stand for the standard ones: a sentence for a mere word, or another place to fill in."""
    def places(text):
        return {name.removesuffix("_cap").removesuffix("_w") for name, _, _ in lines._holes(text)}
    ends = standard[-1] in ".!?"
    return places(standard) != places(said) or standard[0].islower() and (not said[0].islower() or said[-1] in ".!?" and not ends)


def test_no_row_has_slipped_to_another_key():
    data = json.loads((lines.FOLDER / "nghe_an.json").read_text(encoding="utf-8"))
    rows = [(standard, line) for part in ("kept", "new", "other") for standard, said in data[part].items() for line in ([said] if isinstance(said, str) else said)]
    assert len(rows) > 800 and not [row for row in rows if misplaced(*row)]
    for row in (("người", "Khi nãy mình nhìn quanh mà chưa thấy ai cả."), ("cảm ơn", "Không có chi mô!"), ("Có %d người nha.", "Có %d người, %d ngón nghe."),
                ("Còn %s nữa nha bạn.", "Không có chi mô!"), ("Chào {call}!", "Chào {name} hè!")):
        assert misplaced(*row), row


def test_what_was_counted_before_is_told_in_the_right_words():
    lines.use(nghe_an())
    for standard, said in (("Lúc nãy mình nhìn quanh chưa thấy ai cả.", "Khi nãy mình nhìn quanh mà chưa thấy ai cả."),
                           ("Lúc nãy bạn đang nắm tay lại đó.", "Khi nãy bạn đang nắm tay lại đó."),
                           ("Lúc nãy mình đếm được 3 người đó.", "Khi nãy mình đếm được 3 người đó.")):
        assert lines.out(standard) == said


def test_a_name_inside_a_sentence_stays():
    lines.use(nghe_an())
    said = lines.out("Có cái ghế đỏ chắn đường rồi, bạn dời ra giúp mình nhé.")
    assert said == "Có cái ghế đỏ chắn đàng rồi, bạn dời ra giúp mình với hè." and lines.out(said) == said


def test_what_the_service_puts_together_is_changed_too():
    from r1_assistant import service
    lines.use(nghe_an())
    said = lines.out(service.busy_answer({"action": "turn", "query": "front"}, "approach", "cái ghế", promised=True))
    assert "đàng trước" in said and "cái ghế" in said and not re.search(r"nha|nhé|phía trước", said)


def test_a_walk_is_still_asked_about_and_agreed_to():
    lines.use(nghe_an())
    for direction, questions in movement._ASK.items():
        for metres in (0.3, 0.5, 1.0):
            for question in questions:
                walk = movement.Walk(direction, metres, 0, 0.0, question=question.format(far=movement.far(metres)))
                said = lines.out(walk.question)
                assert said != walk.question and walk.is_asked_in(said), said
                assert not movement.Walk("backward" if direction == "forward" else "forward", metres, 0, 0.0).is_asked_in(said)


def test_a_claim_in_the_other_words_is_still_a_claim():
    lines.use(nghe_an())
    assert deeds.claimed("Mình quay xong rồi nì.") == {"turn": True} and "find" in deeds.claimed("Mình đã chộ cái ghế rồi hè.")
    assert deeds.claimed("Dừ mình đạ quay xong rồi nầy.") == {"turn": True}


def test_the_other_words_for_no_are_a_no():
    lines.use(nghe_an())
    for text in ("Mình vẫn nỏ tìm thấy cái ghế.", "Mình nỏ thấy cái ghế mô.", "Mình nỏ chộ cái ghế rồi.", "Mình nỏ quay được rồi.", "Mình vẫn nỏ đi tới cái ghế.",
                 "Mình nỏ mần được.", "Mình nỏ mần được mô, mình nỏ vẫy tay rồi."):
        assert deeds.claimed(text) == {}, text
    for text in ("Mình nỏ đi được.", "Mình nỏ thể đi mô.", "Mình nỏ có chân."):
        assert deeds.denies(text), text
    for text in ("Mình nỏ thấy cái ghế.", "Mình nỏ mần được.", "Dừ mình nỏ đi được xa."):
        assert not deeds.denies(text), text
    lines.use(None)
    assert "find" in deeds.claimed("Mình vẫn nỏ tìm thấy cái ghế.")  # the standard set has no such word


def test_ok_is_one_word_in_every_spelling():
    from hb_voice.openai_reader import _words
    assert _words("Ô cê bạn ơi!") == _words("ô kê bạn ơi") == _words("OK bạn ơi.") == ["ok", "bạn", "ơi"]


def test_the_result_of_a_tool_comes_back_as_it_came():
    lines.use(nghe_an())
    result = {"status": "stopped", "answer": "Mình dừng rồi nhé.", "guidance": "Mình dừng rồi nhé."}
    twice = json.loads(json.loads(lines.in_result(json.dumps(json.dumps(result)))))
    assert twice["answer"] in lines.current().own and twice["guidance"] == result["guidance"] and lines.in_result("no json") == "no json"


def test_a_sentence_that_a_model_quotes_is_changed_before_the_reader():
    lines.use(nghe_an())
    assert asyncio.run(inner_text.InnerTextFilter().filter("Tuân lệnh!")) == "Tuân lệnh nghe!"


@pytest.mark.parametrize("change", ["lacks", "empty", "places", "broken"])
def test_a_set_with_a_fault_is_not_used_at_all(change, monkeypatch, tmp_path):
    data = json.loads((lines.FOLDER / "nghe_an.json").read_text(encoding="utf-8"))
    if change == "lacks":
        del data["kept"]["Tuân lệnh!"]
    elif change == "empty":
        data["kept"]["Tuân lệnh!"] = []
    elif change == "places":
        data["other"]["Chào {name}!"] = "Chào {who} nghe!"
    (tmp_path / "nghe_an.json").write_text("{" if change == "broken" else json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(lines, "FOLDER", tmp_path)
    monkeypatch.setenv("HB_LINE_SET", "nghe_an")
    line_switch.begin()
    state = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert lines.active() == "mac_dinh" and state["state"] == "refused" and state["reason"]


def test_an_unknown_name_keeps_the_present_set(monkeypatch):
    monkeypatch.setenv("HB_LINE_SET", "hue")
    line_switch.begin()
    assert lines.active() == "mac_dinh"


# ---------------------------------------------------------------- the change while the robot runs
class Robot:
    """The voice around follow(): whether it speaks, whether a task runs, how much sound is missing."""

    def __init__(self, tmp_path):
        self.quiet, self.task, self.without_sound, self.changes = True, False, 0, []
        self.file, self.state_file = tmp_path / "giong_noi.conf", tmp_path / "status.json"

    async def busy(self):
        return self.task

    async def changed(self):
        self.changes.append(lines.active())

    def want(self, name):
        self.file.write_text(settings.text({"bo_cau": name}), encoding="utf-8")
        os.utime(self.file, ns=(0, len(self.changes) + hash(name) % 10**9 + 1))

    @property
    def state(self):
        return json.loads(self.state_file.read_text(encoding="utf-8"))["state"]

    def run(self, story):
        async def go():
            task = asyncio.create_task(line_switch.follow(idle=lambda: self.quiet, busy=self.busy, sound_missing=lambda found: self.without_sound,
                                                          changed=self.changed, look_s=.005))
            try:
                await story()
            finally:
                task.cancel()
        asyncio.run(asyncio.wait_for(go(), 10))


def test_the_set_changes_there_and_back(tmp_path):
    robot = Robot(tmp_path)

    async def story():
        for name in ("nghe_an", "mac_dinh", "nghe_an"):
            robot.want(name)
            await asyncio.sleep(.15)
            assert lines.active() == name and robot.state == "active"
    robot.run(story)
    assert robot.changes == ["nghe_an", "mac_dinh", "nghe_an"]


@pytest.mark.parametrize("what", ["quiet", "task"])
def test_it_waits_for_the_end_of_a_sentence_and_of_a_task(what, tmp_path):
    robot = Robot(tmp_path)

    async def story():
        setattr(robot, what, what == "task")
        robot.want("nghe_an")
        await asyncio.sleep(.15)
        assert lines.active() == "mac_dinh" and robot.state == "waiting" and robot.changes == []
        robot.quiet, robot.task = True, False
        await asyncio.sleep(.15)
        assert lines.active() == "nghe_an" and robot.state == "active"
    robot.run(story)


def test_without_its_sound_the_present_set_stays(tmp_path):
    robot = Robot(tmp_path)

    async def story():
        robot.without_sound = 3
        robot.want("nghe_an")
        await asyncio.sleep(.15)
        assert lines.active() == "mac_dinh" and robot.state == "refused" and robot.changes == []
        assert "3" in json.loads(robot.state_file.read_text(encoding="utf-8"))["reason"]
    robot.run(story)


def test_what_sound_is_missing_is_counted_on_the_disk(monkeypatch, tmp_path):
    reader, found = OpenAIReader(api_key="x"), nghe_an()
    assert reader.sound_missing(found) == 0  # nothing is kept here at all, as in the simulation
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    needed = found.sound_needed(own_lines.LINES)
    assert reader.sound_missing(found) == len(needed) > 180
    store = reader.store_of(found)[1]
    store._folder.mkdir()
    for line in needed:
        store._path(line).write_bytes(b"\x01\x02" * 100)
    assert reader.sound_missing(found) == 0
    assert OpenAIReader(api_key="x", voice="cedar").sound_missing(found) == len(needed)  # another voice has not read them


def test_the_reader_goes_over_at_once_and_makes_only_the_active_set(monkeypatch, tmp_path):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    monkeypatch.setattr(own_lines, "FILL_QUIET_S", 0)
    monkeypatch.setattr(own_lines, "LINES", ("Tuân lệnh!", "Được luôn!"))

    class Host:
        def create_task(self, work):
            return asyncio.ensure_future(work)

        async def cancel_task(self, task):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    class Socket:
        closed = False

        async def close(self):
            self.closed = True

    async def story():
        reader, made = OpenAIReader(api_key="x"), []
        reader.attach(Host())

        async def nothing():
            await asyncio.Event().wait()

        async def make(text):
            made.append((text, reader.instructions))
        reader._work = reader._keep_contexts = nothing
        reader._make, reader.idle = make, lambda: True
        reader.start()
        await asyncio.sleep(.7)
        assert made == []  # nobody was spoken to yet
        old = reader._socket = Socket()
        lines.use(lines.load("nghe_an"))
        await reader.use_lines()
        assert old.closed and reader._socket is None and "giọng Nghệ An" in reader.instructions
        reader._read_at = 0.
        await asyncio.sleep(1.8)
        assert {text for text, _ in made} == {"Tuân lệnh nghe!", "Được luôn nghe bạn!"} and {how for _, how in made} == {reader.instructions}
        await reader.stop()
    asyncio.run(asyncio.wait_for(story(), 20))


def test_the_robot_speaks_the_set_in_a_whole_turn(tmp_path):
    from test_local_talk import rig_with
    from test_turn_taking import ACT, run

    async def story(rig):
        await rig.say("bắt tay với tôi")
        await rig.quiet(ACT)
        await rig.until(lambda: rig.said)
        assert rig.said[0] not in sayings.WITH_GESTURE["handshake"] and rig.said[0] in lines.current().lines(sayings.WITH_GESTURE["handshake"])
        assert rig.server.conversation[-1] == ("assistant", rig.said[0])
        lines.use(None)  # between two sentences
        await rig.robot_done()
        await rig.say("bắt tay với tôi")
        await rig.quiet(ACT)
        await rig.until(lambda: len(rig.said) == 2)
        assert rig.said[1] in sayings.WITH_GESTURE["handshake"]
    lines.use(nghe_an())
    run(rig_with(tmp_path, answers={"perform_gesture": {"ok": True, "status": "accepted"}}), story)


# ---------------------------------------------------------------- nothing near the motors
def test_the_change_restarts_nothing():
    for file in (COMMAND, ROOT / "voice/hb_voice/line_switch.py", ROOT / "voice/hb_voice/settings.py", ROOT / "voice/hb_voice/lines.py"):
        assert not re.search(r"subprocess|os\.system|systemctl|os\.kill", file.read_text(encoding="utf-8")), file


def test_a_restart_of_the_voice_cannot_stop_the_controller():
    """For the settings that need one. Requires=, BindsTo= and PartOf= act from the needed unit to the one that needs it, never back."""
    import hb_switch
    units = {new: hb_switch.render(old, (ROOT / "integration/systemd" / f"{old}.service.in").read_text(encoding="utf-8"), "eth10")
             for old, new in hb_switch.UNITS.items() if old not in hb_switch.TELEOP}
    for name in ("hbnew_high_level", "hbnew_integration"):
        tied = re.findall(r"(?m)^(?:Requires|Requisite|BindsTo|PartOf|Conflicts|PropagatesStopTo|StopPropagatedFrom)=(.*)$", units[name])
        assert not [unit for unit in tied if re.search(r"voice|agent|assistant", unit)], tied
    for name in ("hbnew_voice", "hbnew_agent", "hbnew_assistant"):
        assert not re.search(r"(?m)^(?:Conflicts|PropagatesStopTo|PropagatesReloadTo)=", units[name])


# ---------------------------------------------------------------- the settings file, see also voice/tests/test_settings.py
def test_a_wrong_value_is_reported_and_left_out(tmp_path):
    path = tmp_path / "a.conf"
    path.write_text("\ufeffam_luong = 300\nbo_cau=nghe_an # tiếng Nghệ An\nla = 1\ntro_chuyen = \"openai\"\nngat_loi = 2\nmo_hinh\n", encoding="utf-8")
    values, wrong = settings.read(path)
    assert values == {"bo_cau": "nghe_an", "tro_chuyen": "openai"} and len(wrong) == 4


def test_run_voice_takes_the_file_and_starts_in_any_case(tmp_path):
    script = (ROOT / "integration/scripts/run_voice.sh").read_text(encoding="utf-8")
    line = next(line for line in script.splitlines() if "settings.py" in line)
    good, bad = tmp_path / "good.conf", tmp_path / "bad.conf"
    good.write_text("am_luong = 70\nten_mo_hinh = gpt-6-luna\n", encoding="utf-8")
    bad.write_bytes(b"\xff\xfe\x00am_luong = 9000")
    for path, volume in ((good, "70"), (bad, "none"), (tmp_path / "missing", "none")):
        done = subprocess.run(["bash", "-euo", "pipefail", "-c", line + '\necho "${HB_VOICE_VOLUME:-none}"'], text=True, capture_output=True,
                              env={**os.environ, "PYTHON": sys.executable, "VOICE_DIR": str(ROOT / "voice"), "HB_VOICE_SETTINGS": str(path)})
        assert done.returncode == 0 and done.stdout.strip() == volume, done.stderr


def test_the_voice_config_takes_them(monkeypatch):
    from hb_voice.config import VoiceConfig
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    before = VoiceConfig.load()
    monkeypatch.setenv("HB_TTS_VOICE", "cedar")
    monkeypatch.setenv("HB_VOICE_VOLUME", "70")
    after = VoiceConfig.load()
    assert (after.reader_voice, after.response_volume_percent) == ("cedar", 70) != (before.reader_voice, before.response_volume_percent)


def command(*words, **env):
    return subprocess.run([sys.executable, str(COMMAND), *words], capture_output=True, text=True, encoding="utf-8",
                          env={**os.environ, "PYTHONIOENCODING": "utf-8", **env})


def test_the_command_shows_and_changes(tmp_path):
    path = Path(os.environ["HB_VOICE_SETTINGS"])
    assert command("dat", "am_luong", "70").returncode == 0 and settings.read(path) == ({**settings.DEFAULTS, "am_luong": "70"}, [])
    kept = path.read_text(encoding="utf-8").replace("# Mọi âm thanh", "# ghi chú của tôi")
    path.write_text(kept, encoding="utf-8")
    assert command("dat", "am_luong", "70").returncode == 0      # the note at the end of its own line stays
    assert command("dat", "bo_cau", "nghe_an").returncode == 0
    assert settings.read(path)[0] == {**settings.DEFAULTS, "am_luong": "70", "bo_cau": "nghe_an"} and "ghi chú của tôi" in path.read_text(encoding="utf-8")
    assert command("dat", "bo_cau", "hue").returncode == 2 and command("dat", "khac", "1").returncode == 2
    assert command("dat", "am_luong", "").returncode == 0 and settings.differing({}, settings.read(path)[0]) == ["bo_cau"]
    warned = command("dat", "giong_doc", "marin").stdout
    assert "hb_new.sh" in warned and "ghi đè" in warned and "Tốn tiền" in warned and "khởi động lại dịch vụ giọng nói" in warned
    shown = command("xem").stdout
    assert all(name in shown for name in settings.SETTINGS) and "nghe_an" in shown


@pytest.mark.parametrize("missing, code, words", [(0, 0, "Không có dịch vụ nào khởi động lại"), (3, 1, "KHÔNG đổi được")])
def test_the_command_tells_what_the_robot_answered(missing, code, words, tmp_path):
    robot = Robot(tmp_path)
    robot.without_sound = missing

    async def story():
        line_switch.note("active", "mac_dinh")
        done = await asyncio.to_thread(command, "dat", "bo_cau", "nghe_an")
        assert done.returncode == code and words in done.stdout, done.stdout + done.stderr
    robot.run(story)
