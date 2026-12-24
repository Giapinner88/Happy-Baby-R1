#!/usr/bin/env python3
"""Route and stage times of every spoken order: python turn_report.py LOG [RUNS_DIR]."""
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ICT = timezone(timedelta(hours=7))  # the voice log writes local time
NA = "chưa có mốc"
LINE = re.compile(r"(20\d\d-\d\d-\d\d \d\d:\d\d:\d\d\.\d+) \| \w+ +\| (\S+) - (.*)")
ROUTES = {"inspect_camera": "nhìn camera", "find_and_point": "tìm rồi chỉ", "approach_object": "tìm rồi đi tới",
          "perform_gesture": "cử chỉ", "cancel_task": "dừng việc", "task_status": "hỏi tiến độ"}
SEARCHES = ("find_and_point", "approach_object")
MARKS = {"image_attached": "gắn ảnh vào hội thoại", "followup_requested": "xin model trả lời theo ảnh",
         "first_model_text": "chữ đầu của model", "first_tts_text_sent": "gửi chữ sang giọng đọc",
         "turn_to_first_audio_ms": "tiếng đầu tiên ra loa"}


def parse(lines):
    """Return (turns, transcripts as (stamp, role, text))."""
    turns, said, calls = [], [], {}
    cur = kb = carried = None  # kb: prepared during a silence that has not ended yet
    for raw in lines:
        m = LINE.search(raw)
        if not m:
            continue
        t = datetime.strptime(m[1], "%Y-%m-%d %H:%M:%S.%f").replace(tzinfo=ICT).timestamp()
        s = m[3]
        if x := re.match(r"Turn ended after ([\d.]+)s of silence", s):
            silence = float(x[1])
            cur = dict(end=t, spoke=t - silence, silence=silence, marks=[], kb=kb, tool=None, refused=None,
                       number=None, result=None, merged=carried, start=carried["start"] if carried else t,
                       state=None)
            turns.append(cur)
            kb = carried = None
        elif x := re.match(r"Transcript: \[([^\]]+)\] (user|assistant): ?(.*)", s):
            if x[3].strip():
                said.append((datetime.fromisoformat(x[1]).timestamp(), x[2], x[3].strip()))
        elif x := re.match(r"KB002 (answers|hands over) after (\d+)ms: (.*)", s):
            found = dict(at=t, seconds=int(x[2]) / 1000, answers=x[1] == "answers", why=x[3])
            if cur and not cur["kb"] and t - found["seconds"] <= cur["end"]:
                cur["kb"] = found
            else:
                kb = found
        elif s.startswith("The person went on"):
            kb = None
            if cur and s.endswith("confirmed=True"):
                cur["state"], carried, cur = "withdrawn", cur, None
        elif x := re.search(r"Calling function \[(\w+):([\w-]+)\]", s):
            if cur and not cur["tool"]:
                cur["tool"] = dict(name=x[1], at=t, id=x[2], query=None)
                if q := re.search(r"'query': (['\"])(.*?)\1", s):
                    cur["tool"]["query"] = q[2]
                calls[x[2]] = cur
        elif x := re.search(r"Sending tool result .*tool_call_id=([\w-]+)", s):
            if x[1] in calls:
                calls[x[1]]["result"] = t
        elif x := re.match(r"(?:Camera tool refused: (.*)|Tool call \S+ refused: (.*))", s):
            if cur:
                cur["refused"] = x[1] or x[2]
        elif x := re.match(r"VOICE_LATENCY turn=(\d+) event=turn_stopped", s):
            if cur and cur["number"] is None:
                cur["number"] = x[1]
        elif x := re.match(r"VOICE_LATENCY turn=(\d+) kind=\w+ metric=(\w+) ms=", s):
            if cur and cur["number"] == x[1] and x[2] in MARKS:
                cur["marks"].append((t, x[2]))
        elif cur and s.startswith("Asking again before a tool"):
            cur["marks"].append((t, "asked_again"))
        elif cur and s.startswith("ElevenLabs is out"):
            cur["marks"].append((t, "fallback_voice"))
        elif cur and s.startswith("Nothing was said"):
            cur["state"] = "empty"

    groups = [c for c in turns if c["state"] != "withdrawn" or c is carried]
    for i, c in enumerate(groups):
        after = groups[i + 1]["start"] - 1.5 if i + 1 < len(groups) else float("inf")
        inside = [(at, role, text) for at, role, text in said if c["start"] - 1.5 <= at < after]
        c["user"] = " ".join(text for _, role, text in sorted(inside) if role == "user")
        c["bot"] = next((text for at, role, text in sorted(inside) if role == "assistant" and at >= c["end"] - 0.3), "")
        c["audio"] = next((at for at, name in c["marks"] if name == "turn_to_first_audio_ms"), None)
        c["answer"] = None
        if c["result"]:
            later = sorted((at, text) for at, role, text in said if role == "assistant" and at >= c["result"] - 0.3)
            if later and later[0][0] < after:
                c["answer"] = later[0]
    return groups, said


def route(c):
    kb, tool = c["kb"], c["tool"]
    if c["state"] == "withdrawn":
        return "câu bị rút lại (bạn nói tiếp)"
    if c["state"] == "empty":
        return "không có lời nói"
    if tool:
        name = "Realtime → " + ROUTES.get(tool["name"], tool["name"])
        return name + (f" (bị từ chối: {c['refused']})" if c["refused"] else "")
    if kb and kb["answers"]:
        return f"KB002 trả lời ({kb['why']})"
    return "Realtime trả lời" + (f" (KB002 chuyển sang: {kb['why']})" if kb else "")


def span(a, b):
    return NA if a is None or b is None else f"{b - a:.2f}"


def is_search(c):
    return bool(c["tool"] and c["tool"]["name"] in SEARCHES and not c["refused"])


def cell(text):
    return str(text).replace("|", "/").replace("\n", " ")


def table(head, rows):
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)] + \
           ["| " + " | ".join(cell(v) for v in row) + " |" for row in rows]


def turn_section(n, c):
    end = c["end"]
    out = ["", f"## Lệnh {n}: {datetime.fromtimestamp(c['spoke'], ICT):%H:%M:%S} \"{cell(c['user'] or NA)}\"",
           "", f"Luồng: **{route(c)}**"]
    if c["merged"]:
        out.append(f"Gộp với câu trước: máy đã chốt lượt lúc "
                   f"{datetime.fromtimestamp(c['merged']['end'], ICT):%H:%M:%S} rồi rút lại vì bạn nói tiếp.")
    steps = [(at, MARKS.get(name) or {"asked_again": "hỏi lại Realtime trước khi chạy công cụ",
                                      "fallback_voice": "chuyển sang giọng dự phòng"}[name], name)
             for at, name in c["marks"]]
    if c["tool"]:
        steps.append((c["tool"]["at"], "gọi công cụ " + c["tool"]["name"], "tool"))
    kb = c["kb"]
    rows = [["chờ im lặng", f"{c['silence']:.2f}", f"{c['silence']:.2f}"]]
    if kb and kb["at"] - kb["seconds"] < end:
        rows.append(["chuẩn bị trong lúc chờ: KB002 (không cộng)", f"{kb['seconds']:.2f}", ""])
    if kb and kb["at"] > end:
        steps.append((kb["at"], "KB002 xong", "kb"))
    last = end
    cutoff = c["audio"] if c["audio"] is not None else float("inf")
    for at, label, _ in sorted(s for s in steps if s[0] <= cutoff):
        rows.append([label, span(last, at), span(c["spoke"], at)])
        last = at
    have = {name for _, name in c["marks"]}
    for name in ("first_model_text", "first_tts_text_sent", "turn_to_first_audio_ms"):
        if name not in have:
            rows.append([MARKS[name], NA, NA])
    out += [""] + table(["Chặng", "Mất (s)", "Từ lúc ngừng nói (s)"], rows)
    out += ["", f"Tới tiếng đầu tiên: **{span(c['spoke'], c['audio'])}**" + (" s" if c["audio"] else "")]
    if c["tool"] and c["tool"]["at"] > cutoff:
        out.append(f"Công cụ {c['tool']['name']} chỉ được gọi sau tiếng đầu, "
                   f"lúc {span(c['spoke'], c['tool']['at'])} s từ lúc ngừng nói.")
    if is_search(c):
        tool, answer = c["tool"], c["answer"] and c["answer"][0]
        out += ["", "Sau khi gọi công cụ:", ""] + table(["Chặng", "Mất (s)", "Từ lúc ngừng nói (s)"], [
            ["công cụ chạy (tìm vật)", span(tool["at"], c["result"]), span(c["spoke"], c["result"])],
            ["soạn câu kết quả (chữ đầu)", span(c["result"], answer), span(c["spoke"], answer)],
            ["phát tiếng câu kết quả", NA, NA]])
        out += ["", f"Tới kết quả (lúc câu kết quả bắt đầu): **{span(c['spoke'], answer)}**" + (" s" if answer else "")]
        if c["answer"]:
            out.append(f"Kết quả: {cell(c['answer'][1][:120])}")
    if c["bot"]:
        out += ["", f"Robot nói đầu tiên: {cell(c['bot'][:120])}"]
    return out


def load(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def read_runs(root):
    runs = []
    for events in Path(root).rglob("events.jsonl"):
        folder = events.parent
        stamp = re.match(r"(\d{8}T\d{6})(\d*)Z", folder.name)
        if not stamp:
            continue
        at = datetime.strptime(stamp[1], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc).timestamp() \
            + float("0." + (stamp[2] or "0"))
        rows = []
        for line in events.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass  # a run still being written
        result = load(folder / "result.json")
        query = load(folder / "resolved_config.json").get("query") or result.get("query")
        runs.append(dict(at=at, folder=folder, events=rows, result=result, query=query))
    return sorted(runs, key=lambda r: r["at"])


def views(run):
    """One dict of event times per view; a view ends at its OBSERVATION."""
    found, view, last = [], {}, 0.0
    for e in run["events"]:
        state, t = e.get("state"), e.get("time_s")
        if state == "SCAN_VIEW":
            view = {"from": t, "scan": e}
        elif state == "BODY_TURN_COMMAND":
            view["command"] = t
        elif state == "SETTLE_SAMPLE":
            view.setdefault("settle", t)
        elif state == "BODY_TURN_RESULT":
            view["turned"] = t
        elif state == "CAPTURED_VIEW":
            view["captured"], view["pose"] = t, e
        elif state == "OBSERVATION":
            view["seen"], view["observation"] = t, e.get("observation", {})
            view.setdefault("from", last)
            found.append(view)
            view, last = {}, t
    if "command" in view or "captured" in view:  # stopped half way
        view.setdefault("from", last)
        found.append(view)
    return found


def view_row(n, v, saved):
    o = v.get("observation", {})
    o = {**saved.get(o.get("image_sha256"), {}), **o}
    command, settle, turned = v.get("command"), v.get("settle"), v.get("turned")
    captured, seen = v.get("captured"), v.get("seen")
    if command is None:  # no body turn: the log cannot separate settling from the capture
        turning, settling = "không quay", NA
        capture = span(v.get("from"), captured) + (" (gồm ổn định)" if captured is not None else "")
    else:
        turning, settling, capture = span(command, settle), span(settle, turned), span(turned, captured)
    model = "YOLO" if o.get("target_class") else "Qwen"  # class_supported is always true in a view without candidates
    detect = f"{model} {o['detector_ms'] / 1000:.2f}" if "detector_ms" in o else NA
    if o.get("verifier_status") == "skipped":
        confirm = "bỏ qua"
    else:
        confirm = f"{o['verifier_ms'] / 1000:.2f}" if o.get("verifier_ms") else "không gọi" if "verifier_ms" in o else NA
    why = ""
    if o and o.get("decision") != "selected":
        parts = [o.get(k) for k in ("gate_status", "verifier_status", "verifier_skipped_reason",
                                    "fallback_reason", "reason")]
        why = ", ".join(str(p) for p in parts if p)
        if "candidate_count" in o:
            why += f", {o['candidate_count']} ứng viên"
    pose = v.get("pose") or v.get("scan") or {}
    name = f"{n} (đầu {pose['head_yaw_deg']:g}°)" if pose.get("head_yaw_deg") is not None else str(n)
    return [name, turning, settling, capture, detect, confirm, span(captured, seen),
            o.get("decision", NA), why]


def run_section(run):
    saved = {}
    for path in run["folder"].glob("view_*/front_gate.json"):
        data = load(path)
        saved[data.get("image_id")] = data
    found = views(run)
    total = max((e.get("time_s", 0) for e in run["events"]), default=None)
    out = ["", f"Lượt tìm `{run['folder'].name}`, vật \"{cell(run['query'] or NA)}\": "
           f"{run['result'].get('status', NA)}, tổng {span(0, total)} s.", ""]
    if not found:
        return out + ["Chưa có góc nhìn nào."]
    return out + table(["Góc", "Quay", "Ổn định", "Chụp", "Cả ảnh (s)", "Qwen xác nhận (s)",
                        "Chụp đến kết luận", "Quyết định", "Lý do loại"],
                       [view_row(n, v, saved) for n, v in enumerate(found, 1)])


def report(lines, runs_dir=None):
    turns, _ = parse(lines)
    runs = read_runs(runs_dir) if runs_dir else []
    rows = []
    for n, c in enumerate(turns, 1):
        rows.append([n, f"{datetime.fromtimestamp(c['spoke'], ICT):%H:%M:%S}", c["user"] or NA, route(c),
                     f"{c['silence']:.2f}", span(c["spoke"], c["audio"]),
                     span(c["spoke"], c["answer"] and c["answer"][0]) if is_search(c) else ""])
    out = ["# Thời gian từng lệnh (giây)", ""] + table(
        ["#", "Giờ", "Bạn nói", "Luồng", "Chờ im lặng", "Tới tiếng đầu", "Tới kết quả"], rows)
    for n, c in enumerate(turns, 1):
        out += turn_section(n, c)
        if runs_dir and is_search(c):
            tool = c["tool"]
            mine = [r for r in runs if tool["at"] - 5 <= r["at"] <= (c["result"] or tool["at"] + 90) + 5
                    and r["query"] in (None, tool["query"])]
            for run in mine:
                out += run_section(run)
            if not mine:
                out += ["", "Không thấy lượt tìm khớp trong thư mục runs."]
    return "\n".join(out) + "\n"


def main(argv):
    if not 1 <= len(argv) <= 2:
        sys.exit("usage: python turn_report.py LOG [RUNS_DIR]")
    with open(argv[0], encoding="utf-8", errors="replace") as log:
        text = report(log, argv[1] if len(argv) == 2 else None)
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdout.write(text)


if __name__ == "__main__":
    main(sys.argv[1:])
