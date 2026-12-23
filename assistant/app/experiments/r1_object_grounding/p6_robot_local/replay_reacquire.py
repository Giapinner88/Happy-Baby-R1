#!/usr/bin/env python3
"""Offline check of tracker re-acquisition on saved approach rounds (no robot, no GPU).

For each run directory (runs/approach/<task>/ with seed.jpg, grounding.json, tracker_lost/*.jpg) it builds the
FeatureTarget from the seed image and grounding box, then runs FeatureTarget.search on every saved lost frame with
the SEED box as the last verified box (harder than the robot, where the box is the last tracked one).
Optional --red-gt scores each result against the largest saturated-red blob (valid only for red objects such as
the fire extinguisher). Writes a JSON report.

    python3 replay_reacquire.py --config ../../../../config/approach.json --profile B \
        --runs <run_dir> [<run_dir> ...] --red-gt --output report.json
"""
import argparse
import json
from pathlib import Path
import sys

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ai_modules.vision.feature_target import FeatureTarget  # noqa: E402
from ai_modules.vision.openai_grounding import pixel_box  # noqa: E402
import runtime  # noqa: E402


def red_box(image):
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    mask = (((hsv[..., 0] < 8) | (hsv[..., 0] > 170)) & (hsv[..., 1] > 120) & (hsv[..., 2] > 50)).astype(np.uint8)
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    if count < 2:
        return None
    x, y, w, h, _ = stats[1 + int(np.argmax(stats[1:, 4]))]
    return [int(x), int(y), int(x + w), int(y + h)]


def iou(a, b):
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]));iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    return inter / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--profile', default='B')
    parser.add_argument('--runs', type=Path, nargs='+', required=True)
    parser.add_argument('--red-gt', action='store_true')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    config = runtime.apply_profile(dict(json.loads(args.config.read_text()), approach_profile=args.profile))
    tracker_config = dict(config['tracker'])
    frames = []
    for run in args.runs:
        seed = cv2.imread(str(run / 'seed.jpg'))
        height, width = seed.shape[:2]
        box = [int(round(v)) for v in pixel_box(json.loads((run / 'grounding.json').read_text())['bbox'], width, height)['xyxy']]
        target = FeatureTarget(tracker_config, seed, box)
        for path in sorted((run / 'tracker_lost').glob('*.jpg')):
            image = cv2.imread(str(path))
            target.box = tuple(box)
            found = target.search(image)
            row = {'run': run.name, 'frame': path.name, 'best_score': target.last_search,
                   'accepted': found is not None, 'box': None if found is None else list(map(int, found[0])),
                   'score': None if found is None else found[1], 'margin': None if found is None else found[2]}
            if args.red_gt:
                truth = red_box(image)
                row['red_box'] = truth
                row['correct'] = None if found is None or truth is None else iou(found[0], truth) > 0.3
            frames.append(row)
    accepted = [r for r in frames if r['accepted']]
    summary = {'frames': len(frames), 'accepted': len(accepted)}
    if args.red_gt:
        summary.update(accepted_correct=sum(bool(r['correct']) for r in accepted),
                       accepted_wrong=sum(r['correct'] is False for r in accepted))
    report = {'profile': args.profile, 'tracker_config': tracker_config, 'summary': summary, 'frames': frames,
              'command': ' '.join(sys.argv)}
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(summary))


if __name__ == '__main__':
    main()
