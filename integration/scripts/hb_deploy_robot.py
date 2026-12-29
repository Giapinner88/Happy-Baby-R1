"""The robot's side of hb_new.sh and hb_new_full.sh, and the rules that both sides share (Python 3.8, standard library).

hb_deploy.py sends this file over ssh; it is not started from the robot's own copy. First it runs as the robot user and only compares.
After the plan is accepted it runs a second time with sudo and installs. Only HB_new, /etc/hb_new and hbnew_* units may be written here:
allowed() and service() refuse everything else, and in the mode "part" also everything of the motor controller.
"""
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import time
import urllib.request
import zlib
from pathlib import Path

# ---------------------------------------------------------------- shared rules (hb_deploy.py imports them, also on Windows)

FOLDERS = ("assistant", "controller", "integration", "object_search", "teleop", "voice", "voice_presets")
ROOT_FILES = ("Makefile", "hb", "hb_new_start", "hb_new_stop")
CONF = "voice/config/giong_noi.conf"            # also copied to /etc/hb_new, where the services read it
LIVE = ("robot.json", "approach.json", "adapter_argv.json")     # assistant/config -> /etc/hb_new/assistant, see hb_switch.py
LIMIT = "max_total_commanded_m"
HIGH, AGENT, ASSISTANT, VOICE = "hbnew_high_level", "hbnew_agent", "hbnew_assistant", "hbnew_voice"
PRESETS, INTEGRATION, QUEST = "hbnew_voice_presets", "hbnew_integration", "hbnew_teleop_runtime"
SCRIPTS = "integration/scripts/"
# The controller runs these at its next start, also when it restarts by itself. A new copy beside an old controller could keep it down.
CONTROLLER_START = {SCRIPTS + name for name in ("preflight.sh", "config_reader.sh", "dance_preflight_summary.sh", "status_log.sh",
                                                "high_unit_owner.sh")} | {"integration/config/model_manifest.conf"}
UNIT_WRITER = SCRIPTS + "hb_switch.py"
KEEP = 5                                        # backups


def group(path):
    """What only hb_new_full.sh may change: controller, units or quest. Empty for the rest."""
    if path.startswith("controller/") or path in CONTROLLER_START:
        return "controller"
    if path.startswith("integration/systemd/") or path == UNIT_WRITER:
        return "units"
    return "quest" if path.startswith("teleop/") else ""


def effect(path):
    """(units that must restart, parts that must be built) when this file changes."""
    if path == CONF or path.endswith(".md"):
        return set(), set()
    if path.startswith("controller/"):
        if path.startswith(("controller/scripts/", "controller/tools/")):
            return set(), set()
        source = path.startswith("controller/thirdparty/") or re.search(r"\.(cpp|cc|c|hpp|h|cmake)$|CMakeLists\.txt$", path)
        return {HIGH}, {"high"} if source else set()
    if path.startswith("voice/unitree_bridge/") or path in ("voice/pyproject.toml", "voice/uv.lock"):
        return {VOICE, PRESETS}, {"voice"}
    if path in ("voice/hb_voice/sayings.py", "voice/hb_voice/__init__.py"):  # the assistant service says these sentences, too
        return {ASSISTANT, VOICE}, set()
    if path.startswith("voice/"):
        return {VOICE}, set()
    if path.startswith("voice_presets/"):
        return {PRESETS}, set()
    if path.startswith(("integration/src/", "integration/CMakeLists.txt")):
        return {INTEGRATION}, {"integration"}
    if path.startswith("assistant/app/"):       # the agent takes modules from the whole folder
        return {AGENT, ASSISTANT}, set()
    if path.startswith("assistant/overlay/"):
        return {VOICE}, set()
    if path.startswith(("assistant/runtime/", "assistant/config/")):
        return {ASSISTANT, VOICE}, set()
    if path.startswith("assistant/bin/"):
        return {ASSISTANT}, set()
    if path.startswith("teleop/"):
        return {QUEST}, set()
    return {SCRIPTS + "run_voice.sh": {VOICE}, SCRIPTS + "run_voice_presets.sh": {PRESETS},
            SCRIPTS + "power_log.py": {"hbnew_power_log"}}.get(path, set()), set()


def robot_only(path):
    """Made on the robot or private: never sent, never deleted."""
    parts = path.split("/")
    return (any(part in ("build", ".venv", "logs", "__pycache__", ".git") for part in parts[:-1]) or parts[-1].endswith((".pyc", ".env"))
            or parts[-1] == "r1_a5_model_cache.pkl"     # the Quest runtime writes it anew at every start
            or path.startswith(("assistant/models/", "tools/", "object_search/data/runs/")) or ".." in parts or path.startswith("/"))


def blob(data):
    """Git's own name for this content, so that both sides can compare without reading the repository."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def refusal(mode, state):
    """Why this command must not work now, or an empty text."""
    if state["controllers"] > 1:
        return "có hơn một bộ điều khiển đang chạy. Nhấn E-stop trước, rồi xem: hb-switch status"
    if state["selected"] and state["busy"]:
        return "robot đang làm một việc (tìm, đi, chỉ hoặc quay). Đợi xong rồi chạy lại"
    if mode == "part":
        if state["selected"] and state["busy"] is None and ASSISTANT in state["active"]:
            return "trợ lý không trả lời nên không biết robot có đang làm việc hay không. Thử lại, hoặc dùng ./hb_new_full.sh"
    elif state["controllers"] and not state["disarmed"]:
        return "robot chưa báo DISARMED. Đỡ hoặc treo robot, giữ R1+R2 khi đứng yên, rồi chạy lại"
    return ""


# --------------------------------------------------------------------------------------------------- connection

H = None        # hb_switch.py of the machine: folders, units, state of the controller


def read_exact(size):
    out = b""
    while len(out) < size:
        part = os.read(0, min(size - len(out), 1 << 20))
        if not part:
            raise EOFError
        out += part
    return out


def read_line():
    out = b""
    while not out.endswith(b"\n"):
        out += read_exact(1)
    return out


def read_message():
    return json.loads(zlib.decompress(read_exact(int(read_line()))).decode())


def tell(kind, **more):
    data = (json.dumps(dict(more, t=kind)) + "\n").encode()
    try:
        while data:
            data = data[os.write(1, data):]
    except OSError:
        pass            # the connection is gone, the work goes on


class Stop(Exception):
    pass


# --------------------------------------------------------------------------------------------------- state

def show(unit, key):
    return H.show(unit + ".service", key)


def active(unit):
    return show(unit, "ActiveState") in ("active", "activating", "reloading")


def controllers():
    return ([1] if active(HIGH) else []) if H.TESTING else H.controllers()


def busy():
    """Whether a task runs, None when the assistant does not answer."""
    url = os.environ.get("HBSW_TASKS", "http://127.0.0.1:5595/status")
    try:
        request = urllib.request.Request(url, data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(request, timeout=3) as reply:
            return json.loads(reply.read().decode()).get("active") is not False
    except (OSError, ValueError):
        return None


def all_units():
    return list(H.UNITS.values()) + [H.LOG_UNIT[:-len(".service")]]


def look():
    selected = H.FLAG.exists()
    running = [unit for unit in all_units() if active(unit)] if selected else []
    return {"selected": selected, "active": running, "controllers": len(controllers()), "disarmed": H.disarmed(),
            "busy": busy() if ASSISTANT in running else False if not running else None,
            "high": [show(HIGH, "ActiveState"), show(HIGH, "MainPID")] if selected else []}


# --------------------------------------------------------------------------------------------------- comparison

def mark(info):
    return "%d:%d:%d:%d" % (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def found(path, known=None):
    """[content, mode, stat] of a file in HB_new, or None. An unchanged stat with the inode's change time saves reading it again."""
    target = H.NEW / path
    try:
        info = os.lstat(str(target))
    except OSError:
        return None
    if stat.S_ISLNK(info.st_mode):
        return [blob(os.readlink(str(target)).encode()), "link", mark(info)]
    if not stat.S_ISREG(info.st_mode):
        return ["", "other", ""]
    mode = "755" if info.st_mode & 0o100 else "644"
    if known and known[2] == mark(info):
        return [known[0], mode, known[2]]
    return [blob(target.read_bytes()), mode, mark(info)]


def record_path():
    return H.NEW / ".hb_deploy.json"


def pending_path():
    return H.NEW / ".hb_deploy_pending.json"


def load(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def read_text(path):
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def flat(value, front=""):
    if not isinstance(value, dict):
        return {front[:-1]: value}
    out = {}
    for key, inner in value.items():
        out.update(flat(inner, front + key + "."))
    return out


def voice_values(names):
    """These settings of the voice in the new version's stack.env, None when only root may read it. Never a key or another line."""
    names = {name for name in names if re.fullmatch(r"HB_[A-Z0-9_]+", name) and not re.search("KEY|TOKEN|SECRET|PASS", name)}
    path, out = H.NEW_ETC / "stack.env", {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    for line in lines:
        name, equals, value = re.sub(r"^\s*export\s+", "", line.strip()).partition("=")
        if equals and name in names:
            out[name] = value.strip().strip("\"'")
    return {name: value for name, value in out.items() if value}


def live_changes(sources):
    """{name: [text, changed keys]} of the live walk settings that differ from what the machine's files give."""
    out = {}
    if not (H.NEW_ETC / "assistant").is_dir():
        return out
    for name, text in H.live_settings(sources).items():
        old = read_text(H.NEW_ETC / "assistant" / name)
        if old == text:
            continue
        try:
            before, after = flat(json.loads(old or "{}")), flat(json.loads(text))
        except ValueError:
            before, after = {}, {}
        keys = [[key, before.get(key), after.get(key)] for key in sorted(set(before) | set(after)) if before.get(key) != after.get(key)]
        out[name] = [text, keys]
    return out


BUILDS = {"high": ("controller", "controller/build/run_r1"), "voice": ("voice/unitree_bridge", "voice/unitree_bridge/build/r1_bridge"),
          "integration": ("integration", "integration/build/hb_integration")}


def stale_builds():
    """Parts whose program is missing or was built from other sources (the record that build_on_robot.sh writes)."""
    out = []
    for part, (folder, binary) in BUILDS.items():
        if not (H.NEW / binary).is_file() or part == "voice" and not (H.NEW / "voice/.venv/bin/python").exists():
            out.append(part)
            continue
        record = read_text((H.NEW / binary).with_name(".hb_source_sha256"))
        if record is None:
            continue
        now, top = set(), H.NEW / folder
        for where, folders, names in os.walk(str(top)):
            if Path(where) == top:
                folders[:] = [name for name in folders if name not in ("build", "thirdparty", ".venv") and not name.startswith("build_")]
            for name in names:
                if name.endswith((".cpp", ".cc", ".c", ".hpp", ".h", ".cmake")) or name == "CMakeLists.txt":
                    path = Path(where) / name
                    if not path.is_symlink():
                        now.add("%s  ./%s" % (hashlib.sha256(path.read_bytes()).hexdigest(), path.relative_to(top)))
        if now != set(record.splitlines()):
            out.append(part)
    return out


def compare(ask):
    if H.NEW.is_symlink() or not H.NEW.is_dir():
        raise Stop("không thấy thư mục %s thật trên robot. Robot mới: xem docs/side-by-side.md mục 1" % H.NEW)
    record = load(record_path())
    known = record.get("files", {})
    differ, edited = {}, []
    for path, (want, mode) in ask["table"].items():
        have = found(path, known.get(path))
        if have is None or have[:2] != [want, mode]:
            differ[path] = have and have[:2]
        if path in known and have and have[0] != known[path][0] and have[0] != want:
            edited.append(path)
    extra = {}
    for path in known:
        if path not in ask["table"]:
            have = found(path, known[path])
            if have:
                extra[path] = have[:2]
    units = [unit for unit in H.UNITS.values() if not (H.UNIT_DIR / (unit + ".service")).exists() and "teleop" not in unit]
    return {"record": {key: value for key, value in record.items() if key != "files"}, "first": not record, "differ": differ,
            "edited": edited, "extra": extra, "live": live_changes(ask["live"]), "conf": read_text(H.NEW_ETC / "giong_noi.conf"),
            "stack": voice_values(ask["voice_names"]), "etc": H.NEW_ETC.is_dir(), "missing_units": units, "stale": stale_builds(), "pending": load(pending_path()), "state": look(),
            "copied": (read_text(H.NEW / "COMMIT") or "").strip()[:200]}


# --------------------------------------------------------------------------------------------------- installation

class Work:
    def __init__(self, plan):
        self.plan, self.part = plan, plan["mode"] == "part"
        self.owner = H.NEW.stat()
        self.top = H.NEW.with_name("HB_new_backups")
        self.folder = self.top / ("hbdeploy_" + plan["id"])
        self.saved = []             # [path, None or how it was]
        self.restarted = []
        self.was_active = []
        self.began = self.clock = time.monotonic()

    # ---- messages
    def note(self, text):
        try:
            with open(str(self.folder / "nhat-ky.txt"), "a", encoding="utf-8") as file:
                file.write("%s %s\n" % (time.strftime("%H:%M:%S"), text))
        except OSError:
            pass

    def say(self, text):
        self.note(text)
        tell("say", text=text)

    def step(self, name):
        now = time.monotonic()
        self.note("%s: %.1f giây" % (name, now - self.clock))
        tell("step", name=name, seconds=round(now - self.clock, 1))
        self.clock = now

    # ---- the two guards
    def allowed(self, path):
        """Only the new version. A link inside HB_new that leads out of it, for example into HB, is refused as well."""
        parent = path.parent
        while not parent.exists():
            parent = parent.parent
        real = parent.resolve()
        tree, etc = H.NEW.resolve(), H.NEW_ETC.resolve()
        if real == tree or tree in real.parents:
            inside = str(path.relative_to(H.NEW))
            if self.part and group(inside) and inside not in (".hb_deploy.json", ".hb_deploy_pending.json", "COMMIT"):
                raise Stop("lỗi trong lệnh cài: %s thuộc bộ điều khiển, lệnh này không được ghi" % inside)
            return
        if real == etc or etc in real.parents:
            return
        if not self.part and (real == H.UNIT_DIR.resolve() and path.name.startswith("hbnew_") or path == H.COMMAND):
            return
        raise Stop("không được ghi ra ngoài bản mới: %s" % path)

    def service(self, verb, unit):
        """Never through a dependency: starting the voice would otherwise start a stopped motor controller."""
        if unit not in all_units() or not H.FLAG.exists():
            raise Stop("lỗi trong lệnh cài: không được %s %s" % (verb, unit))
        if self.part and unit in (HIGH, QUEST, "hbnew_teleop_cert"):
            raise Stop("lỗi trong lệnh cài: %s thuộc bộ điều khiển" % unit)
        if unit == HIGH and verb != "start" and controllers() and not H.disarmed():
            raise Stop("bộ điều khiển không báo DISARMED, không tắt nó")
        self.note("%s %s" % (verb, unit))
        H.systemctl("--job-mode=ignore-dependencies", verb, unit + ".service")

    # ---- files
    def own(self, path):
        if os.geteuid() == 0:
            os.chown(str(path), self.owner.st_uid, self.owner.st_gid, follow_symlinks=False)

    def save(self, path):
        """Remembers how this file was. Everything is saved before the first change."""
        self.allowed(path)
        if any(path == old for old, _ in self.saved):
            return
        try:
            info = os.lstat(str(path))
        except OSError:
            self.saved.append((path, None))
            return
        copy = self.folder / "cu" / str(path).lstrip("/")
        copy.parent.mkdir(parents=True, exist_ok=True)
        if stat.S_ISLNK(info.st_mode):
            os.symlink(os.readlink(str(path)), str(copy))
        elif stat.S_ISREG(info.st_mode):
            shutil.copyfile(str(path), str(copy))
        else:
            raise Stop("%s không phải là tệp thường" % path)
        self.saved.append((path, (copy, stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid)))

    def put(self, path, source, mode=None, link=False, owner=None):
        """Writes beside the target and renames: a running program and a hard link of the original version keep their old file."""
        self.allowed(path)
        missing, parent = [], path.parent
        while not parent.exists():
            missing.append(parent)
            parent = parent.parent
        path.parent.mkdir(parents=True, exist_ok=True)
        for folder in missing:
            self.own(folder)
        fresh = path.with_name("." + path.name[:80] + ".moi")
        if fresh.is_symlink() or fresh.exists():
            fresh.unlink()
        if link:
            os.symlink(source, str(fresh))
        elif isinstance(source, bytes):
            fresh.write_bytes(source)
        else:
            shutil.copyfile(str(source), str(fresh))
        if not link:
            os.chmod(str(fresh), mode)
        if os.geteuid() == 0:
            uid, gid = owner or (self.owner.st_uid, self.owner.st_gid)
            os.chown(str(fresh), uid, gid, follow_symlinks=False)
        os.replace(str(fresh), str(path))

    def put_back(self):
        failed = []
        for path, was in reversed(self.saved):
            try:
                if was is None:
                    if path.is_symlink() or path.exists():
                        path.unlink()
                elif was[0].is_symlink():
                    self.put(path, os.readlink(str(was[0])), link=True, owner=was[2:])
                else:
                    self.put(path, was[0], was[1], owner=was[2:])
            except (OSError, Stop) as error:
                failed.append("%s (%s)" % (path, error))
        os.sync()
        return failed

    # ---- steps
    def receive(self):
        """The files come as a tar stream, named by number. Nothing of the running version changes here."""
        send = self.plan["send"]
        size = sum(item["size"] for item in send)
        if shutil.disk_usage(str(self.top)).free < 3 * size + 300e6:
            raise Stop("ổ đĩa của robot gần đầy")
        stage = self.folder / "moi"
        stage.mkdir()
        got = 0
        if send:
            with os.fdopen(0, "rb", closefd=False) as stream, tarfile.open(fileobj=stream, mode="r|gz") as tar:
                for member in tar:
                    item = send[int(member.name)]
                    data = tar.extractfile(member).read()
                    if blob(data) != item["hash"]:
                        raise Stop("nhận sai nội dung %s" % item["path"])
                    (stage / member.name).write_bytes(data)
                    got += 1
        if got != len(send):
            raise Stop("kết nối bị ngắt giữa lúc gửi")
        self.step("gửi %d tệp, %.1f MB" % (got, size / 1e6))

    def verify_unchanged(self):
        """The plan was made without the lock. Another writer in between means a new look is needed."""
        for item in self.plan["send"] + self.plan["delete"]:
            have = found(item["path"])
            if (have and have[:2]) != item["seen"]:
                raise Stop("%s vừa bị thay đổi trên robot. Chạy lại lệnh" % item["path"])

    def write_files(self):
        for number, item in enumerate(self.plan["send"]):
            source = self.folder / "moi" / str(number)
            link = item["mode"] == "link"
            self.put(H.NEW / item["path"], source.read_bytes().decode() if link else source, 0o755 if item["mode"] == "755" else 0o644, link)
        for item in self.plan["delete"]:
            path = H.NEW / item["path"]
            self.allowed(path)
            if path.is_symlink() or path.exists():
                path.unlink()
            for folder in path.parents:
                if folder == H.NEW or any(folder.iterdir()):
                    break
                folder.rmdir()
        for name, text in self.plan["live"].items():
            self.put(H.NEW_ETC / "assistant" / name, text.encode(), 0o644, owner=(os.geteuid(), os.getegid()))
        if self.plan["conf"] is not None:
            path = H.NEW_ETC / "giong_noi.conf"         # the running service looks at it every second: put() replaces it in one step
            have = path.stat() if path.exists() else None
            self.put(path, self.plan["conf"].encode(), 0o644, owner=(have.st_uid, have.st_gid) if have else (os.geteuid(), os.getegid()))
        os.sync()

    def unit_texts(self):
        return {unit: read_text(H.UNIT_DIR / (unit + ".service")) for unit in all_units()}

    def build(self, parts):
        for part in parts:
            jobs = "2" if self.part else str(os.cpu_count() or 4)     # an armed robot needs its processor
            home = str(H.HOME)
            settings = {"HOME": home, "HB_ROOT": str(H.NEW), "HB_COLOR": "0", "JOBS": jobs, "LANG": "C.UTF-8",
                        "PATH": home + "/.local/bin:" + os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")}
            command = ["nice", "-n", "19", "bash", str(H.NEW / SCRIPTS / "build_on_robot.sh"), part]
            if os.geteuid() == 0:
                command = ["runuser", "-u", H.RUN_USER, "--", "env"] + ["%s=%s" % pair for pair in settings.items()] + command
            self.command(command, "build " + part, dict(os.environ, **settings))
            self.step("build " + part)

    def command(self, command, name, env=None):
        done = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                              universal_newlines=True, errors="replace")
        self.note("$ %s\n%s" % (name, done.stdout))
        if done.returncode:
            raise Stop("%s không đạt:\n    %s" % (name, "\n    ".join(done.stdout.strip().splitlines()[-6:])))

    def check(self):
        """The new version's own checks, seen as its services see it. They send no motor command."""
        for script in self.plan["checks"]:
            self.command(H.runner(nice=15) + ["/bin/bash", str(H.OLD / SCRIPTS / script[0])] + script[1:], " ".join(script))
        if self.plan["checks"]:
            self.step("kiểm tra trước khi chạy")

    def restart(self, units):
        """Restarts what ran before, in the order of the start. The controller only in the mode full."""
        units = [unit for unit in all_units() if unit in units and unit in self.was_active]
        if not units:
            return
        reason = refusal(self.plan["mode"], look())     # building and checking took a while
        if reason:
            raise Stop(reason)
        self.restarted = units
        if HIGH in units:
            self.stop_for_controller(units)
        for unit in units:
            self.start(unit, "start" if HIGH in units else "restart")
        self.healthy(units)
        self.step("khởi động lại " + ", ".join(units))

    def stop_for_controller(self, units):
        for unit in reversed(units):                    # clients first, the motor owner after them
            if unit != INTEGRATION:                     # it reports DISARMED, so it stays until the controller is down
                self.service("stop", unit)
        end = time.monotonic() + 15
        while controllers():
            if time.monotonic() > end:
                raise Stop("bộ điều khiển cũ chưa tắt hẳn")
            time.sleep(.2)
        if INTEGRATION in units:
            self.service("stop", INTEGRATION)

    def start(self, unit, verb):
        since = time.monotonic()
        H.systemctl("reset-failed", unit + ".service", check=False)
        self.service(verb, unit)
        if unit == HIGH:
            H.wait(lambda: H.disarmed(since), 5 if H.TESTING else 60, "bộ điều khiển mới không báo DISARMED")

    def healthy(self, units):
        if ASSISTANT in units:
            H.wait(lambda: busy() is not None, 5 if H.TESTING else 90, "trợ lý không trả lời sau khi chạy lại")
        before = {unit: show(unit, "MainPID") for unit in units}
        time.sleep(.3 if H.TESTING else 6.5)            # longer than every RestartSec=: a restart loop shows as another PID
        down = [unit for unit in units if show(unit, "ActiveState") != "active" or show(unit, "MainPID") != before[unit]]
        if down:
            raise Stop("không chạy ổn: %s. Xem: journalctl -u %s" % (", ".join(down), down[0]))

    def undo(self, reason):
        """Everything as before. Services that were not touched yet stay untouched."""
        self.say("HỎNG: %s" % reason)
        self.say("Đang trả lại bản trước.")
        units, left_alone = self.restarted, False
        if HIGH in units and controllers() and not H.disarmed():
            units, left_alone = [unit for unit in units if unit not in (HIGH, INTEGRATION)], True
        failed = self.put_back()
        if self.plan["install"]:
            H.systemctl("daemon-reload", check=False)
        try:
            if {"voice/uv.lock", "voice/pyproject.toml"} & {item["path"] for item in self.plan["send"]} and "voice" in self.plan["build"]:
                self.build(["voice"])                   # the Python packages of the old lock file
            if HIGH in units:
                for unit in reversed(units):
                    if active(unit) and unit != INTEGRATION:
                        self.service("stop", unit)
            for unit in units:
                self.start(unit, "restart")
            if units:
                self.healthy(units)
        except (Stop, H.SwitchError, OSError) as error:
            failed.append(str(error))
        if left_alone:
            failed.append("bộ điều khiển không báo DISARMED nên được để yên. Đỡ robot rồi chạy: ~/HB_new/hb_new_stop")
        if failed:
            self.remember_pending()
            self.say("CHƯA trả lại được hết: " + "; ".join(failed))
            self.say("Bản lưu: %s. Xem: hb-switch status" % self.folder)
            return 4
        self.say("Đã trả lại đúng bản trước." + ("" if units else " Không dịch vụ nào bị khởi động lại."))
        return 3

    def write_record(self):
        old, table = load(record_path()), self.plan["table"]
        files = {}
        for path in set(table) | set(old.get("files", {})):
            have = found(path)
            if have and path in table and have[:2] == table[path]:
                files[path] = have
            elif have and path in old.get("files", {}):
                files[path] = old["files"][path]        # held back: still the version that an earlier deploy brought
        record = dict(self.plan["record"], files=files)
        if self.part and self.plan["held"]:
            record["controller"] = old.get("controller")
        text = json.dumps(record, ensure_ascii=False, indent=0) + "\n"
        self.put(record_path(), text.encode(), 0o644)
        line = "%s %s %s%s\n" % (record["commit"], record["time"], record["subject"], " (có sửa chưa commit)" if record["modified"] else "")
        self.put(H.NEW / "COMMIT", line.encode(), 0o644)

    def remember_pending(self):
        """A power cut from here on leaves new files that no service runs yet: the next deploy reads this and finishes the work."""
        self.put(pending_path(), json.dumps({"units": self.plan["restart"], "build": self.plan["build"]}).encode(), 0o644)

    def rotate(self):
        """Only folders with the name and the state file of these two commands."""
        mine = sorted(path for path in self.top.glob("hbdeploy_*") if (path / "state.json").is_file() and not path.is_symlink())
        for path in mine[:-KEEP]:
            shutil.rmtree(str(path), ignore_errors=True)
        shutil.rmtree(str(self.folder / "moi"), ignore_errors=True)

    def run(self):
        plan = self.plan
        if self.top.is_symlink():
            tell("say", text="KHÔNG cài: %s là liên kết. Chưa đổi gì trên robot." % self.top)
            return 1
        self.top.mkdir(exist_ok=True)
        self.own(self.top)
        name, number = self.folder.name, 1
        while self.folder.exists():                     # two deploys in the same second
            number += 1
            self.folder = self.top / ("%s-%d" % (name, number))
        self.folder.mkdir(mode=0o755)
        H.say = self.note
        state = look()
        reason = refusal(plan["mode"], state)
        if state["selected"] != plan["selected"]:
            reason = "robot vừa chuyển bản. Chạy lại lệnh"
        self.was_active = state["active"]
        try:
            if reason:
                raise Stop(reason)
            self.receive()
            self.verify_unchanged()
            texts = {}
            if plan["install"]:
                (H.NEW_ETC / "assistant").mkdir(parents=True, exist_ok=True)
            for item in plan["send"] + plan["delete"]:
                self.save(H.NEW / item["path"])
            for name in LIVE if plan["install"] else plan["live"]:
                self.save(H.NEW_ETC / "assistant" / name)
            if plan["conf"] is not None:
                self.save(H.NEW_ETC / "giong_noi.conf")
            for part in plan["build"]:
                binary = H.NEW / BUILDS[part][1]
                self.save(binary)
                self.save(binary.with_name(".hb_source_sha256"))
            if plan["install"]:
                texts = self.unit_texts()
                for unit in texts:
                    self.save(H.UNIT_DIR / (unit + ".service"))
                self.save(H.COMMAND)
            self.write_state("đang cài")
            self.save(pending_path())
            self.remember_pending()
        except (Stop, OSError, EOFError, ValueError, tarfile.TarError) as error:
            shutil.rmtree(str(self.folder), ignore_errors=True)
            tell("say", text="KHÔNG cài: %s. Chưa đổi gì trên robot." % (error or "kết nối bị ngắt"))
            return 1
        self.step("lưu bản cũ")
        try:
            self.write_files()
            self.step("ghi %d tệp, xóa %d tệp" % (len(plan["send"]), len(plan["delete"])))
            if plan["install"]:
                H.__file__ = str(H.NEW / UNIT_WRITER)
                H.install(refresh=True)
                after = self.unit_texts()
                plan["restart"] = plan["restart"] + [unit for unit in texts if texts[unit] is not None and after[unit] != texts[unit]]
                self.step("cài dịch vụ hbnew")
            self.build(plan["build"])
            if state["selected"]:
                self.check()
                units = set(plan["restart"])
                if HIGH in units & set(self.was_active):
                    units |= {AGENT, ASSISTANT, QUEST}  # systemd stops the agent with it; the other two send it commands
                self.restart(units)
        except BaseException as error:                  # whatever happens, the old version comes back
            code = self.undo(str(error) or error.__class__.__name__)
            self.write_state("đã trả lại" if code == 3 else "trả lại chưa hết")
            if code == 3 and self.part and plan["held"]:
                self.say("Bộ điều khiển trên robot cũng khác bản trên máy. Nếu phần mới cần bộ điều khiển mới thì dùng ./hb_new_full.sh")
            self.rotate()
            return code
        self.write_record()
        pending_path().unlink()
        self.write_state("đã cài")
        self.rotate()
        after = look()
        if self.part and state["selected"] and after["high"] != state["high"]:
            self.say("CHÚ Ý: bộ điều khiển đã đổi trạng thái trong lúc cập nhật (%s thành %s). Lệnh này không đụng tới nó. Xem: hb-switch status"
                     % (" ".join(state["high"]), " ".join(after["high"])))
        return 0

    def write_state(self, text):
        data = {"state": text, "time": time.strftime("%Y-%m-%d %H:%M:%S"), "mode": self.plan["mode"], "commit": self.plan["record"]["commit"],
                "files": [[str(path), was is not None] for path, was in self.saved]}
        (self.folder / "state.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def install(plan):
    import fcntl
    os.umask(0o022)
    for number in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
        signal.signal(number, signal.SIG_IGN)           # a lost connection does not stop the work in the middle
    signal.signal(signal.SIGPIPE, signal.SIG_IGN)
    with open(str(H.RUN / "hb_switch.lock"), "w") as lock:      # the lock of hb-switch: no switch during a deploy either
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            tell("say", text="KHÔNG cài: một lệnh cài hoặc chuyển bản khác đang chạy trên robot. Chưa đổi gì.")
            return 1
        return Work(plan).run()


# --------------------------------------------------------------------------------------------------- start

def become_root(boot):
    """Asks for sudo's password through the connection. It goes from the terminal to sudo and is not kept."""
    python = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable
    command = ["--", python, "-I", "-u", "-c", boot]
    quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if subprocess.run(["sudo", "-n", "true"], stdin=subprocess.DEVNULL, **quiet).returncode == 0:
        tell("sudo", ready=True)
        os.execvp("sudo", ["sudo", "-n"] + command)
    for attempt in range(3):
        tell("sudo", ready=False, again=attempt > 0)
        word = read_line()
        if subprocess.run(["sudo", "-S", "-k", "-p", "", "true"], input=word, **quiet).returncode == 0:
            tell("sudo", ready=True, send=True)
            os.execvp("sudo", ["sudo", "-S", "-k", "-p", ""] + command)
    raise Stop("sai mật khẩu sudo ba lần")


def main(switch_source, boot):
    global H
    import types
    H = types.ModuleType("hb_switch")
    H.__file__ = "hb_switch.py"
    exec(compile(switch_source, "hb_switch.py", "exec"), H.__dict__)
    try:
        message = read_message()
        if message["t"] == "stack":                     # as root: which settings of stack.env the settings file overrides
            tell("stack", values=voice_values(message["names"]) or {})
            message = read_message()
        if message["t"] == "install":
            code = install(message)
            tell("end", code=code)
            return code
        tell("compared", **compare(message))
        if read_message()["t"] == "sudo":
            become_root(boot)
    except EOFError:
        return 1
    except Stop as error:
        tell("error", text=str(error))
        return 1
    return 0
