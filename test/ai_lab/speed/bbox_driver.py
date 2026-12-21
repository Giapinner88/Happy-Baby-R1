"""Warm process of the S4b lab: one JSON job per stdin line, one "@@" + JSON answer per stdout line.

A job is {"case", "mode", "args": run_captured_view's keyword arguments, "calibration"?}. Modes: default (query_fn None, the
real query_openai), http (a query_fn that posts to the fake provider itself), tamper_calibration (the answer arrives after
the calibration file changed), tamper_bbox_id (the bbox result is edited after the bbox stage). Run it with an interpreter
that has cv2, with the lab's sitecustomize on PYTHONPATH.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "assistant" / "app"
sys.path[:0] = [str(APP / "experiments" / "r1_target_control"), str(APP)]
import view_core  # noqa: E402


SERVED = []


def fake_http(request, timeout_s):
    SERVED.append(request["instructions"][:12])
    req = urllib.request.Request(os.environ["HB_FAKE_OPENAI"] + "/v1/responses", data=json.dumps(request).encode(),
                                 headers={"Content-Type": "application/json", "X-Hb-Case": os.environ["HB_CASE"]}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raise RuntimeError("fake provider HTTP %d" % exc.code) from None


def changing_calibration(path):
    def query(request, timeout_s):
        import numpy as np
        response = view_core.grounding.query_openai(request, timeout_s)
        arrays = dict(np.load(path, allow_pickle=False))
        arrays["dist_coeffs"] = arrays["dist_coeffs"] * 1.01
        np.savez(path, **arrays)
        return response
    return query


def run(job):
    arguments, mode = job["args"], job["mode"]
    if job.get("unset_key"):
        os.environ.pop("OPENAI_API_KEY", None)
    if mode == "http":
        return view_core.run_captured_view(**arguments, query_fn=fake_http)
    if mode == "tamper_calibration":
        return view_core.run_captured_view(**arguments, query_fn=changing_calibration(job["calibration"]))
    if mode == "tamper_bbox_id":
        real = view_core.run_bbox

        def forged(**kwargs):
            summary = real(**kwargs)
            path = Path(kwargs["output_dir"]) / "result.json"
            value = json.loads(path.read_text())
            value["observation_id"] = "obs_forged"
            path.write_text(json.dumps(value))
            return summary
        view_core.run_bbox = forged
        try:
            return view_core.run_captured_view(**arguments)
        finally:
            view_core.run_bbox = real
    return view_core.run_captured_view(**arguments)


def process_state():
    return {"argv": list(sys.argv), "cwd": os.getcwd(), "path": list(sys.path)}


def main():
    for line in sys.stdin:
        job = json.loads(line)
        os.environ["HB_CASE"] = job["case"]
        before, started = process_state(), time.monotonic()
        try:
            result, error = run(job), None
        except BaseException as exc:
            result, error = None, "%s: %s" % (type(exc).__name__, exc)
        os.environ["OPENAI_API_KEY"] = "sk-offline"
        served, SERVED[:] = list(SERVED), []
        print("@@" + json.dumps({"case": job["case"], "result": result, "error": error, "ms": (time.monotonic() - started) * 1000,
                                 "state_before": before, "state_after": process_state(), "served_by_query_fn": served}), flush=True)


if __name__ == "__main__":
    main()
