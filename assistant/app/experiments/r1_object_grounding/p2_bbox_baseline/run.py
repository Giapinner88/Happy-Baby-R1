#!/usr/bin/env python3
"""Image + request -> OpenAI bbox proposal -> overlay + optional camera ray. No robot I/O."""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
from ai_modules.vision import openai_grounding as grounding
from ai_modules.vision import grounding_verify as verify


class UsageError(ValueError):
    """Input that the command line refuses with parser.error; raised before anything is written."""


def run_bbox(*,image,query,config,output_dir,query_fn=None,argv=None,model=None,calibration=None,prepare_only=False,proposal_json=None):
    """main() as a call: query_fn(request, timeout_s) replaces query_openai for the first answer and the second look,
    argv is what command.txt records. Nothing global changes. Returns what the command prints."""
    args=SimpleNamespace(image=Path(image),query=query,config=Path(config),model=model,output_dir=Path(output_dir),
                         calibration=Path(calibration) if calibration else None,prepare_only=prepare_only,
                         proposal_json=Path(proposal_json) if proposal_json else None)
    import cv2
    import numpy as np
    from PIL import Image, ImageDraw
    cfg=json.loads(args.config.read_text())
    if args.model:cfg['model']=args.model
    cal=args.calibration or (ROOT/cfg['calibration'] if cfg.get('calibration') else None)
    required={'model','reasoning_effort','image_detail','max_output_tokens','timeout_s'}
    if not required <= cfg.keys():raise UsageError('incomplete config')
    if cfg['image_detail'] not in ('auto','low','high') or cfg['timeout_s']<=0 or cfg['max_output_tokens']<=0:
        raise UsageError('invalid detail, timeout or token budget')
    max_edge=cfg.get('image_max_edge',0)
    quality=cfg.get('jpeg_quality',85)
    if type(max_edge) is not int or max_edge<0 or type(quality) is not int or not 50<=quality<=100:
        raise UsageError('invalid image_max_edge or jpeg_quality')
    if cfg.get('image_encoding','png') not in ('png','jpeg'):
        raise UsageError('invalid image_encoding')
    try:verify.validate_config(cfg.get('verification'))
    except ValueError as exc:raise UsageError(str(exc)) from None
    verifying=bool((cfg.get('verification') or {}).get('enabled'))
    if not args.query.strip():raise UsageError('query is empty')
    if not args.prepare_only and args.proposal_json is None and query_fn is None and not os.environ.get('OPENAI_API_KEY','').strip():
        raise UsageError('OPENAI_API_KEY is missing; use --prepare-only for offline preparation')
    source=args.image.read_bytes()
    if len(source)>20*1024*1024:raise UsageError('input exceeds this pilot limit of 20 MiB')
    with Image.open(args.image) as image:
        if image.getexif().get(274,1)!=1:
            raise UsageError('EXIF rotation present; prepare an explicitly oriented image first')
        image=image.convert('RGB');width,height=image.size
        if width*height>20_000_000:raise UsageError('input exceeds this pilot limit of 20 megapixels')
        png_path_image=image.copy()
    if cal:
        # Check geometry before any paid request. No 3D or base-frame transform is inferred.
        grounding.optical_ray([width/2,height/2],(width,height),cal)
    out=args.output_dir.resolve();out.mkdir(parents=True,exist_ok=False)
    def save(name,value):
        (out/name).write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')
    png_path_image.save(out/'frame.png',compress_level=1)  # the robot waits for these records
    # Keep the original pixels for calibration/overlays. A normalized bbox maps
    # back to this frame even when the API image is proportionally downscaled.
    api_image=png_path_image.copy()
    if max_edge and max(api_image.size)>max_edge:
        api_image.thumbnail((max_edge,max_edge),getattr(Image,'Resampling',Image).LANCZOS)
    encoding=cfg.get('image_encoding','png')
    api_path=out/('submitted.jpg' if encoding=='jpeg' else 'submitted.png')
    api_image.save(api_path,**({'quality':quality} if encoding=='jpeg' else {}))
    submitted=api_path.read_bytes();sha=hashlib.sha256(submitted).hexdigest()
    observation='obs_'+sha[:16]
    request=grounding.build_request(submitted,args.query,api_image.size,cfg)
    save('resolved_config.json',{**cfg,'calibration':str(cal.resolve()) if cal else None,
         'source_image':str(args.image.resolve()),'query':args.query,
         'mode':'prepare_only' if args.prepare_only else ('offline_replay' if args.proposal_json else 'openai_responses')})
    save('observation.json',{'observation_id':observation,'image_sha256':sha,
         'frame_sha256':hashlib.sha256((out/'frame.png').read_bytes()).hexdigest(),
         'submitted_image':api_path.name,'submitted_image_size_wh':list(api_image.size),
         'submitted_bytes':len(submitted),
         'source_sha256':hashlib.sha256(source).hexdigest(),'image_size_wh':[width,height],
         'image':'frame.png','loaded_at_utc':datetime.now(timezone.utc).isoformat(),
         'captured_at_utc':None,'head_state':None,'body_pose':None,
         'note':'Load time is not capture time; no temporal or robot-frame validity is claimed.'})
    (out/'prompt.txt').write_text(grounding.INSTRUCTIONS+'\n\n'+args.query+'\n')
    save('schema.json',grounding.SCHEMA)
    (out/'command.txt').write_text(shlex.join([sys.executable,*(sys.argv if argv is None else argv)])+'\n')
    sources=[Path(__file__),Path(grounding.__file__),args.config]+([Path(verify.__file__)] if verifying else [])
    snap=out/'source_snapshot';snap.mkdir()
    for i,path in enumerate(sources):shutil.copy2(path,snap/f'{i}_{path.name}')
    git_head=subprocess.run(['git','rev-parse','HEAD'],cwd=ROOT,text=True,capture_output=True)
    save('provenance.json',{'python':sys.version,'opencv':cv2.__version__,'numpy':np.__version__,
         'git_head':git_head.stdout.strip() if git_head.returncode==0 else None,
         'source_sha256':{str(p.resolve()):hashlib.sha256(p.read_bytes()).hexdigest() for p in sources},
         'calibration_sha256':hashlib.sha256(cal.read_bytes()).hexdigest() if cal else None})
    if args.prepare_only:
        save('result.json',{'status':'prepared_only','observation_id':observation,'motor_execution_enabled':False})
        return {'output_dir':str(out),'status':'prepared_only'}
    try:
        started=time.monotonic()
        if args.proposal_json:
            save('replayed_proposal.json',json.loads(args.proposal_json.read_text()))
            proposal=grounding.validate_proposal(json.loads(args.proposal_json.read_text()))
            api={'source':'offline_replay','api_called':False}
        else:
            response=(query_fn or grounding.query_openai)(request,cfg['timeout_s'])
            save('response.json',response)
            proposal=grounding.extract_proposal(response,args.query)
            api={'source':'openai_responses','api_called':True,'response_id':response.get('id'),
                 'returned_model':response.get('model'),'usage':response.get('usage'),
                 'request_duration_ms':round((time.monotonic()-started)*1000,3)}
        if verifying:
            # A saved proposal is checked on its pixels only: replaying it never reaches the network.
            vcfg={**cfg,'verification':{**cfg['verification'],'allow_cloud_on_doubt':False}} if args.proposal_json else cfg
            proposal,verification=verify.verify_selection(args.query,proposal,np.asarray(png_path_image)[:,:,::-1],vcfg,verifier=query_fn)
            save('verification.json',verification)
        target=None
        overlay=png_path_image.copy();draw=ImageDraw.Draw(overlay)
        if proposal['decision']=='selected':
            box=grounding.pixel_box(proposal['bbox'],width,height)
            target={'target_id':'target_'+hashlib.sha256((observation+'\n'+args.query).encode()).hexdigest()[:16],
                    'observation_id':observation,'label':proposal['label'],'bbox_normalized_1000':proposal['bbox'],
                    'bbox_pixels_xyxy':box['xyxy'],'center_uv':box['center_uv'],
                    'visual_localization_verified':False,'robot_position_m':None,
                    'camera_ray':grounding.optical_ray(box['center_uv'],(width,height),cal) if cal else None}
            draw.rectangle(box['xyxy'],outline='red',width=3)
            u,v=box['center_uv'];draw.ellipse((u-5,v-5,u+5,v+5),fill='yellow')
            # ASCII ID avoids font-dependent rendering of Vietnamese labels.
            draw.text((max(0,box['xyxy'][0]),max(0,box['xyxy'][1]-15)),target['target_id'],fill='red')
        elif proposal['decision']=='ask':
            for index,candidate in enumerate(proposal['candidates']):
                box=grounding.pixel_box(candidate['bbox'],width,height)
                draw.rectangle(box['xyxy'],outline='orange',width=3)
                draw.text((box['xyxy'][0],max(0,box['xyxy'][1]-15)),str(index+1),fill='orange')
        overlay.save(out/'annotated.png',compress_level=1)
        save('result.json',{'status':'proposal_only','decision':proposal['decision'],'proposal':proposal,
             'observation_id':observation,'target':target,'api':api,'motor_execution_enabled':False,
             'verification_required':'Inspect annotated.png; schema and calibration do not prove correct localization.'})
        return {'output_dir':str(out),'decision':proposal['decision'],'target':target}
    except Exception as exc:
        # Do not log request headers, environment or base64 image payloads.
        save('failure.json',{'status':'failed_no_target','error_type':type(exc).__name__,
             'message':str(exc).replace(os.environ.get('OPENAI_API_KEY','\0'),'[REDACTED]'),
             'motor_execution_enabled':False})
        raise


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image',type=Path,required=True)
    parser.add_argument('--query',required=True)
    parser.add_argument('--config',type=Path,default=Path(__file__).with_name('config.json'))
    parser.add_argument('--model',help='Override Responses model; Realtime model IDs do not use this endpoint')
    parser.add_argument('--calibration',type=Path)
    parser.add_argument('--output-dir',type=Path,required=True)
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument('--prepare-only',action='store_true',help='Validate/save input without calling API')
    mode.add_argument('--proposal-json',type=Path,help='Replay a saved proposal offline; does not call API')
    args=parser.parse_args()
    try:
        result=run_bbox(image=args.image,query=args.query,config=args.config,output_dir=args.output_dir,model=args.model,
                        calibration=args.calibration,prepare_only=args.prepare_only,proposal_json=args.proposal_json)
    except UsageError as exc:parser.error(str(exc))
    print(f"Prepared offline: {result['output_dir']}" if result.get('status')=='prepared_only' else json.dumps(result,ensure_ascii=False,indent=2))
    return 0


if __name__=='__main__':
    raise SystemExit(main())
