#!/usr/bin/env python3
"""The machine's side of ./hb_new.sh and ./hb_new_full.sh: this folder becomes HB_new on the robot (docs/deploy.md).

One ssh connection does everything: the robot's side (hb_deploy_robot.py) is sent through it, compares, and installs after the plan is
accepted. Started by hb_deploy.sh, which finds Python and says whether a person sits at the terminal. Python 3.9+, also on Windows.
"""
import argparse
import hashlib
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
import hb_deploy_robot as R  # noqa: E402

COMMAND = {"part": "./hb_new.sh", "full": "./hb_new_full.sh"}
NAMES = {"voice": "giọng nói", "voice_presets": "giọng mẫu", "assistant": "trợ lý", "object_search": "tìm vật", "integration": "tích hợp",
         "controller": "bộ điều khiển", "teleop": "Quest"}
HELD = {"controller": "bộ điều khiển (mã, cấu hình, policy, động tác, bài nhảy)", "units": "dịch vụ hệ thống", "quest": "Quest"}
# Tests, results and what only training or a workstation needs.
NOT_SENT = re.compile(r"(^|/)(tests?|__pycache__|logs|build|build_[^/]*|\.venv|\.cache|\.pytest_cache|results|artifacts|backup)/"
                      r"|\.py[cod]$|\.pth?$|\.onnx\.|^controller/(thirdparty/onnxruntime|docs)/|^assistant/models/|^object_search/data/runs/")
SECRET_NAME = re.compile(r"^\.env|\.env$|\.(pem|key|p12|pfx|crt)$|^id_(rsa|dsa|ecdsa|ed25519)|secret|passw(or)?d|credential|api_?key", re.I)
SECRET_TEXT = re.compile(rb"\bsk-[A-Za-z0-9_-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----")
# A new file that git does not know yet is sent only when it looks like a part of the program.
SOURCE = re.compile(r"\.(py|sh|json|ya?ml|conf|txt|toml|lock|cpp|cc|c|hpp|h|cmake|in|npz|onnx|mp3|wav|pcm|csv|html|js|css|urdf|md)$")
# Too large for git: each line is the SHA-256 and the name of a file under voice/models/, which .gitignore leaves out.
MODELS, MODEL_SUMS = "voice/models/", "voice/config/models.sha256"
# Runs what follows on the connection. Only numbers inside, so that no shell on the way can change it.
BOOT = "exec(bytes(%s))" % list(b"""import os,zlib
def r(n):
 b=b''
 while len(b)<n:
  c=os.read(0,n-len(b))
  if not c: raise SystemExit(1)
  b+=c
 return b
os.write(1,b'\\nHB_DEPLOY\\n')
s=[zlib.decompress(r(int(r(9)))).decode() for _ in range(3)]
g={'__name__':'hb_deploy_robot'}
exec(compile(s[0],'hb_deploy_robot.py','exec'),g)
raise SystemExit(g['main'](s[1],s[2]))
""")


class Stop(Exception):
    pass


def say(text=""):
    print(text, flush=True)


# ------------------------------------------------------------------------------------------------ this folder

def git(*args, data=None, check=True):
    done = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=str(ROOT), input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if check and done.returncode:
        raise Stop("git %s: %s" % (args[0], done.stderr.decode("utf-8", "replace").strip()))
    return done.stdout if check else done


def names(output):
    return [name for name in output.decode("utf-8").split("\0") if name]


def with_lf(data, crlf_in_git):
    """Windows may keep a text file with CRLF. A file that git itself keeps with CRLF stays as every other machine has it."""
    return data if crlf_in_git or b"\0" in data[:8000] else data.replace(b"\r\n", b"\n")


class Folder:
    """What this folder would put on the robot. Content of an unchanged or sparse file comes from the git index: always with LF."""

    def __init__(self):
        if git("rev-parse", "--show-prefix", check=False).returncode:
            raise Stop("%s không phải thư mục git. Chạy từ thư mục dự án" % ROOT)
        roots = [*R.FOLDERS, *R.ROOT_FILES]
        self.table, self.data, self.changed, self.new, self.left = {}, {}, [], [], []
        look = set(names(git("diff-files", "--name-only", "-z", "--", *roots)))
        index = {}
        for line in names(git("ls-files", "-s", "-v", "-z", "--", *roots)):
            head, path = line.split("\t", 1)
            tag, mode, content, stage = head.split()
            if stage != "0":
                raise Stop("%s còn xung đột git chưa giải quyết" % path)
            index[path] = (tag, mode, content)
        for path, (tag, mode, content) in index.items():
            if self.skipped(path):
                continue
            on_disk = os.path.lexists(str(ROOT / path))
            if tag in "Ss" and not on_disk:             # sparse checkout: not here, but not deleted either
                look.discard(path)
            elif not on_disk:
                self.changed.append(path)               # deleted in this folder
                continue
            wanted = "link" if mode == "120000" else "755" if mode == "100755" else "644"
            if (path in look or tag.islower()) and wanted != "link":
                have = (ROOT / path).read_bytes()
                if R.blob(have) != content:
                    have = with_lf(have, b"\r\n" in git("cat-file", "blob", content))
                if R.blob(have) != content:
                    self.private(path, have)
                    self.data[path], content = have, R.blob(have)
                    self.changed.append(path)
            self.table[path] = [content, wanted]
        for path in names(git("ls-files", "-o", "--exclude-standard", "-z", "--", *roots)):
            if self.skipped(path):
                continue
            file = ROOT / path
            if not file.is_file() or file.is_symlink() or not (SOURCE.search(path) or path.endswith("CMakeLists.txt")) or file.stat().st_size > 50e6:
                self.left.append(path)
                continue
            have = with_lf(file.read_bytes(), False)
            self.private(path, have)
            self.data[path], self.table[path] = have, [R.blob(have), "755" if have.startswith(b"#!") and path.endswith(".sh") else "644"]
            self.new.append(path)
        self.models()
        # Not in this folder and not only hidden by a sparse checkout. A model stays on the robot when this machine does not have it.
        self.gone = lambda path: not os.path.lexists(str(ROOT / path)) and index.get(path, "x")[0] not in "Ss" and path not in self.no_model
        self.commit = git("rev-parse", "HEAD").decode().strip()
        self.subject = git("log", "-1", "--format=%s").decode("utf-8", "replace").strip()
        self.branch = git("rev-parse", "--abbrev-ref", "HEAD").decode().strip()
        self.modified = bool(self.changed or self.new or
                             names(git("diff-index", "--cached", "--name-only", "-z", "HEAD", "--", *roots)))

    def models(self):
        """The model files of the voice whose content is the tested one. The voice works without them, so a missing one stops nothing."""
        self.model, self.no_model = [], []
        for line in self.text(MODEL_SUMS).splitlines() if MODEL_SUMS in self.table else ():
            digest, name = line.split(maxsplit=1)
            path = MODELS + name.strip()
            if R.robot_only(path):
                raise Stop("%s có tên tệp không dùng được: %s" % (MODEL_SUMS, name))
            have = (ROOT / path).read_bytes() if (ROOT / path).is_file() else None
            if have is None or hashlib.sha256(have).hexdigest() != digest:
                self.no_model.append(path)
                self.table.pop(path, None)
                continue
            self.data[path], self.table[path] = have, [R.blob(have), "644"]
            self.model.append(path)

    @staticmethod
    def skipped(path):
        return bool(NOT_SENT.search(path) or SECRET_NAME.search(path.rsplit("/", 1)[-1]) or R.robot_only(path))

    @staticmethod
    def private(path, data):
        if SECRET_TEXT.search(data):
            raise Stop("%s có vẻ chứa khóa bí mật. Khóa để ở /etc/hb_new/stack.env trên robot, không để trong thư mục này" % path)

    def fetch(self, paths):
        """Loads the content of these paths."""
        missing = [path for path in paths if path not in self.data]
        if not missing:
            return
        out = io.BytesIO(git("cat-file", "--batch", data="".join(self.table[path][0] + "\n" for path in missing).encode()))
        for path in missing:
            head = out.readline().split()
            if len(head) != 3:
                raise Stop("git không có nội dung của %s. Chạy: git fetch" % path)
            self.data[path] = out.read(int(head[2]))
            out.read(1)

    def text(self, path):
        self.fetch([path])
        return self.data[path].decode("utf-8")

    def machine(self):
        """A random name of this folder, only inside .git: who installed last, without saying whose machine it is."""
        path = Path(git("rev-parse", "--absolute-git-dir").decode().strip()) / "hb_deploy_id"
        if not path.exists():
            path.write_text(uuid.uuid4().hex[:12])
        return path.read_text().strip()


# --------------------------------------------------------------------------------------------------- terminal

def terminal(secret=False):
    """One line from the person. Read by the shell on Windows, whose Python does not know the terminal of Git Bash."""
    if os.environ.get("HB_DEPLOY_TTY") != "1":
        return None
    if os.name == "posix":
        import getpass
        with open("/dev/tty", "r", encoding="utf-8") as tty:
            return getpass.getpass("") if secret else tty.readline().rstrip("\n")
    script = "IFS= read -r%s line && printf %%s \"$line\"" % ("s" if secret else "")
    done = subprocess.run([os.environ["HB_DEPLOY_BASH"], "-c", script], stdout=subprocess.PIPE)
    if secret:
        say()
    return done.stdout.decode("utf-8") if done.returncode == 0 else None


def agree(question, accepted, flag):
    if accepted:
        say("%s Đã đồng ý bằng %s." % (question, flag))
        return
    print(question + " Gõ co để tiếp tục: ", end="", flush=True)
    answer = terminal()
    if answer is None:
        say()
        raise Stop("không có người trả lời nên dừng. Nếu chắc chắn thì thêm %s" % flag)
    if answer.strip().lower() not in ("co", "có", "y", "yes"):
        raise Stop("đã dừng theo ý bạn")


# --------------------------------------------------------------------------------------------------- connection

class Robot:
    def __init__(self, address):
        ssh = os.environ.get("HB_DEPLOY_SSH") or "ssh"
        command = (shlex.split(ssh) if os.environ.get("HB_DEPLOY_SSH_WORDS") else [ssh]) + [
            "-T", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=6",
            *shlex.split(os.environ.get("SSH_OPTS", "")), address, "python3 -I -u -c '%s'" % BOOT]
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.sources = [(HERE / name).read_text(encoding="utf-8") for name in ("hb_deploy_robot.py", "hb_switch.py")] + [BOOT]
        self.hello()

    def hello(self):
        while True:
            line = self.process.stdout.readline()
            if not line:
                raise Stop("không kết nối được tới robot, hoặc robot không cho dùng sudo")
            if line.strip() == b"HB_DEPLOY":        # what a login script prints before is skipped
                break
        for source in self.sources:
            data = zlib.compress(source.encode("utf-8"), 9)
            self.write(b"%09d" % len(data) + data)

    def write(self, data):
        try:
            self.process.stdin.write(data)
            self.process.stdin.flush()
        except OSError:
            raise Stop("mất kết nối tới robot")

    def send(self, **message):
        data = zlib.compress(json.dumps(message).encode(), 6)
        self.write(b"%d\n" % len(data) + data)

    def read(self):
        while True:
            line = self.process.stdout.readline()
            if not line:
                return None
            if line.startswith(b'{"'):
                message = json.loads(line.decode("utf-8"))
                if message["t"] == "error":
                    raise Stop(message["text"])
                return message

    def sudo(self):
        self.send(t="sudo")
        word = b""
        while True:
            message = self.read()
            if message is None:
                raise Stop("mất kết nối tới robot")
            if message["ready"]:
                break
            print("Sai mật khẩu, nhập lại: " if message["again"] else "Mật khẩu sudo của robot: ", end="", flush=True)
            answer = terminal(secret=True)
            if answer is None:
                say()
                raise Stop("sudo trên robot cần mật khẩu, nhưng không có ai ở màn hình để nhập")
            word = answer.encode("utf-8") + b"\n"
            self.write(word)
        if message.get("send"):
            self.write(word)
        self.hello()

    def close(self):
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.terminate()


def find_robot():
    if os.environ.get("ROBOT"):
        address = os.environ["ROBOT"]
        return address if "@" in address else "unitree@" + address
    done = subprocess.run([os.environ.get("HB_DEPLOY_BASH", "bash"), str(HERE / "hb_deploy.sh").replace("\\", "/"), "find"],
                          stdout=subprocess.PIPE)
    return done.stdout.decode().strip() or "unitree@" + os.environ.get("HB_ROBOT_TAILSCALE", "100.82.165.36")


# --------------------------------------------------------------------------------------------------- plan

def settings_program(folder, *words, **files):
    """Runs voice/hb_voice/settings.py of this folder on these texts."""
    with tempfile.TemporaryDirectory() as place:
        for name, text in dict(files, program=folder.text("voice/hb_voice/settings.py")).items():
            (Path(place) / name).write_bytes(text.encode("utf-8"))
        done = subprocess.run([sys.executable, "-B", str(Path(place) / "program"), words[0], *(str(Path(place) / name) for name in words[1:])],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1", HB_VOICE_SETTINGS=str(Path(place) / "new")))
        answer, trouble = (part.decode("utf-8", "replace").strip().replace(str(Path(place) / "new"), R.CONF) for part in (done.stdout, done.stderr))
    return done.returncode, answer, trouble


def conf_change(folder, old, new):
    """(none, live or voice; warnings, for example about sound that must be paid for). settings.py decides."""
    code, answer, trouble = settings_program(folder, "changed", "old", "new", old=old or "", new=new)
    if code == 2:
        raise Stop("%s có chỗ sai:\n    %s" % (R.CONF, (trouble or answer).replace("\n", "\n    ")))
    if code or answer not in ("none", "live", "voice"):
        raise Stop("voice/hb_voice/settings.py không trả lời được cài đặt nào đã đổi: %s" % (trouble or answer or "không có gì"))
    return answer, trouble


def voice_settings(folder):
    """{HB_NAME: value} that the settings file of this folder gives to the voice. They win over stack.env on the robot."""
    if R.CONF not in folder.table:
        return {}
    code, answer, trouble = settings_program(folder, "env", new=folder.text(R.CONF))
    if code:
        raise Stop("voice/hb_voice/settings.py không đọc được %s: %s" % (R.CONF, trouble))
    return dict(line.split("=", 1) for line in answer.splitlines() if "=" in line)


def same(one, two):
    try:
        return float(one) == float(two)
    except ValueError:
        return one == two


def overridden(ours, stack, record, accepted):
    """Says which values of the robot's stack.env stop counting. Asks once for each such value. Returns what is accepted, for the record."""
    lost = {name: value for name, value in sorted(stack.items()) if name in ours and not same(ours[name], value)}
    known = set(record.get("overridden", []))
    now = ["%s=%s" % item for item in lost.items()]
    if lost:
        say("Trong /etc/hb_new/stack.env, các giá trị này không còn tác dụng vì %s được ưu tiên:" % R.CONF)
        for name, value in lost.items():
            say("  %s: %s thành %s" % (name, value, ours[name] or "(trống)"))
        if set(now) - known and accepted is not None:
            agree("Dùng các giá trị trong %s?" % R.CONF, accepted, "--settings-ok")
    return now


def settings_of(text):
    out = {}
    for line in (text or "").splitlines():
        name, equals, value = line.split("#", 1)[0].partition("=")
        if equals:
            out[name.strip()] = value.strip()
    return out


def version_question(folder, reply):
    """Why the robot may hold newer work than this folder, or an empty text."""
    record = reply["record"]
    if reply["first"]:
        return "Lần đầu dùng lệnh này: robot chưa ghi đang chạy bản nào%s." % (" (tệp COMMIT ghi: %s)" % reply["copied"] if reply["copied"] else "")
    theirs = record["commit"]
    if theirs == folder.commit:
        if record["modified"] and record["machine"] != folder.machine():
            return "Robot đang có bản sửa chưa commit của một máy khác, trên cùng commit này."
        return ""
    if git("cat-file", "-e", theirs + "^{commit}", check=False).returncode:
        return "Robot đang chạy commit %s mà máy này không có. Nên git fetch trước." % theirs[:10]
    if git("merge-base", "--is-ancestor", theirs, "HEAD", check=False).returncode == 0:
        return ""
    if git("merge-base", "--is-ancestor", "HEAD", theirs, check=False).returncode == 0:
        return "Máy này đang ở bản CŨ hơn robot (robot: %s, máy: %s)." % (theirs[:10], folder.commit[:10])
    return "Robot có commit %s không nằm trong nhánh của máy này." % theirs[:10]


def unknown_content(reply):
    """Files whose content on the robot no commit here has: probably edited on the robot itself."""
    pairs = [(path, have[0]) for path, have in reply["differ"].items() if have and have[0]]
    if not pairs:
        return []
    out = subprocess.run(["git", "cat-file", "--batch-check"], cwd=str(ROOT), input="".join(h + "\n" for _, h in pairs).encode(),
                         stdout=subprocess.PIPE, env=dict(os.environ, GIT_NO_LAZY_FETCH="1")).stdout.decode().splitlines()
    return [path for (path, _), line in zip(pairs, out) if line.endswith("missing")]


def some(paths, limit):
    paths = sorted(paths)
    return ", ".join(paths[:limit]) + (" và %d tệp nữa" % (len(paths) - limit) if len(paths) > limit else "")


def make_plan(mode, folder, reply):
    allowed = (lambda path: True) if mode == "full" else (lambda path: not R.group(path))
    gone = [path for path in reply["extra"] if folder.gone(path) and not R.robot_only(path)]
    send, delete = [path for path in reply["differ"] if allowed(path)], [path for path in gone if allowed(path)]
    held = [path for path in [*reply["differ"], *gone] if not allowed(path)]
    units, builds = set(), set()
    for path in send + delete:
        more = R.effect(path)
        units |= more[0]
        builds |= more[1]
    builds |= set(reply["stale"]) | set(reply["pending"].get("build", []))
    units |= set(reply["pending"].get("units", []))
    for part, needs in (("high", {R.HIGH}), ("voice", {R.VOICE, R.PRESETS}), ("integration", {R.INTEGRATION})):
        if part in reply["stale"]:
            units |= needs
    if mode == "part":
        builds.discard("high")
        units -= {R.HIGH, R.QUEST}
    if reply["live"]:
        units.add(R.ASSISTANT)
    conf, answer, warning = None, "none", ""
    if R.CONF in folder.table:
        text = folder.text(R.CONF)
        answer, warning = conf_change(folder, reply["conf"], text)
        if reply["conf"] is None:
            answer = "voice"        # until now stack.env counted, and settings.py does not know its values
        if text != reply["conf"] and (reply["etc"] or mode == "full"):
            conf = text
            if answer == "voice":
                units.add(R.VOICE)
    install = mode == "full" and bool(reply["missing_units"] or not reply["etc"] or
                                      any(R.group(path) == "units" or path == "controller/config/tuning.yaml" for path in send + delete))
    state, checks = reply["state"], []
    changed = send + delete
    if state["selected"]:
        if mode == "full" and (R.HIGH in units or any(path in R.CONTROLLER_START for path in changed)):
            checks.append(["preflight.sh", "all"])
        else:
            for unit, name in ((R.INTEGRATION, "integration"), (R.VOICE, "voice"), (R.PRESETS, "presets")):
                if unit in units and any(unit in R.effect(path)[0] for path in changed):
                    checks.append(["preflight.sh", name])
        if any(R.effect(path)[0] & {R.AGENT, R.ASSISTANT, R.VOICE, R.HIGH} for path in changed):
            checks.append(["install_assistant.sh", "check" if mode == "full" else "check-code"])
    return {"send": send, "delete": delete, "held": held, "restart": sorted(units), "build": sorted(builds), "conf": conf, "conf_answer": answer, "conf_warning": warning,
            "install": install, "checks": checks, "live": {name: text for name, (text, _) in reply["live"].items()}}


def explain(mode, folder, reply, plan, limit):
    by_folder = {}
    for path in plan["send"] + plan["delete"]:
        by_folder.setdefault(path.split("/")[0] if "/" in path else "", []).append(path + (" (xóa)" if path in plan["delete"] else ""))
    if by_folder:
        say("Thay đổi:")
        for name, paths in sorted(by_folder.items()):
            say("  %s: %d tệp. %s" % (NAMES.get(name, "lệnh"), len(paths), some(paths, limit)))
    if plan["conf"] is not None:
        old, new = settings_of(reply["conf"]), settings_of(plan["conf"])
        lines = ["%s: %s thành %s" % (name, old.get(name) or "(trống)", new.get(name) or "(trống)")
                 for name in sorted(set(old) | set(new)) if old.get(name, "") != new.get(name, "")]
        say("Cài đặt giọng nói: " + ("robot chưa có tệp này, chép %d mục" % len(new) if reply["conf"] is None else
                                     "; ".join(lines) if lines else "chỉ đổi lời ghi chú"))
        if plan["conf_answer"] == "live":
            say("  Robot tự đổi khi rảnh, không khởi động lại gì.")
        if plan["conf_warning"]:
            say("CHÚ Ý: " + plan["conf_warning"].replace("\n", "\n  "))
    elif R.CONF not in folder.table:
        say("Thư mục này chưa có %s, nên giữ nguyên cài đặt giọng nói trên robot." % R.CONF)
    for name, (_, keys) in sorted(reply["live"].items()):
        limits = [item for item in keys if item[0].split(".")[-1] == R.LIMIT]
        for _, old, new in limits:
            say("GIỚI HẠN ĐI: %s m thành %s m" % (old, new))
        rest = ["%s: %s thành %s" % tuple(item) for item in keys if item not in limits]
        if rest or not limits:
            say("Cấu hình đang chạy %s: %s" % (name, "; ".join(rest[:limit]) + (" và %d mục nữa" % (len(rest) - limit) if len(rest) > limit else "")
                                               if rest else "viết lại, giá trị không đổi"))
    new = [path for path in folder.new if path in plan["send"]]
    if new:
        say("Tệp mới chưa vào git, vẫn gửi: " + some(new, 10))
    models = [path for path in folder.model if path in plan["send"]]
    if models:
        say("Mô hình gửi lên: %s (%.0f MB, đúng mã SHA-256)" % (some(models, 10), sum(len(folder.data[path]) for path in models) / 1e6))
    if folder.no_model:
        say("Mô hình máy này không có hoặc sai mã SHA-256, KHÔNG gửi, trên robot giữ nguyên: " + some(folder.no_model, 10))
    if folder.left:
        say("Tệp lạ chưa vào git, KHÔNG gửi: " + some(folder.left, 10))
    edited = set(reply["edited"]) & set(plan["send"])
    if edited:
        say("Đã bị sửa ngay trên robot, sẽ ghi đè (có bản lưu): " + some(edited, 10))
    unknown = set(unknown_content(reply) if reply["first"] else []) & set(plan["send"])
    if unknown:
        say("Nội dung trên robot không có trong git của máy này, có thể đã sửa ngay trên robot, sẽ ghi đè (có bản lưu): " + some(unknown, 10))
    if plan["held"]:
        groups = {}
        for path in plan["held"]:
            groups.setdefault(R.group(path), []).append(path)
        say("KHÔNG cập nhật bằng lệnh này:")
        for name, paths in sorted(groups.items()):
            say("  %s: %d tệp. %s" % (HELD[name], len(paths), some(paths, limit)))
        if reply["record"].get("controller"):
            say("  Bộ điều khiển trên robot vẫn là bản %s." % reply["record"]["controller"]["commit"][:10])
        say("  Muốn cập nhật cả phần này thì đỡ robot, đưa về DISARMED, rồi chạy ./hb_new_full.sh")
    if mode == "part" and "high" in reply["stale"]:
        say("Chương trình điều khiển trên robot thiếu hoặc cũ hơn mã của nó. Chạy ./hb_new_full.sh khi robot được đỡ.")
    if plan["build"]:
        say("Build trên robot: " + ", ".join(plan["build"]))
    state = reply["state"]
    if not state["selected"]:
        say("Bản mới đang tắt: chỉ chép, không khởi động gì.")
    else:
        units = [unit for unit in plan["restart"] if unit in state["active"]]
        if R.HIGH in units:
            units += [unit for unit in (R.AGENT, R.ASSISTANT, R.QUEST) if unit in state["active"] and unit not in units]
        say("Sẽ khởi động lại: " + (", ".join(units) if units else "không dịch vụ nào"))
        if R.HIGH in state["active"]:
            say("Bộ điều khiển động cơ: " + ("TẮT rồi CHẠY LẠI" if R.HIGH in units else "không bị đụng tới"))


def payload(folder, plan, reply, out):
    folder.fetch(plan["send"])
    items = []
    for path in plan["send"]:
        content, mode = folder.table[path]
        items.append({"path": path, "hash": content, "mode": mode, "size": len(folder.data[path]), "seen": reply["differ"][path]})
    with tarfile.open(fileobj=out, mode="w:gz", compresslevel=1) as tar:
        for number, item in enumerate(items):
            info = tarfile.TarInfo(str(number))
            info.size = item["size"]
            tar.addfile(info, io.BytesIO(folder.data[item["path"]]))
    return items


# --------------------------------------------------------------------------------------------------- main

def deploy(mode, options):
    began = time.monotonic()
    folder = Folder()
    say("Máy này: commit %s%s, nhánh %s" % (folder.commit[:10], ", có sửa chưa commit" if folder.modified else "", folder.branch))
    if R.CONF in folder.table:
        conf_change(folder, "", folder.text(R.CONF))            # a wrong file is found before the robot is asked for
    ours = voice_settings(folder)
    prepared = time.monotonic()
    address = find_robot()
    robot = Robot(address)
    try:
        robot.send(t="compare", table=folder.table, voice_names=sorted(ours), live={name: folder.text("assistant/config/" + name) for name in R.LIVE})
        reply = robot.read()
        if reply is None:
            raise Stop("robot ngắt kết nối khi đang so sánh")
        record, state = reply["record"], reply["state"]
        say("Robot %s: %s" % (address, "commit %s%s, cài lúc %s" % (record["commit"][:10], ", có sửa chưa commit" if record["modified"] else "",
                                                                         record["time"]) if record else "chưa có bản ghi phiên bản"))
        plan = make_plan(mode, folder, reply)
        say("So sánh xong: %.1f giây (đọc thư mục %.1f, robot %.1f)" % (time.monotonic() - began, prepared - began, time.monotonic() - prepared))
        work = plan["send"] or plan["delete"] or plan["live"] or plan["conf"] is not None or plan["build"] or plan["install"] or reply["pending"]
        if work or plan["held"]:
            explain(mode, folder, reply, plan, 15 if options.dry_run else 4)
        only_new_record = reply["first"] and not work
        if not work and not only_new_record:
            say("Không có gì để cài%s." % (" bằng lệnh này" if plan["held"] else ": robot đã khớp thư mục này"))
            return 0
        reason, question = R.refusal(mode, state), version_question(folder, reply)
        if options.dry_run:
            if reason:
                say("Lúc này sẽ từ chối vì " + reason + ".")
            if question:
                say("Sẽ hỏi lại: " + question)
            if reply["stack"] is None and ours:
                say("Chưa so được với /etc/hb_new/stack.env vì tệp đó cần quyền root. Khi cài, lệnh sẽ so và hỏi trước khi đổi gì.")
            overridden(ours, reply["stack"] or {}, record, None)
            say("Chỉ xem trước. Chưa đổi gì trên robot.")
            return 0
        if reason:
            raise Stop(reason)
        if question:
            agree(question + " Vẫn ghi thư mục này lên robot?", options.old_ok, "--old-ok")
        if mode == "full":
            agree("Robot phải DISARMED và đang được treo hoặc có người đỡ, có người giữ E-stop. Bộ điều khiển có thể tắt rồi chạy lại. Đúng vậy không?",
                  options.operator_ready, "--operator-ready")
        with tempfile.TemporaryFile() as out:
            items = payload(folder, plan, reply, out)
            robot.sudo()
            settled = []
            if ours:                                    # stack.env is for root only, so this question comes after the password
                robot.send(t="stack", names=sorted(ours))
                answer = robot.read()
                if answer is None:
                    raise Stop("mất kết nối tới robot")
                settled = overridden(ours, answer["values"], record, options.settings_ok)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            version = {"commit": folder.commit, "modified": folder.modified, "subject": folder.subject[:120], "branch": folder.branch,
                       "time": time.strftime("%Y-%m-%d %H:%M:%S"), "machine": folder.machine(), "command": COMMAND[mode],
                       "overridden": settled}
            version["controller"] = {key: version[key] for key in ("commit", "modified", "time")}
            robot.send(t="install", id=stamp, mode=mode, selected=state["selected"], send=items, table=folder.table, record=version,
                       delete=[{"path": path, "seen": reply["extra"][path]} for path in plan["delete"]],
                       **{key: plan[key] for key in ("held", "restart", "build", "conf", "install", "checks", "live")})
            out.seek(0)
            try:
                while items:
                    part = out.read(1 << 16)
                    if not part:
                        break
                    robot.write(part)
                robot.process.stdin.close()
            except (Stop, OSError):
                pass                                    # the robot says why it stopped listening
        code = follow(robot)
    except KeyboardInterrupt:
        say("\nĐã ngừng xem. Nếu robot đã nhận đủ tệp thì nó vẫn làm xong hoặc tự trả lại. Chạy lại lệnh để xem kết quả.")
        return 130
    finally:
        robot.close()
    if code == 0:
        say("XONG sau %.1f giây. Robot có bản %s%s%s." % (time.monotonic() - began, folder.commit[:10], " có sửa chưa commit" if folder.modified else "",
                                                                 ", trừ phần để lại ở trên" if plan["held"] else ""))
        if plan["held"] and plan["checks"]:
            say("Phần mới đã qua kiểm tra với bộ điều khiển cũ, nhưng kiểm tra đó không thấy hết mọi phụ thuộc.")
        if not state["selected"]:
            say("Bản mới đang tắt. Khi muốn chạy: đỡ robot, vào robot rồi gõ ~/HB_new/hb_new_start")
    else:
        say("CHƯA CÀI ĐƯỢC sau %.1f giây." % (time.monotonic() - began))
    return code


def follow(robot):
    while True:
        message = robot.read()
        if message is None:
            raise Stop("mất kết nối khi đang cài. Robot tự làm xong hoặc tự trả lại bản cũ. Chạy lại lệnh để xem kết quả")
        if message["t"] == "say":
            say(message["text"])
        elif message["t"] == "step":
            say("  %s: %.1f giây" % (message["name"], message["seconds"]))
        elif message["t"] == "end":
            return message["code"]


def main():
    parser = argparse.ArgumentParser(prog=os.environ.get("HB_DEPLOY_NAME"), description="Chép thư mục này lên bản mới của robot (HB_new). "
                                     "Bản gốc ~/HB không bao giờ bị đụng tới. Xem docs/deploy.md.")
    parser.add_argument("mode", choices=("part", "full"), help=argparse.SUPPRESS)
    parser.add_argument("--dry-run", action="store_true", help="chỉ xem sẽ đổi gì")
    parser.add_argument("--old-ok", action="store_true", help="đồng ý ghi đè dù robot có thể đang có bản mới hơn, hoặc chưa có bản ghi")
    parser.add_argument("--settings-ok", action="store_true", help="đồng ý để giong_noi.conf thay các giá trị khác nó trong stack.env trên robot")
    parser.add_argument("--operator-ready", action="store_true", help="chỉ cho hb_new_full.sh: robot đang được đỡ và có người giữ E-stop")
    options = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        return deploy(options.mode, options)
    except Stop as error:
        say("DỪNG: %s." % str(error).rstrip("."))
        return 1


if __name__ == "__main__":
    sys.exit(main())
