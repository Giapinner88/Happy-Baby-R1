#!/usr/bin/env python3
"""Xem và đổi thử cài đặt giọng nói, trò chuyện của robot, tất cả trong một file.

Muốn đổi hẳn thì sửa voice/config/giong_noi.conf trong thư mục dự án rồi chạy ./hb_new.sh: lần chạy đó ghi đè những gì lệnh này đổi.

  python3 ~/HB_new/integration/scripts/giong_noi.py xem
  sudo python3 ~/HB_new/integration/scripts/giong_noi.py dat bo_cau nghe_an      tiếng Nghệ An
  sudo python3 ~/HB_new/integration/scripts/giong_noi.py dat bo_cau mac_dinh     tiếng như hiện nay
  sudo python3 ~/HB_new/integration/scripts/giong_noi.py dat am_luong 80
  sudo python3 ~/HB_new/integration/scripts/giong_noi.py dat am_luong ""         về mặc định

File: /etc/hb_new/giong_noi.conf trên robot, voice/config/giong_noi.conf trên máy khác, hoặc HB_VOICE_SETTINGS, hoặc --file. Lệnh này chỉ
ghi file đó: không khởi động lại dịch vụ nào và không chạm tới bộ điều khiển động cơ. Bộ câu, âm lượng và câu chờ thì robot tự đổi khi
đang rảnh, đang đứng cũng được. Lệnh xem ghi rõ cài đặt nào cần khởi động lại dịch vụ giọng nói.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import time

spec = importlib.util.spec_from_file_location("hb_settings", str(Path(__file__).resolve().parents[2] / "voice/hb_voice/settings.py"))
settings = importlib.util.module_from_spec(spec)
sys.modules["hb_settings"] = settings
spec.loader.exec_module(settings)

ANSWER_S = 6.0
PROJECT = Path(__file__).resolve().parents[2] / "voice/config/giong_noi.conf"


def path_of(given):
    if given or os.environ.get("HB_VOICE_SETTINGS"):
        return Path(given or os.environ["HB_VOICE_SETTINGS"])
    for path in (Path("/etc/hb_new/giong_noi.conf"), settings.PATH):
        if path.parent.is_dir():
            return path
    return PROJECT


def write(path, content):
    new = path.with_name(path.name + ".tmp")
    with open(str(new), "w", encoding="utf-8") as file:
        file.write(content)
        file.flush()
        os.fsync(file.fileno())
    os.chmod(str(new), 0o644)
    os.replace(str(new), str(path))


def status():
    try:
        return json.loads(Path(os.environ.get("HB_LINES_STATUS") or "/run/hb/giong_noi.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def alive(state):
    return bool(state.get("pid")) and Path("/proc/%d" % state["pid"]).exists()


def show(path):
    values, wrong = settings.read(path)
    print("File: %s%s" % (path, "" if path.exists() else " (chưa có, mọi thứ là mặc định)"))
    for name, setting in settings.SETTINGS.items():
        print("  %-20s %-22s %s%s" % (name, values.get(name, setting.default), setting.about.replace("\n", " "),
                                      "" if setting.live else " [cần khởi động lại dịch vụ giọng nói]"))
    for problem in wrong:
        print("SAI: " + problem)
    state = status()
    if alive(state):
        print("Robot đang nói bộ câu: %s" % state.get("active"))
    return 1 if wrong else 0


def put(path, name, value):
    if name not in settings.SETTINGS:
        print("Không có cài đặt tên %s. Có: %s" % (name, ", ".join(settings.SETTINGS)))
        return 2
    if value and not settings.fits(name, value):
        print("%s = %s không dùng được. Được: %s" % (name, value, settings.allowed(name)))
        return 2
    content = path.read_text(encoding="utf-8-sig") if path.exists() else settings.text()
    line = ("%s = %s" % (name, value)).rstrip()
    content, count = re.subn(r"(?m)^[ \t]*%s[ \t]*=[^#\n]*(#.*)?$" % name,
                              lambda found: "%-36s %s" % (line, found.group(1)) if found.group(1) else line, content)
    if not count:
        content = content.rstrip("\n") + "\n" + line + "\n"
    began = time.time()
    try:
        write(path, content)
    except OSError as error:
        print("Không ghi được %s: %s. Chạy lại với sudo." % (path, error.strerror))
        return 1
    print("Đã ghi %s vào %s" % (line, path))
    if path.resolve() == PROJECT:
        print("Chạy ./hb_new.sh để đưa lên robot.")
        return 0
    print("CHÚ Ý: đây chỉ là bản trên máy này. Lần chạy ./hb_new.sh sau sẽ ghi đè bằng voice/config/giong_noi.conf trong thư mục dự án. "
          "Muốn giữ thì sửa ở đó.")
    if settings.costs(name, {**settings.DEFAULTS, **settings.read(path)[0]}):
        print(settings.PAID)
    if name != "bo_cau":
        print("Khi đổi: %s." % settings.takes(name))
        return 0
    if not alive(status()):
        print("Dịch vụ giọng nói chưa chạy. Bộ câu này có tác dụng từ lần chạy tới.")
        return 0
    state = {}
    while time.time() - began < ANSWER_S:
        state = status()
        if state.get("at", 0) >= began and state.get("state") != "waiting":
            break
        time.sleep(0.2)
    if state.get("at", 0) < began:
        print("Robot chưa trả lời, xem lại bằng lệnh: xem")
        return 1
    if state["state"] == "active":
        print("Robot đang nói bộ câu %s. Không có dịch vụ nào khởi động lại." % state["active"])
        return 0
    if state["state"] == "waiting":
        print("Robot đang bận hoặc đang nói. Nó tự đổi sang %s ngay khi rảnh." % state["wanted"])
        return 0
    print("KHÔNG đổi được sang %s: %s. Robot vẫn nói bộ %s." % (state["wanted"], state["reason"], state["active"]))
    return 1


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows does not write Vietnamese by itself
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--file")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("xem")
    change = commands.add_parser("dat")
    change.add_argument("name")
    change.add_argument("value")
    given = parser.parse_args()
    path = path_of(given.file)
    return put(path, given.name, given.value.strip()) if given.command == "dat" else show(path)


if __name__ == "__main__":
    sys.exit(main())
