"""S4b: the bbox stage as a call. The same files, decisions and checks as the child-process path, switches off and on.

Offline: a fake OpenAI server on loopback, a fake runtime root, no robot. pipeline.py runs under an interpreter that has cv2
(speed.bench_bbox.cv2_python); without one these tests are skipped and say why.
"""
import hashlib
import inspect
import json
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "assistant/app"
TARGET = APP / "experiments/r1_target_control"
sys.path[:0] = [str(ROOT / "test" / "ai_lab"), str(APP)]
from speed import bench_bbox as bench  # noqa: E402
from ai_modules.vision import openai_grounding as grounding  # noqa: E402

pytestmark = pytest.mark.skipif(bench.cv2_python() is None, reason="needs an interpreter with cv2, numpy and PIL (HB_CV2_PYTHON)")
IDS = [item["id"] for item in bench.CASES]
# what each case must end as, so that a matrix of equal failures cannot pass
STATUS = {"centre": "planned", "left": "planned", "right": "planned", "far_left": "unreachable_head", "measured_seed": "planned",
          "local_range": "planned", "local_comp": "planned", "ask": "needs_clarification", "not_found": "target_not_found",
          "label_contradiction": "needs_clarification", "provider_500": None, "provider_refusal": None,
          "provider_malformed": None, "verify_clear": "planned", "verify_pink_asks": "needs_clarification",
          "cloud_mismatch": "target_not_found", "cloud_match": "planned", "cloud_unknown": "needs_clarification",
          "cloud_error": "needs_clarification", "cloud_match_local_range": "planned"}
OUTCOME = {"verify_clear": "clear", "verify_pink_asks": "unconfirmed", "cloud_mismatch": "rejected", "cloud_match": "verified",
           "cloud_unknown": "unconfirmed", "cloud_error": "unconfirmed", "cloud_match_local_range": "verified"}
CALLS = {"cloud_mismatch": ["ground", "verify"], "cloud_match": ["ground", "verify"], "cloud_unknown": ["ground", "verify"],
         "cloud_error": ["ground", "verify"], "cloud_match_local_range": ["ground", "verify"]}


@pytest.fixture(scope="module")
def lab(tmp_path_factory):
    root = tmp_path_factory.mktemp("s4b")
    with bench.Provider() as provider:
        world = bench.World(root / "world", provider, bench.cv2_python())
        driver = bench.Driver(world)
        try:
            yield SimpleNamespace(world=world, provider=provider, driver=driver, root=root)
        finally:
            driver.close()


def item_of(lab, name):
    return next(i for i in lab.world.cases if i["id"] == name)


def direct(lab, item, out, **extra):
    reply = lab.driver.ask(item, out, **extra)
    reply["calls"] = lab.provider.calls(lab.world.tag(item, out))
    return reply


def cli(lab, item, out, inline):
    result = lab.world.run_cli(item, out, inline)
    result["calls"] = lab.provider.calls(lab.world.tag(item, out))
    return result


def outcome(out):
    """(pipeline status or None, failure message or None) of an output folder."""
    out = Path(out)
    if (out / "pipeline.json").exists():
        return json.loads((out / "pipeline.json").read_text())["status"], None
    return None, json.loads((out / "failure.json").read_text())["message"]


@pytest.fixture(scope="module")
def runs(lab):
    """Every case through the three paths: pipeline.py as it was, pipeline.py --inline-bbox, and a call in a warm process."""
    base = lab.root / "runs"
    base.mkdir()
    found = {}
    jobs = [(item, inline) for item in lab.world.cases for inline in (False, True)]
    with ThreadPoolExecutor(4) as pool:
        futures = {(item["id"], "inline" if inline else "cli"): pool.submit(cli, lab, item, base / ("%s_%s" % (item["id"], "inline" if inline else "cli")), inline)
                   for item, inline in jobs}
        for key, future in futures.items():
            found[key] = future.result()
    for item in lab.world.cases:
        found[(item["id"], "direct")] = direct(lab, item, base / (item["id"] + "_direct"))
    for (name, variant), run in found.items():
        out = base / ("%s_%s" % (name, variant))
        run["out"], run["files"] = out, bench.snapshot(out)
        if variant == "direct":
            run["stdout"] = bench.stdout_value(json.dumps(run["result"]), out) if run["result"] else None
        else:
            run["stdout"] = bench.stdout_value(run["stdout"], out) if run["returncode"] == 0 else None
    return found


# ---------------------------------------------------------------- what must not change
def test_public_signatures_and_prompt_unchanged():
    expected = {"build_request": "(image_png: 'bytes', query: 'str', image_wh: 'tuple', config: 'dict') -> 'dict'",
                "query_openai": "(request: 'dict', timeout_s: 'float') -> 'dict'",
                "extract_proposal": "(response: 'dict', query: 'str') -> 'dict'"}
    assert {name: str(inspect.signature(getattr(grounding, name))) for name in expected} == expected
    assert hashlib.sha256(grounding.INSTRUCTIONS.encode()).hexdigest() == (
        "db7613ddba6d4484d199d70a6e51ee26a5573ab147f6b12df442bfd9dac53c31")
    assert hashlib.sha256(json.dumps(grounding.SCHEMA, sort_keys=True).encode()).hexdigest() == (
        "37d324ab7201382874a6fb3f019de1bf161ab9e91f8964fd5ac8457e3ad07ccb")


def test_the_call_takes_no_robot_arguments():
    code = ("import inspect, json, sys\nsys.path[:0] = %r\nimport view_core\n"
            "print(json.dumps({n: list(inspect.signature(getattr(view_core, n)).parameters) "
            "for n in ('run_bbox', 'run_captured_view')}))" % ([str(TARGET), str(APP)],))
    parameters = json.loads(subprocess.run([bench.cv2_python(), "-c", code], capture_output=True, text=True, check=True).stdout)
    assert parameters["run_captured_view"][:6] == ["capture_dir", "query", "output_dir", "bbox_config", "vision_config", "runtime_root"]
    assert {"query_fn", "argv"} <= set(parameters["run_captured_view"]) and {"query_fn", "argv"} <= set(parameters["run_bbox"])
    assert not [n for n in parameters["run_captured_view"] if any(w in n for w in ("robot", "execute", "ssh", "interface", "bbox_run"))]


def test_the_switch_is_off_by_default(lab, runs):
    assert "--inline-bbox" in subprocess.run([bench.cv2_python(), str(TARGET / "pipeline.py"), "--help"], capture_output=True,
                                             text=True).stdout
    started, _ = bench.started_processes(runs[("centre", "cli")]["popen"])
    assert len(started) == 1 and started[0]["args"][1].endswith("p2_bbox_baseline/run.py")  # still a child process without it


# ---------------------------------------------------------------- the same result from the three paths
@pytest.mark.parametrize("name", IDS)
def test_cli_inline_equivalence(runs, name):
    reference = runs[(name, "cli")]
    status, message = outcome(reference["out"])
    assert status == STATUS[name] and (message is None) == (STATUS[name] is not None)
    if name in OUTCOME:
        assert json.loads((reference["out"] / "bbox/verification.json").read_text())["outcome"] == OUTCOME[name]
    assert reference["calls"] == CALLS.get(name, ["ground"])
    for variant in ("inline", "direct"):
        mine = runs[(name, variant)]
        assert bench.differences(reference["files"], mine["files"]) == [], variant
        assert bench.differences(reference["stdout"], mine["stdout"], "stdout") == [], variant
        assert mine["calls"] == reference["calls"], variant
        assert outcome(mine["out"])[0] == status, variant


def test_target_json_keeps_its_shape(runs):
    keys = {"schema", "kind", "joints_rad", "details", "policy_sha256", "created_utc", "collision_checked", "balance_validated", "label",
            "target_id", "observation_id", "source_image_sha256", "preferred_arm", "selected_arm", "assumed_range_m", "range_source",
            "range_used_m", "range_fallback_reason", "range_is_measured"}
    for variant in ("cli", "inline", "direct"):
        out = runs[("centre", variant)]["out"]
        target, summary = json.loads((out / "target.json").read_text()), json.loads((out / "pipeline.json").read_text())
        assert set(target) == keys and target["schema"] == "r1_target_control.v1" and target["kind"] == "vision_head_and_arm_approx"
        assert target["collision_checked"] is False and target["balance_validated"] is False and target["range_is_measured"] is False
        assert summary["motor_commands_sent"] is False and summary["target"] == "target.json" and summary["api_called_this_run"] is True
        assert target["source_image_sha256"] == json.loads((out / "capture/capture.json").read_text())["image_sha256"]


def test_the_measured_range_switch_is_exercised(runs):
    for name in ("local_range", "local_comp", "cloud_match_local_range"):
        sample = json.loads((runs[(name, "cli")]["out"] / "range_sample.json").read_text())
        geometry = json.loads((runs[(name, "cli")]["out"] / "geometry.json").read_text())["details"]
        assert sample["error"] == "unknown_depth_convention" and geometry["range_fallback_reason"] == "unknown_depth_convention"
    assert not (runs[("centre", "cli")]["out"] / "range_sample.json").exists()
    assert json.loads((runs[("left", "cli")]["out"] / "target.json").read_text())["selected_arm"] == "left"


def test_inline_no_nested_process(runs):
    for name in IDS:
        for variant in ("inline", "direct"):
            other, git = bench.started_processes(runs[(name, variant)]["popen"])
            assert other == [], (name, variant)
            assert len(git) == 1 and git[0]["args"] == ["git", "rev-parse", "HEAD"]  # provenance.git_head, as before
        other, _ = bench.started_processes(runs[(name, "cli")]["popen"])
        assert len(other) == 1 and other[0]["args"][1].endswith("p2_bbox_baseline/run.py")
        assert (runs[(name, "inline")]["out"] / "stages.json").read_text().count('"stage"') == 1


def test_the_call_changes_nothing_global(lab, runs):
    reply = direct(lab, item_of(lab, "centre"), lab.root / "runs" / "again_direct")
    assert reply["state_before"] == reply["state_after"] and reply["error"] is None


@pytest.mark.parametrize("name", ["provider_500", "provider_refusal", "provider_malformed"])
def test_provider_error_no_target(runs, name):
    for variant in ("cli", "inline", "direct"):
        run, out = runs[(name, variant)], runs[(name, variant)]["out"]
        assert outcome(out) == (None, "bbox failed; see bbox.log") and run["calls"] == ["ground"]  # no retry
        assert (out / "bbox/failure.json").exists() and not (out / "bbox/result.json").exists()
        assert not [n for n in ("target.json", "geometry.json", "pipeline.json", "camera_ray.json") if (out / n).exists()]
        assert json.loads((out / "stages.json").read_text())[0]["returncode"] == 1
    assert runs[(name, "direct")]["error"].startswith("RuntimeError: bbox failed")


def test_query_fn_serves_the_answer_and_the_second_look(lab, runs):
    for name in ("cloud_mismatch", "cloud_match"):
        item, out = item_of(lab, name), lab.root / "runs" / (name + "_http")
        reply = direct(lab, item, out, mode="http")
        assert reply["error"] is None and reply["calls"] == ["ground", "verify"]
        assert len(reply["served_by_query_fn"]) == 2  # both reached the provider through query_fn, not through query_openai
        assert bench.differences(runs[(name, "cli")]["files"], bench.snapshot(out)) == []
    reply = direct(lab, item_of(lab, "provider_500"), lab.root / "runs" / "provider_500_http", mode="http")
    assert reply["error"].startswith("RuntimeError: bbox failed") and reply["calls"] == ["ground"]
    assert len(reply["served_by_query_fn"]) == 1 and "fake provider HTTP 500" in (lab.root / "runs/provider_500_http/bbox.log").read_text()


def test_query_fn_needs_no_key_the_default_does(lab):
    item = item_of(lab, "centre")
    out = lab.root / "runs" / "keyless_http"
    assert direct(lab, item, out, mode="http", unset_key=True)["error"] is None and (out / "target.json").exists()
    out = lab.root / "runs" / "keyless_default"
    reply = direct(lab, item, out, unset_key=True)
    assert reply["error"] == "ValueError: OPENAI_API_KEY is missing; no capture or motion started"
    assert not out.exists() and reply["calls"] == []  # nothing written, nothing sent


# ---------------------------------------------------------------- evidence that must still stop a target
def moved(lab, name, **changes):
    """A case like `name` with other fields; the fake provider answers it as `name`."""
    item = dict(item_of(lab, name), **changes)
    lab.provider.script[item["id"]] = lab.provider.script[name]
    return item


def good_run(lab, name, config):
    """A direct run of `name` with a bbox config whose calibration is a copy this test may change."""
    copy = lab.root / (config + "_calibration.npz")
    shutil.copy2(APP / "data/calibration/r1_camera.npz", copy)
    base = json.loads((lab.world.root / "bbox_plain.json").read_text())
    (lab.world.root / ("bbox_%s.json" % config)).write_text(json.dumps({**base, "calibration": str(copy)}))
    item = moved(lab, name, id=config, bbox=config)
    out = lab.root / config / "first"
    assert direct(lab, item, out)["error"] is None and (out / "target.json").exists()
    return item, out, copy


def replay(lab, item, bbox_run, out):
    """pipeline.py with --bbox-run: no capture, no provider; the saved bbox result is checked again."""
    command = lab.world.command(item, out, False)
    return subprocess.run(command + ["--bbox-run", str(bbox_run)], env=lab.world.env("replay#" + out.name, out.parent / (out.name + ".popen")),
                          capture_output=True, text=True, timeout=120)


def test_capture_sha_mismatch_rejected(lab):
    bad = lab.root / "bad_capture"
    shutil.copytree(item_of(lab, "centre")["dir"], bad)
    record = json.loads((bad / "capture.json").read_text())
    (bad / "capture.json").write_text(json.dumps({**record, "image_sha256": "0" * 64}))
    item = moved(lab, "centre", id="sha", dir=bad)
    for variant in ("cli", "inline", "direct"):
        out = lab.root / "sha" / variant
        run = direct(lab, item, out) if variant == "direct" else cli(lab, item, out, variant == "inline")
        assert outcome(out) == (None, "capture image SHA256 mismatch") and run["calls"] == [], variant
        assert not (out / "bbox").exists() and not (out / "target.json").exists()


def test_calibration_changed_rejected(lab):
    import numpy as np

    def change(path):
        arrays = dict(np.load(path, allow_pickle=False))
        arrays["dist_coeffs"] = arrays["dist_coeffs"] * 1.01
        np.savez(path, **arrays)
    item, first, copy = good_run(lab, "centre", "cal_after")
    change(copy)
    out = lab.root / "cal_after" / "replay"  # the command line, from a saved bbox run
    assert replay(lab, item, first / "bbox", out).returncode != 0
    assert outcome(out) == (None, "calibration changed since bbox run") and not (out / "target.json").exists()
    item, _, copy = good_run(lab, "centre", "cal_during")  # the call, when the file changes while the answer is awaited
    out = lab.root / "cal_during" / "second"
    reply = direct(lab, item, out, mode="tamper_calibration", calibration=str(copy))
    assert reply["error"] == "ValueError: calibration changed since bbox run" and reply["calls"] == ["ground"]
    assert outcome(out) == (None, "calibration changed since bbox run")
    assert not [n for n in ("target.json", "geometry.json", "calibration.npz", "camera_ray.json") if (out / n).exists()]


def test_bbox_id_mismatch_rejected(lab):
    item, first, _ = good_run(lab, "centre", "id_changed")
    forged = lab.root / "id_changed" / "forged_bbox"
    shutil.copytree(first / "bbox", forged)
    value = json.loads((forged / "result.json").read_text())
    (forged / "result.json").write_text(json.dumps({**value, "observation_id": "obs_forged"}))
    out = lab.root / "id_changed" / "replay"
    assert replay(lab, item, forged, out).returncode != 0
    assert outcome(out) == (None, "bbox observation ID mismatch") and not (out / "target.json").exists()
    out = lab.root / "id_changed" / "call"
    reply = direct(lab, item, out, mode="tamper_bbox_id")
    assert reply["error"] == "ValueError: bbox observation ID mismatch" and reply["calls"] == ["ground"]
    assert outcome(out) == (None, "bbox observation ID mismatch")
    assert not [n for n in ("target.json", "geometry.json", "camera_ray.json") if (out / n).exists()]


# ---------------------------------------------------------------- the bbox command line itself
def test_bbox_command_line_unchanged(lab):
    item, world = item_of(lab, "centre"), lab.world
    script, image = str(bench.P2 / "run.py"), str(item["dir"] / "frame.jpg")
    saved = lab.root / "saved_proposal.json"
    saved.write_text(json.dumps({"decision": "selected", "label": item["query"], "bbox": item["box"], "clarification": None, "candidates": []}))
    broken = lab.root / "broken_config.json"
    broken.write_text(json.dumps({"model": "m"}))

    def run(name, *more, key=True, query=item["query"]):
        out = lab.root / "p2cli" / name
        env = world.env("centre#p2_" + name, lab.root / "p2cli" / (name + ".popen"))
        env["OPENAI_API_KEY"] = "sk-offline" if key else ""
        (lab.root / "p2cli").mkdir(exist_ok=True)
        process = subprocess.run([world.python, script, "--image", image, "--query", query, "--output-dir", str(out), *more],
                                 env=env, capture_output=True, text=True, timeout=120)
        return process, out
    process, out = run("prepare", "--prepare-only", key=False)
    assert (process.returncode, process.stdout) == (0, "Prepared offline: %s\n" % out.resolve())
    assert json.loads((out / "result.json").read_text())["status"] == "prepared_only" and lab.provider.calls("centre#p2_prepare") == []
    process, out = run("replay", "--proposal-json", str(saved), key=False)
    assert process.returncode == 0 and json.loads(process.stdout)["decision"] == "selected" and lab.provider.calls("centre#p2_replay") == []
    assert json.loads((out / "result.json").read_text())["api"] == {"source": "offline_replay", "api_called": False}
    for name, more, kwargs, message in (("empty", (), {"query": " "}, "query is empty"),
                                        ("no_key", (), {"key": False}, "OPENAI_API_KEY is missing"),
                                        ("config", ("--config", str(broken)), {}, "incomplete config")):
        process, out = run(name, *more, **kwargs)
        assert process.returncode == 2 and "error: " + message in process.stderr and not out.exists(), name
    process, out = run("api")
    assert process.returncode == 0 and lab.provider.calls("centre#p2_api") == ["ground"]
    assert json.loads((out / "result.json").read_text())["api"]["api_called"] is True


# ---------------------------------------------------------------- the lab command
def test_the_bench_runs_and_agrees(tmp_path):
    ctx = SimpleNamespace(variants=list(bench.VARIANTS), pairs=4, seed=3, out=tmp_path, guard=None, min_gain_ms=-1e9, sim_start_ms=0,
                          provider_ms=0, keep=False)
    result = bench.run(ctx)
    checks = result["checks"]
    assert result["ok"] and not result["unequal"] and checks["pairs_equal"] == 4
    assert checks["bbox_processes_max"] == {"cli": 1, "inline": 0, "direct": 0} and checks["blocked_network_attempts"] == 0
    assert [r["n"] for r in result["table"]] == [4, 4, 4]
