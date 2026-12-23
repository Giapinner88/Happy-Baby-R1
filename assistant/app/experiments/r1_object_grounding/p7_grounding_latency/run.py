#!/usr/bin/env python3
"""Rerun saved robot views through OpenAI grounding with faster settings; compare latency and boxes.

Read-only: no robot I/O, no motion. Every call is one paid Responses request. The reference is the box
recorded by the live run; 'baseline' reruns the production settings to show how much the model itself
varies. Center error is the angle between bbox-centre optical rays (camera calibration), which is what
pointing uses.
"""
import argparse
from datetime import datetime, timezone
import glob
import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import statistics
import sys
import time

HERE = Path(__file__).resolve().parent
APP = HERE.parents[2]
sys.path.insert(0, str(APP))
from ai_modules.vision import openai_grounding as grounding  # noqa: E402


def load_views(pattern, limit):
    views = []
    for path in sorted(glob.glob(pattern), reverse=True):
        view = Path(path)
        result, cfg = view / 'bbox/result.json', view / 'bbox/resolved_config.json'
        frame = view / 'capture/frame.jpg'
        if not (result.is_file() and cfg.is_file() and frame.is_file()):
            continue
        recorded = json.loads(result.read_text())
        if not recorded.get('api', {}).get('api_called'):
            continue
        views.append({'view': str(view), 'frame': str(frame), 'query': json.loads(cfg.read_text())['query'],
                      'frame_sha256': hashlib.sha256(frame.read_bytes()).hexdigest(),
                      'reference': recorded['proposal'],
                      'reference_ms': recorded['api'].get('request_duration_ms')})
        if len(views) >= limit:
            break
    return views


def submitted_bytes(frame, cfg):
    from PIL import Image
    with Image.open(frame) as image:
        image = image.convert('RGB')
        size = image.size
        edge = cfg.get('image_max_edge', 0)
        if edge and max(image.size) > edge:
            image.thumbnail((edge, edge), getattr(Image, 'Resampling', Image).LANCZOS)
        buffer = io.BytesIO()
        image.save(buffer, format='JPEG', quality=cfg.get('jpeg_quality', 85))
        return buffer.getvalue(), image.size, size


def center_deg(a, b, size, calibration):
    import numpy as np
    rays = [np.asarray(grounding.optical_ray(grounding.pixel_box(box, *size)['center_uv'], size, calibration)['unit_xyz'])
            for box in (a, b)]
    return float(np.degrees(np.arccos(np.clip(rays[0] @ rays[1], -1, 1))))


def iou(a, b):
    ax0, ay0, ax1, ay1 = (a[k] for k in ('x_min', 'y_min', 'x_max', 'y_max'))
    bx0, by0, bx1, by1 = (b[k] for k in ('x_min', 'y_min', 'x_max', 'y_max'))
    inter = max(0, min(ax1, bx1) - max(ax0, bx0)) * max(0, min(ay1, by1) - max(ay0, by0))
    union = (ax1 - ax0) * (ay1 - ay0) + (bx1 - bx0) * (by1 - by0) - inter
    return inter / union if union > 0 else 0.0


def pct(values, q):
    values = sorted(values)
    return values[min(len(values) - 1, int(round(q * (len(values) - 1))))] if values else None


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config', type=Path, default=HERE / 'config.json')
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--max-views', type=int)
    p.add_argument('--variants', help='Comma-separated subset of config variants')
    a = p.parse_args()
    if not os.environ.get('OPENAI_API_KEY', '').strip():
        p.error('OPENAI_API_KEY missing')
    cfg = json.loads(a.config.read_text())
    production = json.loads((a.config.parent / cfg['production_config']).read_text())
    calibration = APP / production['calibration']
    names = a.variants.split(',') if a.variants else list(cfg['variants'])
    variants = {n: {**production, **cfg['variants'][n]} for n in names}
    views = load_views(cfg['views_glob'], a.max_views or cfg['max_views'])
    if not views:
        p.error('no saved views with an API result')
    out = a.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    (out / 'resolved_config.json').write_text(json.dumps(
        {'config': cfg, 'variants': variants, 'views': views, 'started_utc': datetime.now(timezone.utc).isoformat()},
        ensure_ascii=False, indent=2) + '\n')
    (out / 'command.txt').write_text(shlex.join([sys.executable, *sys.argv]) + '\n')
    rows = []
    with (out / 'calls.jsonl').open('w') as log:
        for repeat in range(cfg['repeats']):
            for i, view in enumerate(views):
                # Rotate variant order per view so drift in API latency does not favour one variant.
                order = names[i % len(names):] + names[:i % len(names)]
                for name in order:
                    v = variants[name]
                    image, sent_wh, full_wh = submitted_bytes(view['frame'], v)
                    request = grounding.build_request(image, view['query'], sent_wh, v)
                    row = {'variant': name, 'repeat': repeat, 'view': view['view'], 'query': view['query'],
                           'sent_wh': list(sent_wh), 'sent_bytes': len(image)}
                    began = time.monotonic()
                    try:
                        response = grounding.query_openai(request, v['timeout_s'])
                        row['ms'] = round((time.monotonic() - began) * 1000, 1)
                        proposal = grounding.extract_proposal(response)
                        row.update(decision=proposal['decision'], bbox=proposal.get('bbox'),
                                   usage=response.get('usage'))
                    except Exception as exc:
                        row.update(ms=round((time.monotonic() - began) * 1000, 1), error=type(exc).__name__ + ': ' + str(exc)[:300])
                        rows.append(row); log.write(json.dumps(row, ensure_ascii=False) + '\n'); log.flush()
                        print(name, 'ERROR', row['error'], flush=True)
                        continue
                    ref = view['reference']
                    row['reference_decision'] = ref['decision']
                    row['decision_match'] = proposal['decision'] == ref['decision']
                    if proposal['decision'] == ref['decision'] == 'selected':
                        row['iou'] = round(iou(proposal['bbox'], ref['bbox']), 3)
                        row['center_error_deg'] = round(center_deg(proposal['bbox'], ref['bbox'], full_wh, calibration), 2)
                    rows.append(row)
                    log.write(json.dumps(row, ensure_ascii=False) + '\n'); log.flush()
                    print('%-15s %6.0f ms %-10s ref=%-10s iou=%s err=%s deg  %s' % (
                        name, row['ms'], row['decision'], ref['decision'], row.get('iou'), row.get('center_error_deg'),
                        Path(view['view']).parent.name[-14:] + '/' + Path(view['view']).name), flush=True)
    summary = {}
    for name in names:
        ok = [r for r in rows if r['variant'] == name and 'error' not in r]
        errors = [r['error'] for r in rows if r['variant'] == name and 'error' in r]
        ms = [r['ms'] for r in ok]
        centres = [r['center_error_deg'] for r in ok if 'center_error_deg' in r]
        summary[name] = {
            'calls': len(ok) + len(errors), 'errors': len(errors), 'error_examples': errors[:2],
            'median_ms': statistics.median(ms) if ms else None, 'p90_ms': pct(ms, .9),
            'decision_agreement': round(sum(r['decision_match'] for r in ok) / len(ok), 3) if ok else None,
            'compared_boxes': len(centres),
            'median_center_error_deg': statistics.median(centres) if centres else None,
            'p90_center_error_deg': pct(centres, .9),
            'median_iou': statistics.median([r['iou'] for r in ok if 'iou' in r]) if centres else None,
            'mean_input_tokens': round(statistics.mean(r['usage']['input_tokens'] for r in ok if r.get('usage')), 1) if ok else None}
        s, acc = summary[name], cfg['accept']
        s['meets_accept'] = bool(ok and not errors and s['decision_agreement'] >= acc['min_decision_agreement']
                                 and (not centres or (s['median_center_error_deg'] <= acc['max_median_center_error_deg']
                                                      and s['p90_center_error_deg'] <= acc['max_p90_center_error_deg'])))
    (out / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
