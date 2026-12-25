"""voice/config/giong_noi.conf: the one file for how the robot speaks and hears. Its defaults are what ran before the file existed."""
import asyncio
import dataclasses
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "voice"), str(ROOT / "assistant/runtime")]
from hb_voice import camera_consent, line_switch, lines, settings, waiting  # noqa: E402
from hb_voice.config import VoiceConfig  # noqa: E402
from hb_voice.openai_reader import OpenAIReader  # noqa: E402

FILE, CODE = ROOT / "voice/config/giong_noi.conf", ROOT / "voice/hb_voice/settings.py"
# What the code of 2026-12-24 did before these settings moved into the file; since the evening of 2026-12-25 truc_ly speaks and marin stands behind it.
CONFIG = {
    "tts_provider": "openai_reader", "reader_voice": "marin", "reader_model": "gpt-realtime-2.1-mini", "reader_fallback": True, "reader_local": "truc_ly",
    "elevenlabs_speed": 1.05, "elevenlabs_stability": .75, "elevenlabs_similarity_boost": .85, "response_volume_percent": 100, "response_gain": 2.5, "speaking_speed": 1.,      # 2.5 since the evening of that day: 100 was not the loudest
    "conversation_mode_cue": True, "mic_source_cue": True, "mic_source": "alsa_usb", "mic_fallback_enabled": True, "mic_fallback_gain_db": 6.,
    "conversation_require_external_mic": False, "mic_switch_mode": "manual", "input_gain_db": 0., "min_speech_peak": 500}
SERVICE = {
    "HB_LINE_SET": "mac_dinh", "HB_PREPARE_LINES": "auto", "HB_BARGE_IN": "1", "HB_DIALOGUE": "kb002", "HB_MODEL_MODE": "qwen_fallback",
    "HB_TALK_MODEL": "gpt-6-luna", "HB_TALK_EFFORT": "none", "HB_KEEP_THING_S": "60", "HB_WAIT_FIRST_S": "2", "HB_WAIT_EVERY_S": "5",
    "HB_WAIT_MOST": "5", "HB_THINK_LINE": "1", "HB_THINK_LONG_S": "5"}
OWN = {setting.env for setting in settings.SETTINGS.values()}


@pytest.fixture(autouse=True)
def alone(monkeypatch, tmp_path):
    for name in OWN | {"HB_TTS_CONFIG", "HB_TTS_STRICT", "VOICE_TUNING_PATH", "STATE_DIRECTORY"}:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setenv("HB_VOICE_SETTINGS", str(tmp_path / "giong_noi.conf"))
    monkeypatch.setenv("HB_LINES_STATUS", str(tmp_path / "status.json"))
    yield
    monkeypatch.undo()
    camera_consent._keep_as_set()


def put(tmp_path, **values):
    path = tmp_path / "giong_noi.conf"
    path.write_text(settings.text(values), encoding="utf-8")
    return path


def in_force():
    config = dataclasses.asdict(VoiceConfig.load())
    return {name: config[name] for name in CONFIG}, {name: value for name, value in settings.environment().items() if name in SERVICE}


# ---------------------------------------------------------------- nothing changed
def test_without_a_file_and_with_the_defaults_all_is_as_before(tmp_path):
    whole = VoiceConfig.load()
    assert in_force() == (CONFIG, SERVICE)
    put(tmp_path)
    assert in_force() == (CONFIG, SERVICE) and VoiceConfig.load() == whole


def test_the_paid_sound_keeps_its_name(monkeypatch, tmp_path):
    """Another name would have some 260 sentences made and paid for again."""
    from hb_voice.app import _create_external_tts
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    monkeypatch.setenv("ALSA_DEVICE", "plughw:CARD=Audio,DEV=0")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "k" * 32)
    monkeypatch.setenv("ELEVENLABS_VOICE_ID", "v" * 20)
    for _ in range(2):  # without the file, then with it
        config = VoiceConfig.load()
        reader = OpenAIReader(api_key="x", model=config.reader_model, voice=config.reader_voice)
        assert reader.store_of(None)[1]._path("Tuân lệnh!") == tmp_path / "own_lines/519f7e4429f82db5d9c2d52b687d9f19.pcm"
        put(tmp_path)
    put(tmp_path, giong_doc="happybaby")
    assert _create_external_tts(VoiceConfig.load())._hb_sound == "elevenlabs/844461980c3db9433e6a9ca4a29fdb1b617030ea1d932ad88f8ab0ba49908d18"


# ---------------------------------------------------------------- one place for every setting
def test_what_costs_money_depends_on_the_voice():
    for voice, paid in (("truc_ly", set()), ("be_trai", set()), ("realtime", set()), ("marin", {"giong_doc", "mo_hinh_doc"}),
                        ("happybaby", {"giong_doc", "giong_du_phong", "mo_hinh_doc", "happybaby_on_dinh", "happybaby_giong_mau", "toc_do"})):
        assert {name for name in settings.SETTINGS if settings.costs(name, {**settings.DEFAULTS, "giong_doc": voice})} == paid
    assert list(settings.SETTINGS)[0] == "giong_doc" and all(voice in settings.SETTINGS["giong_doc"].about for voice in settings.SETTINGS["giong_doc"].allowed)


def test_the_file_of_the_project_is_whole_and_right():
    """Its values are the user's to change, so none of them is looked at here."""
    content = FILE.read_text(encoding="utf-8")
    named = re.findall(r"(?m)^(\w+) *=", content)
    assert named == list(settings.SETTINGS) and settings.read(FILE)[1] == []
    for name, setting in settings.SETTINGS.items():
        note = re.search(rf"(?m)^{name} *=[^#\n]*# (.+)$", content).group(1)
        assert ("[*]" in note) != setting.live and ("[$]" in note) == setting.paid
        if not isinstance(setting.allowed, str) and name != "giong_du_phong":     # its voices stand in the line of giong_doc
            assert all(re.search(rf"(?<![\w.]){re.escape(str(value))}(?![\w.]*\w)", note) for value in setting.allowed), name
    assert not re.search(r"(?i)api.?key *=|token *=|sk-|distance|vận tốc", content)


def test_the_file_says_what_an_empty_line_means():
    """toc_do and cau_cho_bat_dau_s have another value in the file than in the code: 1.0 keeps the name of the paid ElevenLabs sound."""
    content = FILE.read_text(encoding="utf-8")
    assert content == settings.text(settings.read(FILE)[0])
    for name in ("toc_do", "cau_cho_bat_dau_s"):
        assert f"để trống là {settings.DEFAULTS[name]}" in settings.SETTINGS[name].about


def test_no_setting_has_a_second_place():
    tuning = yaml.safe_load((ROOT / "voice/config/tuning.yaml").read_text(encoding="utf-8"))
    gone = {"tts": ("provider", "voice", "stability", "similarity_boost", "reader"), "input": ("source", "gain_db", "min_speech_peak", "mic_source_cue"),
            "audio": ("response_volume_percent", "speaking_speed"), "conversation": ("mode_cue",)}
    assert not [(part, key) for part, keys in gone.items() for key in keys if key in tuning.get(part, {})]
    routing = json.loads((ROOT / "assistant/config/model_routing.json").read_text(encoding="utf-8"))
    assert not {"mode", "dialogue"} & set(routing) and not {"dialogue_model", "dialogue_effort"} & set(routing["openai"])
    assert "barge_in" not in routing.get("turn_taking", {})


def test_the_file_wins_over_the_environment_and_an_empty_line_is_the_default(monkeypatch, tmp_path):
    monkeypatch.setenv("HB_VOICE_VOLUME", "40")
    assert VoiceConfig.load().response_volume_percent == 40
    put(tmp_path, am_luong="70")
    assert VoiceConfig.load().response_volume_percent == 70
    put(tmp_path, am_luong="")
    assert VoiceConfig.load().response_volume_percent == 100


@pytest.mark.parametrize("name, value, field, there", [
    ("giong_doc", "cedar", "reader_voice", "cedar"), ("giong_doc", "cedar", "reader_local", ""), ("giong_doc", "be_trai", "reader_local", "be_trai"), ("giong_doc", "realtime", "tts_provider", "openai"), ("mo_hinh_doc", "gpt-x", "reader_model", "gpt-x"),
    ("am_bao_che_do", "0", "conversation_mode_cue", False), ("am_bao_micro", "0", "mic_source_cue", False),
    ("micro", "robot", "mic_source", "r1_multicast"), ("micro", "robot", "mic_fallback_enabled", False), ("micro_khuech_dai_db", "-3", "input_gain_db", -3.),
    ("nguong_nghe", "300", "min_speech_peak", 300), ("toc_do", "0.9", "speaking_speed", .9), ("toc_do", "1.0", "elevenlabs_speed", 1.05), ("toc_do", "0.8", "elevenlabs_speed", .84), ("toc_do", "1.2", "elevenlabs_speed", 1.2),
    ("happybaby_on_dinh", "0.6", "elevenlabs_stability", .6), ("happybaby_giong_mau", "0.7", "elevenlabs_similarity_boost", .7),
    ("giong_du_phong", "khong", "reader_fallback", False)])
def test_a_value_reaches_the_voice(name, value, field, there, tmp_path):
    put(tmp_path, **{name: value})
    assert getattr(VoiceConfig.load(), field) == there


def test_every_allowed_value_starts(monkeypatch, tmp_path):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "k" * 32)
    monkeypatch.setenv("ELEVENLABS_VOICE_ID", "v" * 20)
    for name, setting in settings.SETTINGS.items():
        for value in () if isinstance(setting.allowed, str) else setting.allowed:
            put(tmp_path, **{name: str(value)})
            assert settings.read()[1] == []
            VoiceConfig.load()


# ---------------------------------------------------------------- what hb_new.sh asks
def ask(old, new):
    done = subprocess.run([sys.executable, str(CODE), "changed", str(old), str(new)], capture_output=True, cwd=str(old.parent))
    return done.returncode, done.stdout.decode(), done.stderr.decode("utf-8")


@pytest.mark.parametrize("change, answer", [
    ({}, "none"), ({"toc_do": "1.00"}, "none"), ({"toc_do": "1.1"}, "voice"), ({"bo_cau": "nghe_an"}, "live"), ({"am_luong": "80", "cau_cho_nhieu_nhat": "3"}, "live"),
    ({"nho_vat_s": "30"}, "live"), ({"am_luong_canh_bao": "80"}, "live"), ({"ngat_loi": "0"}, "voice"), ({"am_luong": "80", "giong_doc": "cedar"}, "voice"),
    ({"giong_doc": "be_trai"}, "voice"), ({"giong_du_phong": "cedar"}, "voice"), ({"mo_hinh_doc": "gpt-x"}, "voice")])
def test_what_a_changed_file_asks_for(change, answer, tmp_path):
    new, old = tmp_path / "new.conf", tmp_path / "old.conf"
    new.write_text("# ghi chú khác\n" + settings.text(change), encoding="utf-8")
    assert ask(old, new)[:2] == (0, answer + "\n")  # no old file: the defaults
    old.write_text(settings.text(), encoding="utf-8")
    code, out, said = ask(old, new)
    assert (code, out) == (0, answer + "\n") and ("Tốn tiền" in said) == (change.get("giong_doc") == "cedar")
    assert ask(new, old)[1] == answer + "\n" and ask(new, new)[1] == "none\n"


@pytest.mark.parametrize("line, named", [("am_luong = 300", "am_luong"), ("am_luong_canh_bao = 30", "am_luong_canh_bao"), ("am_luon = 30", "am_luon"), ("bo_cau = hue", "bo_cau"), ("toc_do = 1,1", "toc_do")])
def test_a_wrong_file_is_refused_by_name(line, named, tmp_path):
    new = tmp_path / "new.conf"
    new.write_text(settings.text() + line + "\n", encoding="utf-8")
    code, out, said = ask(tmp_path / "none.conf", new)
    assert code == 2 and out == "" and named in said and "SAI" in said and "Traceback" not in said
    assert ask(new, tmp_path / "missing.conf")[0] == 2


def test_the_standard_library_is_enough():
    done = subprocess.run([sys.executable, "-I", "-S", str(CODE), "env"], capture_output=True, env={**os.environ})
    assert done.returncode == 0 and b"HB_LINE_SET=" in done.stdout, done.stderr


# ---------------------------------------------------------------- without a restart
def follow(story, **how):
    async def go():
        task = asyncio.create_task(line_switch.follow(look_s=.005, **how))
        try:
            await story()
        finally:
            task.cancel()
    asyncio.run(asyncio.wait_for(go(), 10))


def test_live_settings_are_taken_up_only_while_the_robot_is_free(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "TOLD", [camera_consent._keep_as_set, waiting._as_set])
    put(tmp_path)
    robot, taken = {"quiet": True, "task": False}, []

    async def busy():
        return robot["task"]

    async def take():
        taken.append(settings.given()["am_luong"])

    async def story():
        await asyncio.sleep(.1)
        assert taken == ["100"]  # once at the beginning, then only when the file is another one
        for hindrance, value in (("quiet", False), ("task", True)):
            was, robot[hindrance] = robot[hindrance], value
            count = len(taken)
            put(tmp_path, am_luong=str(60 + count), nho_vat_s="30", cau_cho_bat_dau_s="4", cau_cho_cach_nhau_s="9", cau_cho_nhieu_nhat="2")
            await asyncio.sleep(.1)
            assert len(taken) == count
            robot[hindrance] = was
            await asyncio.sleep(.1)
            assert taken[count:] == [str(60 + count)]
        assert camera_consent.FOUND_S == 30 and (waiting.LOOK_S, waiting.AGAIN_S, waiting.MOST) == (4, 9, 2)
    try:
        follow(story, idle=lambda: robot["quiet"], busy=busy, take=take)
    finally:
        (tmp_path / "giong_noi.conf").unlink()
        waiting._as_set()
    assert (waiting.LOOK_S, waiting.AGAIN_S, waiting.MOST) == (2, 5, 5)


def test_the_realtime_voice_takes_the_loudness_but_no_set(tmp_path):
    put(tmp_path, bo_cau="nghe_an")
    taken = []

    async def take():
        taken.append(1)

    async def story():
        await asyncio.sleep(.1)
        assert taken == [1] and lines.active() == "mac_dinh"
    follow(story, idle=lambda: True, sound_missing=None, take=take)


BRIDGE = """#!{python}
import os, sys
print("r1_bridge speaker ready:", file=sys.stderr, flush=True)
open({log!r}, "a").write(" ".join(sys.argv[1:]) + "\\n")
while os.read(0, 65536):
    pass
"""


def test_another_volume_starts_only_the_bridge_of_the_loudspeaker_again(tmp_path):
    from unittest.mock import AsyncMock
    from hb_voice.output import UnitreeSpeakerBridge
    bridge, log = tmp_path / "bridge.py", tmp_path / "log"
    bridge.write_text(BRIDGE.format(python=sys.executable, log=str(log)))
    bridge.chmod(bridge.stat().st_mode | stat.S_IXUSR)

    async def started(count):
        while not log.exists() or len(log.read_text().splitlines()) < count:
            await asyncio.sleep(.02)

    async def story():
        speaker = UnitreeSpeakerBridge(bridge_path=bridge, network_interface="none", response_volume_percent=100, response_gain=1.,
                                       speaking_marker_path=tmp_path / "speaking", playback_tail_s=.05)
        speaker.push_frame = speaker.broadcast_frame = AsyncMock()
        speaker.create_task = lambda work, name=None: asyncio.create_task(work)

        async def cancel(task, timeout=None):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        speaker.cancel_task = cancel
        await speaker.set_loudness(90, 1.)  # nothing runs yet: the first start takes it
        assert speaker._process is None
        await speaker._ensure_process()
        await started(1)
        first = speaker._process
        await speaker.set_loudness(90, 1.4)
        assert speaker._process is first and speaker._response_gain == 1.4
        await speaker.set_loudness(55, 1.4)
        assert speaker._process is not first and speaker._process.returncode is None and first.returncode is not None
        assert not speaker._was_held
        await started(2)
        await speaker._preempt_process()
    asyncio.run(asyncio.wait_for(story(), 20))
    starts = log.read_text().splitlines()
    assert len(starts) == 2 and "90" in starts[0].split() and "55" in starts[1].split()


def test_the_start_takes_them_before_anything_is_said(tmp_path):
    put(tmp_path, nho_vat_s="25")
    line_switch.begin()
    assert camera_consent.FOUND_S == 25


# ---------------------------------------------------------------- one volume for everything
def test_the_button_clips_have_the_same_volume(tmp_path):
    sys.path.insert(0, str(ROOT))
    from voice_presets.app import common_volume
    assert common_volume(90) == 90          # no file: their own
    put(tmp_path, am_luong="65")
    assert common_volume(90) == 65
    put(tmp_path, am_luong="")
    assert common_volume(90) == 100
