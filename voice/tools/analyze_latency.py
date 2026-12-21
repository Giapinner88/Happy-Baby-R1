#!/usr/bin/env python3
"""Summarize VOICE_LATENCY journal lines for a matched chat/gesture trial."""

from __future__ import annotations

import argparse
import json
import re
import statistics
from pathlib import Path


LINE = re.compile(
    r"VOICE_LATENCY turn=(?P<turn>\d+) kind=(?P<kind>\w+) "
    r"metric=(?P<metric>\w+) ms=(?P<ms>[0-9.]+)"
)
TURN_START = re.compile(r"VOICE_LATENCY turn=(?P<turn>\d+) event=turn_stopped")
FIRST_AUDIO = "turn_to_first_audio_ms"


def summarize(values: list[float]) -> dict[str, float | int]:
    ordered = sorted(values)
    return {
        "count": len(ordered),
        "median_ms": round(statistics.median(ordered), 1),
        # Nearest rank, 1-based: ceil(0.95 * n), in integers to avoid float drift.
        "p95_ms": round(ordered[(95 * len(ordered) + 99) // 100 - 1], 1),
        "min_ms": round(ordered[0], 1),
        "max_ms": round(ordered[-1], 1),
    }


def analyze(lines, *, minimum: int) -> dict:
    """Group first-audio latency by kind and account for turns that never spoke.

    Turn numbers restart at 1 with every voice session, so a start line that does
    not advance the number opens a new session instead of extending the old turn.
    """
    groups: dict[str, list[float]] = {"chat": [], "gesture": [], "camera": []}
    session, last_turn = 0, None
    started: set[tuple[int, int]] = set()
    spoken: set[tuple[int, int]] = set()
    duplicates = 0
    for line in lines:
        start = TURN_START.search(line)
        if start:
            number = int(start.group("turn"))
            if last_turn is None or number <= last_turn:
                session += 1
            last_turn = number
            started.add((session, number))
            continue
        match = LINE.search(line)
        if not match or match.group("metric") != FIRST_AUDIO:
            continue
        key = (session, int(match.group("turn")))
        if key in spoken:
            duplicates += 1
            continue
        spoken.add(key)
        if match.group("kind") in groups:
            groups[match.group("kind")].append(float(match.group("ms")))

    turns = started | spoken
    result: dict = {kind: summarize(values) for kind, values in groups.items() if values}
    result["turns"] = {
        "sessions": len({key[0] for key in turns}),
        "turns": len(turns),
        "with_audio": len(spoken),
        "missing_audio": len(turns - spoken),
        "duplicates": duplicates,
    }
    result["protocol"] = {
        "required_chat": minimum,
        "required_gesture": minimum,
        "complete": len(groups["chat"]) >= minimum and len(groups["gesture"]) >= minimum,
    }
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("log", type=Path, help="journalctl output containing VOICE_LATENCY")
    parser.add_argument("--minimum", type=int, default=20)
    args = parser.parse_args()

    text = args.log.read_text(encoding="utf-8", errors="replace")
    result = analyze(text.splitlines(), minimum=args.minimum)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["protocol"]["complete"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
