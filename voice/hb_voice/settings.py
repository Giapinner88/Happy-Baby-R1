"""The one file for how the robot speaks and hears: voice/config/giong_noi.conf in the project, which deploying copies to
/etc/hb_new/giong_noi.conf. The services see it as /etc/hb/giong_noi.conf.

With the file, the file alone decides, and an empty or missing line means the default below. Without it the environment (stack.env)
and then the defaults count. A wrong value is reported and counts as empty: a service never fails to start because of this file.
No keys and nothing about safety belong here.

Only the standard library: run_voice.sh, integration/scripts/giong_noi.py and hb_new.sh run this file by itself, also on Windows.

  python3 settings.py env                  NAME=value for run_voice.sh
  python3 settings.py changed OLD NEW      none | live | voice: what a new file asks for; exit 2 when NEW cannot be used
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import NamedTuple

PATH = Path("/etc/hb/giong_noi.conf")
LOCAL_VOICES = ("truc_ly", "be_trai")  # made on the robot, see nano_voice.py
VOICES = ("marin", "cedar", "alloy", "ash", "ballad", "coral", "echo", "sage", "shimmer", "verse")
LIVE = "đổi ngay khi robot rảnh, không khởi động lại gì"
VOICE = "khởi động lại dịch vụ giọng nói, khoảng 20 giây"
PAID = "Tốn tiền: câu cố định chưa có tiếng theo giá trị mới sẽ được làm lại, khoảng 300 câu, mỗi câu trả một lần."


class Setting(NamedTuple):
    env: str
    allowed: object        # the values, a range (two whole numbers or two decimals), or a pattern
    default: str
    about: str
    live: bool = False     # the running service takes it up, see line_switch.py
    paid: bool = False     # part of the name under which the sound of a sentence is kept, see own_lines.py
    tuned: bool = False    # config.py knows the default as well, so nothing has to be in the environment


GROUPS = {
    "Câu nói và giọng": {
        "giong_doc": Setting("HB_TTS_VOICE", (*LOCAL_VOICES, "happybaby", *VOICES, "realtime"), "truc_ly", "Miễn phí, đọc trên robot: truc_ly, be_trai. Của OpenAI: realtime và [$] marin, cedar, alloy, ash, ballad, coral, echo, sage, shimmer, verse. ElevenLabs: [$] happybaby", paid=True, tuned=True),
        "bo_cau": Setting("HB_LINE_SET", ("mac_dinh", "nghe_an"), "mac_dinh", "Bộ câu: mac_dinh, nghe_an (với giọng truc_ly, be_trai, marin)", live=True),
        "giong_du_phong": Setting("HB_TTS_BACKUP", (*VOICES, "khong"), "marin", "Giọng OpenAI thay khi truc_ly, be_trai hoặc happybaby hỏng, hoặc khong. Chỉ [$] khi giong_doc = happybaby", paid=True, tuned=True),
        "mo_hinh_doc": Setting("HB_TTS_MODEL", r"[\w.:-]{1,60}", "gpt-realtime-2.1-mini", "Mô hình đọc của giọng OpenAI. Không [$] khi giong_doc = truc_ly, be_trai, realtime", paid=True, tuned=True),
        "happybaby_on_dinh": Setting("HB_LABS_STABILITY", (0., 1.), "0.75", "Chỉ happybaby: độ ổn định, 0.0 đến 1.0, nên từ 0.5", paid=True, tuned=True),
        "happybaby_giong_mau": Setting("HB_LABS_SIMILARITY", (0., 1.), "0.85", "Chỉ happybaby: độ giống giọng mẫu, 0.0 đến 1.0", paid=True, tuned=True),
        "chuan_bi_cau": Setting("HB_PREPARE_LINES", ("auto", "none"), "auto", "Làm sẵn tiếng cho câu còn thiếu: auto, none. truc_ly, be_trai miễn phí, giọng khác tốn phí"),
    },
    "Loa": {
        "am_luong": Setting("HB_VOICE_VOLUME", (0, 100), "100", "Mọi âm thanh trừ cảnh báo, 0 đến 100 (to nhất)", live=True, tuned=True),
        "am_luong_canh_bao": Setting("HB_WARNING_VOLUME", (50, 100), "100", "Cảnh báo pin, dừng an toàn, nhả lực, xung đột: 50 đến 100", live=True, tuned=True),
        "toc_do": Setting("HB_VOICE_SPEED", (.8, 1.2), "1.0", "Tốc độ nói của mọi giọng, 0.8 đến 1.2, để trống là 1.0. Chỉ happybaby tốn phí khi đổi", tuned=True),
        "am_bao_che_do": Setting("HB_MODE_CUE", (0, 1), "1", "Tiếng báo khi bấm F1: 1 có, 0 không", tuned=True),
        "am_bao_micro": Setting("HB_MIC_CUE", (0, 1), "1", "Tiếng báo khi bấm F2: 1 có, 0 không", tuned=True),
    },
    "Nghe": {
        "micro": Setting("HB_MIC", ("ngoai", "robot"), "ngoai", "ngoai (F2 đổi được), robot", tuned=True),
        "micro_khuech_dai_db": Setting("HB_MIC_GAIN_DB", (-12., 12.), "0.0", "Tăng giảm micro ngoài, -12.0 đến 12.0 dB", tuned=True),
        "nguong_nghe": Setting("HB_SPEECH_PEAK", (0, 8000), "500", "0 đến 8000. Thấp hơn thì nghe được tiếng nhỏ hơn", tuned=True),
        "ngat_loi": Setting("HB_BARGE_IN", (0, 1), "1", "Nói chen thì robot ngừng nói: 1 có, 0 không"),
    },
    "Trò chuyện": {
        "tro_chuyen": Setting("HB_DIALOGUE", ("kb002", "openai"), "kb002", "Ai trả lời: kb002, openai"),
        "mo_hinh": Setting("HB_MODEL_MODE", ("openai_only", "qwen_only", "qwen_fallback", "openai_fallback"), "qwen_fallback", "Trong KB002: qwen_fallback (OpenAI chính), openai_fallback (Qwen chính), openai_only, qwen_only"),
        "ten_mo_hinh": Setting("HB_TALK_MODEL", r"[\w.:-]{1,60}", "gpt-6-luna", "Mô hình OpenAI trong KB002"),
        "suy_nghi": Setting("HB_TALK_EFFORT", ("none", "low", "medium", "high"), "none", "none, low, medium, high. Cao thì chậm hơn"),
        "nho_vat_s": Setting("HB_KEEP_THING_S", (10, 120), "60", "Nhớ vật vừa nhắc, 10 đến 120 giây", live=True),
    },
    "Câu chờ": {
        "cau_cho_bat_dau_s": Setting("HB_WAIT_FIRST_S", (1, 20), "2", "Khi đang tìm: câu đầu tiên sau 1 đến 20 giây, để trống là 2", live=True),
        "cau_cho_cach_nhau_s": Setting("HB_WAIT_EVERY_S", (3, 60), "5", "Khi đang tìm: các câu sau cách nhau 3 đến 60 giây", live=True),
        "cau_cho_nhieu_nhat": Setting("HB_WAIT_MOST", (0, 20), "5", "Khi đang tìm: tối đa 0 đến 20 câu mỗi lần", live=True),
        "cau_cho_khi_nghi": Setting("HB_THINK_LINE", (0, 1), "1", "Nói một câu ngắn khi cần nghĩ câu trả lời: 1 có, 0 không", live=True),
        "cau_cho_nghi_lau_s": Setting("HB_THINK_LONG_S", (3, 20), "5", "Nghĩ lâu hơn 3 đến 20 giây thì nói thêm một câu", live=True),
    },
    "Cử chỉ": {
        "cu_chi_khi_noi": Setting("HB_MANNERS", (0, 1), "1", "Cử chỉ nhỏ khi nghe, nghĩ và nói: 1 có, 0 không", live=True),
        "nhin_theo_nguoi": Setting("HB_LOOK", (0, 1), "1", "Đầu quay nhìn theo người đang nói chuyện: 1 có, 0 không", live=True),
    },
}
SETTINGS = {name: setting for group in GROUPS.values() for name, setting in group.items()}
DEFAULTS = {name: setting.default for name, setting in SETTINGS.items()}
TOLD: list = []  # what line_switch.py calls when the live settings may be others: whoever keeps a value reads it again


def where() -> Path:
    return Path(os.environ.get("HB_VOICE_SETTINGS") or PATH)


def fits(name: str, value: str) -> bool:
    allowed = SETTINGS[name].allowed
    if isinstance(allowed, str):
        return re.fullmatch(allowed, value) is not None
    if isinstance(allowed[0], str):
        return value in allowed
    form = r"[0-9]{1,4}" if isinstance(allowed[0], int) else r"-?[0-9]{1,2}(\.[0-9]{1,3})?"
    return re.fullmatch(form, value) is not None and allowed[0] <= float(value) <= allowed[1]


def allowed(name: str) -> str:
    values = SETTINGS[name].allowed
    if isinstance(values, str):
        return "tên mô hình"
    if isinstance(values[0], str):
        return ", ".join(values)
    return f"{values[0]} đến {values[1]}" + ("" if isinstance(values[0], int) else ", số lẻ viết bằng dấu chấm")


def takes(name: str) -> str:
    return LIVE if SETTINGS[name].live else VOICE


def read(path: Path | None = None) -> tuple:
    """({name: value} for what is set, what is wrong with the file)."""
    path, found, wrong = path or where(), {}, []
    try:
        content = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}, []
    except (OSError, UnicodeDecodeError) as error:
        return {}, [f"{path}: không đọc được ({error.__class__.__name__}), dùng giá trị mặc định"]
    for number, line in enumerate(content.splitlines(), 1):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        name, equals, value = (part.strip() for part in line.partition("="))
        value = value.strip("\"'")
        if not equals or name not in SETTINGS:
            wrong.append(f"{path} dòng {number}: không có cài đặt tên {name!r}, bỏ qua")
            continue
        found.pop(name, None)  # the last line counts
        if value and not fits(name, value):
            wrong.append(f"{path} dòng {number}: {name} = {value!r} không dùng được (được: {allowed(name)}), dùng mặc định {SETTINGS[name].default}")
        elif value:
            found[name] = value
    return found, wrong


def given() -> dict:
    """{name: value} of what was decided: every setting when the file can be read, otherwise what the environment has."""
    try:
        where().read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return {name: value for name, setting in SETTINGS.items() if (value := os.environ.get(setting.env, "").strip())}
    return {**DEFAULTS, **read()[0]}


def number(name: str) -> float:
    value = given().get(name, "")
    return float(value if fits(name, value) else DEFAULTS[name])


def text(values: dict | None = None) -> str:
    """The whole file, one short line for every setting."""
    out = ["# Giọng nói của robot. Sửa ở đây rồi chạy ./hb_new.sh. Để trống = mặc định trong mã, có thể khác số ghi ở đây.",
           "# [*] khởi động lại phần giọng nói, khoảng 20 giây. Không có dấu: đổi ngay.",
           "# [$] tốn phí: làm lại khoảng 300 câu."]
    for group, members in GROUPS.items():
        out += ["", f"# {group}"]
        for name, setting in members.items():
            marks = ("" if setting.live else " [*]") + (" [$]" if setting.paid and "[$]" not in setting.about else "")
            out += [f"{name + ' = ' + (values or {}).get(name, setting.default):<36} # {setting.about}{marks}"]
    return "\n".join(out) + "\n"


def differing(old: dict, new: dict) -> list:
    """The settings whose value in force is another one: 1 and 1.0 are the same."""
    def value(values, name):
        chosen = values.get(name, DEFAULTS[name])
        return chosen if isinstance(SETTINGS[name].allowed, str) or isinstance(SETTINGS[name].allowed[0], str) else float(chosen)
    return [name for name in SETTINGS if value(old, name) != value(new, name)]


def costs(name: str, now: dict) -> bool:
    """Whether another value of this setting has the fixed sentences made and paid for again, with the voice that is chosen now."""
    voice = now["giong_doc"]
    if voice in (*LOCAL_VOICES, "realtime"):
        return False
    return name == "toc_do" and voice == "happybaby" or SETTINGS[name].paid and (voice == "happybaby" or not name.startswith(("happybaby_", "giong_du_phong")))


def changed(old: Path, new: Path) -> int:
    """What a new file asks for, for the script that copies it to the robot."""
    if not new.is_file():
        print(f"giong_noi.conf: không có file {new}", file=sys.stderr)
        return 2
    values, wrong = read(new)
    if wrong:
        for problem in wrong:
            print("giong_noi.conf SAI: " + re.sub(r", (bỏ qua|dùng .*)$", "", problem), file=sys.stderr)
        return 2
    before = read(old)[0]  # what the robot could not use there it does not use now
    names = differing(before, values)
    now = {**DEFAULTS, **values}
    paid = [name for name in names if costs(name, now)]
    if paid:
        print(f"giong_noi.conf, {', '.join(paid)}: {PAID}", file=sys.stderr)
    if now["bo_cau"] == "nghe_an" and now["giong_doc"] not in LOCAL_VOICES and (now["giong_doc"], now["mo_hinh_doc"]) != ("marin", DEFAULTS["mo_hinh_doc"]):
        print("giong_noi.conf: bộ nghe_an dùng được với giọng truc_ly, be_trai, và marin với mô hình đọc mặc định. Với giọng này robot sẽ nói bộ mac_dinh.",
              file=sys.stderr)
    print("none" if not names else "live" if all(SETTINGS[name].live for name in names) else "voice")
    return 0


def environment() -> dict:
    """For run_voice.sh: all of the file, or without a file what the environment lacks and no other place knows."""
    chosen = given()
    return {setting.env: chosen.get(name, setting.default) for name, setting in SETTINGS.items() if name in chosen or not setting.tuned}


def main(words: list) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows writes neither Vietnamese nor a plain line end by itself
        stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")
    if words == ["env"]:
        for problem in read()[1]:
            print("giong_noi.conf: " + problem, file=sys.stderr)
        for name, value in environment().items():
            print(f"{name}={value}")
        return 0
    if len(words) == 3 and words[0] == "changed":
        return changed(Path(words[1]), Path(words[2]))
    print("Cách dùng: settings.py env | settings.py changed FILE_CU FILE_MOI", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
