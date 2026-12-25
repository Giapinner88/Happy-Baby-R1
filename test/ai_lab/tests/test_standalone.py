"""T075, case F1 of contracts/verification.md: turns without the train machine, the laptop or a model.

Runs in the voice environment, because dispatch.py reads the product's wording rules. A cold boot and concurrent load on a
Jetson are not shown here.
"""
import ast
import json
import re
import subprocess
import sys
import sysconfig
from pathlib import Path

import pytest

LAB = Path(__file__).resolve().parents[1]
REPO = LAB.parents[1]
HYBRID = LAB / "hybrid"
CORE = REPO / "voice/hb_voice/kb002"  # the part that also runs on the robot; hybrid/ shows it under the old names
sys.path[:0] = [p for p in (str(LAB / "router"), str(LAB)) if p not in sys.path]
import router  # noqa: E402
from hybrid import dialogue, knowledge as kb  # noqa: E402
from test_evidence_dispatch import World  # noqa: E402  the same fake camera, models and speaker

# Every file of kb002/ and hybrid/ is in one of these lists, so that a new one cannot slip in unchecked.
CORE_RUNTIME = ("__init__.py", "arithmetic.py", "claim_check.py", "counting.py", "dialogue.py", "digits.py", "dispatch.py", "evidence.py",
                "eyes.py", "face_model.py", "gestures.py", "hand_model.py", "knowledge.py", "looking.py", "memory.py", "numbers_vi.py", "people.py", "router.py", "stage2.py", "v3.py", "rag_v4.py", "tts_norm_vi.py")
LAB_RUNTIME = ("__init__.py", "budget.py", "filler.py", "perception.py", "trace.py", "vlm.py")
LOOKING = ("counting.py", "digits.py", "face_model.py", "hand_model.py", "people.py", "perception.py")  # they load models, in a process of their own
RUNTIME = [*(CORE / n for n in CORE_RUNTIME), *(HYBRID / n for n in LAB_RUNTIME)]
# Offline tools and judges. They have no need of a particular machine either, so they are held to the same rule.
TOOLS_CHECKED = ("knowledge_import.py", "metrics.py", "oracle.py", "splits.py", "vision_split.py", "person_admin.py")
EXEMPT = {"arithmetic_bench.py": "benchmark", "blind_bench.py": "benchmark", "knowledge_bench.py": "benchmark",
          "vision_bench.py": "benchmark", "look_bench.py": "benchmark", "hand_bench.py": "benchmark",
          "hand_scenes.py": "puts public pictures of hands into rooms for hand_bench.py",
          "route_bench.py": "benchmark of a llama-server on this machine", "route_run.sh": "benchmark, starts that server",
          "vision_fetch.py": "fetch script for public pictures", "inventory.py": "records git and GPU of a measurement run", "person_identity.py": "uses os for atomic chmod 0600 local profile persistence"}
DATA = ("knowledge/system.txt", "knowledge/general.json", "knowledge/events/*.json", "knowledge/samples/*.json")
NOT_RUN = ("coverage.md", "SCORING.md", "knowledge/template/*", "knowledge/questions_*.json", "arithmetic_cases/*.json", "vision_manifest.json", "sample_profiles_manifest.json")  # documents and benchmark cases
# What the dispatcher loads from outside kb002/.
OUTSIDE = (LAB / "router/router.py", REPO / "voice/hb_voice/__init__.py", REPO / "voice/hb_voice/config.py",
           REPO / "voice/hb_voice/camera_consent.py")

# A path, host or service of the train machine or the laptop. /run/hb is the robot's own and is not meant.
MACHINE = re.compile(r"/home/|~/|hb-assets|hb-worktrees|ubuntu22|\btrain\b|\blaptop\b|localhost|\bssh\b|https?://|"
                     r"\b\d{1,3}(?:\.\d{1,3}){3}\b|(?<![\\\w])[A-Za-z]:\\|/tmp/|/opt/|/var/")  # a drive, not "\d:\d"
NEEDS_A_PEER = {"ftplib", "http", "httpx", "multiprocessing", "openai", "os", "requests", "smtplib", "socket", "ssl",
                "subprocess", "urllib", "websockets"}


def matching(patterns):
    return [p for pattern in patterns for root in (CORE, HYBRID) for p in root.glob(pattern)]


def strings(path):
    """The string constants of a module. Docstrings and comments are not code."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    return [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and type(n.value) is str and id(n) not in docs]


def imported(path):
    """Top names of every import, also those inside functions. Relative imports stay inside hybrid/."""
    names = set()
    for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(n, ast.Import):
            names |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom) and not n.level:
            names.add(n.module.split(".")[0])
    return names


def test_every_file_of_the_lab_is_classified():
    found = {p for root in (CORE, HYBRID) for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts}
    listed = {*RUNTIME, *(HYBRID / n for n in (*TOOLS_CHECKED, *EXEMPT)), CORE / "person_identity.py", *matching((*DATA, *NOT_RUN))}
    assert found - listed == set()
    assert set(RUNTIME) <= found


@pytest.mark.parametrize("path", [*RUNTIME, *(HYBRID / n for n in TOOLS_CHECKED), *OUTSIDE], ids=lambda p: p.name)
def test_code_names_no_development_machine(path):
    assert [s for s in strings(path) if MACHINE.search(s)] == []


@pytest.mark.parametrize("path", matching(DATA), ids=lambda p: p.name)
def test_data_names_no_development_machine(path):
    assert MACHINE.findall(path.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("path", RUNTIME, ids=lambda p: p.name)
def test_runtime_modules_need_the_standard_library_and_the_router_only(path):
    name, names = path.name, imported(path)
    if path == HYBRID / "__init__.py":  # it only opens the way to kb002/
        names -= {"hb_voice"}
    packages = {"numpy", "onnxruntime", "PIL"} | ({"cv2"} if name == "perception.py" else set())
    assert names - sys.stdlib_module_names <= {"router"} | (packages if name in LOOKING else set())
    text = path.read_text(encoding="utf-8")
    if name in ("counting.py", "perception.py"):  # a child process on a socket pair, never an address
        assert ".connect(" not in text and ".bind(" not in text and (name == "perception.py" or "socketpair()" in text)
        names -= {"socket", "subprocess"}
    if name == "people.py":  # a socket of this machine, never an address
        assert "socket.AF_UNIX" in text and text.count(".connect(") == 1 and "AF_INET" not in text
        names -= {"socket"}
    assert not names & NEEDS_A_PEER


# A new process with an empty home, no environment, no network and no model, the way the robot would start cold.
COLD = r'''
import sys
opened, peers = set(), []

def watch(event, args):
    if event == "open" and isinstance(args[0], str):
        opened.add(args[0])
    elif event in ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname", "socket.sendto", "socket.bind",
                   "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn"):
        peers.append(event)
        raise OSError("there is no other machine")

sys.addaudithook(watch)
lab = sys.argv[1]
sys.path[:0] = [lab + "/router", lab]
import asyncio, json, random
from hybrid import knowledge as kb
from hybrid.dispatch import PEOPLE, Dispatcher
from hybrid.evidence import Evidence, Ledger, Value

async def look(ledger, unit, grant):
    link = ledger.ask("people", "observation", budget_s=2, grant=grant, frame="f" + grant)
    now = ledger.clock()
    seen = Evidence(link, "observation", "ready", "fake", Value(4, unit, PEOPLE), now, now + 5)
    return seen if ledger.post(seen) else None

async def speak(text):
    pass

async def main():
    random.seed(0)  # a sum gets one of many sentences
    ledger = Ledger("cold")
    store = kb.Knowledge(kb.Library(events=(kb.DATA / "samples",)), ledger, lambda: 1_907_000_000.0)  # June 2030
    store.activate(["may-em"])
    d = Dispatcher(ledger, store, look=look, models={}, speak=speak, tools=("cancel_task",))
    said = []
    for words, busy in (("Có mấy người?", False), ("92 trừ 153 bằng bao nhiêu?", False),
                        ("Sự kiện này gửi xe ở đâu vậy?", False), ("Mình tên là Nam", False),
                        ("Bạn nhớ tên mình không?", False), ("Kể chuyện đi", False), ("Dừng lại ngay", True)):
        d.busy = busy
        said.append(" ".join((await d.answer(words)).said))
    return said, [a["name"] for a in d.gate.admitted]

said, admitted = asyncio.run(main())
files = sorted(opened)
extra = sorted({name.split(".")[0] for name, module in list(sys.modules.items())
                if "site-packages" in (getattr(module, "__file__", None) or "")})
print(json.dumps({"said": said, "admitted": admitted, "opened": files, "peers": peers, "packages": extra}))
'''


def test_three_cold_starts_without_network_home_or_model(tmp_path):
    runs = []
    for _ in range(3):
        done = subprocess.run([sys.executable, "-I", "-B", "-c", COLD, str(LAB)], cwd=tmp_path, capture_output=True,
                              text=True, encoding="utf-8", env={"HOME": str(tmp_path), "PATH": ""}, timeout=60)
        assert done.returncode == 0, done.stderr[-2000:]
        runs.append(json.loads(done.stdout.splitlines()[-1]))
    assert runs[1]["said"] == runs[2]["said"] == runs[0]["said"]
    people, total, parking, _, name, story, stop = runs[0]["said"]
    assert "4 người" in people and "âm 61" in total.lower() and "tầng hầm" in parking and "Nam" in name
    assert story == router.SAY["no_answer"] and stop == ""
    for run in runs:
        assert run["admitted"] == ["cancel_task"] and run["peers"] == [] and list(tmp_path.iterdir()) == []
        # loguru and PyYAML come in through voice/hb_voice; hybrid/ itself asks for no package
        assert set(run["packages"]) <= {"loguru", "yaml", "_distutils_hack"}
        roots = [REPO, *map(Path, {sys.prefix, sys.base_prefix, sysconfig.get_path("stdlib")}), Path("/usr/share/zoneinfo"),
                 Path("/proc"), Path("/dev"), Path("/etc/localtime")]
        assert [f for f in run["opened"] if not any(Path(f).is_relative_to(root) for root in roots)] == []


# models gone
def without(gone, way, sees=(4,)):
    """`way`: the model was never there, its connection fails, or it never answers."""
    w = World(sees=sees)
    for name in gone:
        if way == "absent":
            del w.d.models[name]
        else:
            w.d.models[name] = w.model(name, [way])
    w.d.knowledge = kb.Knowledge(kb.Library(events=(kb.DATA / "samples",)), w.ledger, lambda: 1_907_000_000.0)
    w.d.knowledge.activate(["may-em"])
    return w


WAYS = pytest.mark.parametrize("way", ["absent", "drop", "hang"])
GONE = pytest.mark.parametrize("gone", [("cloud",), ("local",), ("cloud", "local")], ids=["no cloud", "no local", "neither"])


@GONE
@WAYS
def test_counts_sums_facts_memory_and_stop_work(gone, way):
    w = without(gone, way)
    assert "4 người" in w.ask("Có mấy người?").said[0]
    assert "âm 61" in w.ask("92 trừ 153 bằng bao nhiêu?").said[0].lower()
    fact = w.ask("Sự kiện này gửi xe ở đâu vậy?")
    assert fact.why == "fact" and "tầng hầm" in fact.said[0]
    w.ask("Mình tên là Nam")  # whoever answers this, the name is kept
    assert "Nam" in w.ask("Bạn nhớ tên mình không?").said[0]
    assert "4" in w.ask("Lúc nãy có mấy người?").said[0] and w.looks == 1
    w.asked.clear()
    w.d.busy = True
    assert w.ask("Dừng lại ngay").owner == "rules"
    assert [a["name"] for a in w.d.gate.admitted] == ["cancel_task"] and w.asked == []


@WAYS
@pytest.mark.parametrize("gone,answer", [("cloud", "Mình ở đây nè."), ("local", "Mình nghe đây.")])
def test_the_model_that_is_left_answers_chat(gone, answer, way):
    assert without((gone,), way).ask("Kể chuyện đi").said == [answer]


@WAYS
def test_with_no_model_left_chat_says_something_is_wrong(way):
    assert without(("cloud", "local"), way).ask("Kể chuyện đi").said == [router.SAY["no_answer"]]


@WAYS
def test_an_action_without_the_cloud_is_declined_and_says_why(way):
    w = without(("cloud",), way)
    assert w.ask("Tìm cái cốc đỏ giúp mình").said == [router.SAY["no_action"]] and w.d.gate.admitted == []


@pytest.mark.parametrize("sees", ["dead", "hang"])
def test_without_camera_and_models_nothing_is_made_up(sees):
    w = without(("cloud", "local"), "absent", sees=(sees,))
    assert w.ask("Có mấy người?").said == [dialogue.FAILED]
    assert w.ask("Lúc nãy có mấy người?").said == [dialogue.past(None)]


@pytest.mark.parametrize("words", ["Đừng đi nữa", "Dừng lại đi bạn", "Hủy đi"])
def test_stop_wording_stops_the_task_without_the_cloud(words):
    w = without(("cloud",), "absent")
    w.d.busy = True
    w.ask(words)
    assert [a["name"] for a in w.d.gate.admitted] == ["cancel_task"]


def test_no_chat_is_offered_when_no_model_is_left():
    said = without(("cloud", "local"), "absent").ask("Tìm cái cốc đỏ giúp mình").said[0]
    assert "trò chuyện" not in said
