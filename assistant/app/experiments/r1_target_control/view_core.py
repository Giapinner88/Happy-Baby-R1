"""Capture -> bbox -> geometry -> target of pipeline.py as calls, for a process that stays up.

No robot, no SSH, no motion. Nothing here changes sys.argv, the working directory or sys.path: the caller has this folder
and assistant/app on sys.path, as pipeline.py has them.
"""
from datetime import datetime,timezone
import functools
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import sys
import traceback

from ai_modules.vision import openai_grounding as grounding
from control import runtime_info,limits,validate_target
from vision_geometry import combined_target,validate_config,camera_pose
from point_depth import floor_range,range_of_thing,thing_range

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
CAPTURE_SCRIPT=ROOT/'experiments/r1_object_grounding/p2_bbox_baseline/p2_look_at_dryrun/capture_observation.py'
BBOX_SCRIPT=ROOT/'experiments/r1_object_grounding/p2_bbox_baseline/run.py'
DEFAULT_ROBOT_RUNTIME_ROOT='/home/unitree/HB'
DEFAULT_INTERFACE='eth10'


def save(path,value):path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')


def verify_capture(directory):
    capture=json.loads((directory/'capture.json').read_text())
    image=directory/'frame.jpg'
    if hashlib.sha256(image.read_bytes()).hexdigest()!=capture['image_sha256']:
        raise ValueError('capture image SHA256 mismatch')
    return capture,image


def read_bbox(directory,capture):
    result=json.loads((directory/'result.json').read_text())
    observation=json.loads((directory/'observation.json').read_text())
    if result['observation_id']!=observation['observation_id']:
        raise ValueError('bbox observation ID mismatch')
    if observation['source_sha256']!=capture['image_sha256']:
        raise ValueError('bbox and capture refer to different source images')
    submitted=observation.get('submitted_image','frame.png')
    if submitted not in ('frame.png','submitted.jpg','submitted.png'):
        raise ValueError('invalid submitted image path')
    if hashlib.sha256((directory/submitted).read_bytes()).hexdigest()!=observation['image_sha256']:
        raise ValueError('submitted image SHA256 mismatch')
    if hashlib.sha256((directory/'frame.png').read_bytes()).hexdigest()!=observation.get('frame_sha256',observation['image_sha256']):
        raise ValueError('geometry frame SHA256 mismatch')
    proposal=grounding.validate_proposal(result['proposal'])
    if proposal['decision']!=result['decision']:raise ValueError('bbox decision mismatch')
    if proposal['decision']=='selected':
        if not result.get('target') or result['target']['observation_id']!=observation['observation_id']:
            raise ValueError('selected target missing/mismatched observation')
        if result['target']['bbox_normalized_1000']!=proposal['bbox']:
            raise ValueError('target bbox differs from proposal')
    return result,observation,proposal


@functools.lru_cache(maxsize=None)
def bbox_module():
    spec=importlib.util.spec_from_file_location('r1_p2_bbox_run',BBOX_SCRIPT)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def run_bbox(*,image,query,config,output_dir,query_fn=None,argv=None,**options):
    """p2_bbox_baseline/run.py in this process. query_fn(request, timeout_s) defaults to grounding.query_openai."""
    return bbox_module().run_bbox(image=image,query=query,config=config,output_dir=output_dir,query_fn=query_fn,argv=argv,**options)


def load_setup(control_config,vision_config,runtime_root,assumed_range_m=None):
    control=json.loads(control_config.read_text());vision=json.loads(vision_config.read_text())
    if assumed_range_m is not None:vision['assumed_range_m']=assumed_range_m
    validate_config(vision)
    info=runtime_info(runtime_root,control)
    camera_pose(info['urdf'],[0.,0.],vision)
    return control,vision,info


def write_run_files(out,*,control,vision,info,control_config,vision_config,bbox_config,runtime_root,mode,query,api_called,
                    execute_requested,interface,robot,robot_runtime_root,argv):
    save(out/'resolved_config.json',{'control':control,'vision':vision,'runtime_root':str(runtime_root.resolve()),
         'bbox_config':json.loads(bbox_config.read_text()),'mode':mode,
         'api_called':api_called,'execute_requested':execute_requested,'query':query,
         'interface':interface,'robot':robot,'robot_runtime_root':robot_runtime_root})
    save(out/'runtime_reference.json',info)
    (out/'command.txt').write_text(shlex.join([sys.executable,*argv])+'\n')
    files=[HERE/'pipeline.py',HERE/'control.py',HERE/'vision_geometry.py',HERE/'point_depth.py',HERE/'run.py',HERE/'state.py',
           Path(grounding.__file__),CAPTURE_SCRIPT,BBOX_SCRIPT,control_config,vision_config,bbox_config,Path(__file__)]
    snap=out/'source_snapshot';snap.mkdir()
    for i,src in enumerate(files):shutil.copy2(src,snap/f'{i:02d}_{src.name}')
    save(out/'source_sha256.json',{str(src.resolve()):hashlib.sha256(src.read_bytes()).hexdigest() for src in files})


def copy_capture(out,source):
    target=out/'capture';target.mkdir()
    verify_capture(source)
    for name in ['frame.jpg','capture.json']:shutil.copy2(source/name,target/name)


def check_capture(directory,control,info):
    capture,image=verify_capture(directory)
    captured_q=capture['state_near_rpc_midpoint_proxy']['q_rad']
    validate_target({name:captured_q[name] for name in ['head_pitch_joint','head_yaw_joint']},limits(info['urdf'],control))
    return capture,image


def inline_bbox(out,stages,*,image,query,bbox_config,bbox_dir,query_fn=None):
    """The bbox stage as a call: files, bbox.log and a short failure message. The provider timeout_s bounds it."""
    argv=[str(BBOX_SCRIPT),'--image',str(image),'--query',query,'--config',str(bbox_config),'--output-dir',str(bbox_dir)]
    record={'stage':'bbox','command':'inline '+shlex.join(argv),'returncode':None}
    stages.append(record);save(out/'stages.json',stages)
    try:summary=run_bbox(image=image,query=query,config=bbox_config,output_dir=bbox_dir,query_fn=query_fn,argv=argv)
    except Exception as exc:
        (out/'bbox.log').write_text(traceback.format_exc())
        record['returncode']=2 if isinstance(exc,bbox_module().UsageError) else 1;save(out/'stages.json',stages)
        raise RuntimeError('bbox failed; see bbox.log') from None
    (out/'bbox.log').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n')
    record['returncode']=0;save(out/'stages.json',stages)


def plan_view(out,bbox,capture,image,query,bbox_run,vision,control,info,*,word=None,furniture=()):
    """The bbox result checked against the capture, then geometry and target; returns the pipeline.json summary.
    word: what the thing is for YOLO, furniture: [(score, pixel box, word)] that it may stand on. Without a word it is taken to stand on the floor."""
    result,observation,proposal=read_bbox(bbox,capture)
    source_note={'bbox_run':str(bbox_run.resolve()) if bbox_run else str(bbox),
                 'observation_id':observation['observation_id'],'source_image_sha256':capture['image_sha256'],
                 'query':query,'api_called_this_run':bbox_run is None}
    if proposal['decision']!='selected':
        return {**source_note,'status':'needs_clarification' if proposal['decision']=='ask' else 'target_not_found',
                'clarification':proposal['clarification'],'target':None,'motor_commands_sent':False}
    # Recompute from the validated bbox and recorded calibration, not model-provided robot coordinates.
    cfg=json.loads((bbox/'resolved_config.json').read_text())
    cal=Path(cfg['calibration']) if cfg.get('calibration') else None
    if cal is None:raise ValueError('bbox calibration required')
    provenance_path=(bbox_run/'provenance.json') if bbox_run else bbox/'provenance.json'
    if provenance_path.is_file():
        expected=json.loads(provenance_path.read_text()).get('calibration_sha256')
        if expected and hashlib.sha256(cal.read_bytes()).hexdigest()!=expected:
            raise ValueError('calibration changed since bbox run')
    shutil.copy2(cal,out/'calibration.npz')
    save(out/'calibration_reference.json',{'source':str(cal.resolve()),'sha256':hashlib.sha256(cal.read_bytes()).hexdigest()})
    from PIL import Image
    with Image.open(bbox/'frame.png') as im:wh=im.size
    if tuple(observation['image_size_wh'])!=wh:raise ValueError('bbox image dimension mismatch')
    pixel=grounding.pixel_box(proposal['bbox'],*wh)
    ray=grounding.optical_ray(pixel['center_uv'],wh,cal)
    save(out/'camera_ray.json',ray)
    # Without the floor the arm points with the assumed range, and the result says so.
    thing=thing_range(pixel['xyxy'],wh,capture,info['urdf'],vision,cal,word,furniture) if word else None
    range_sample=(range_of_thing(thing,capture,vision) if thing else floor_range(pixel['xyxy'],wh,capture,info['urdf'],vision,cal)
                  or {'source':'ground_plane','value_m':None,'error':'floor_unavailable'})
    combined=combined_target(ray['unit_xyz'],capture,info['urdf'],control,vision,range_sample=range_sample)
    if thing and combined['status']!='planned' and thing['far_m']>range_sample['value_m']:   # too near to point at: the far end of what is likely
        further=range_of_thing(thing,capture,vision,thing['far_m'])
        again=combined_target(ray['unit_xyz'],capture,info['urdf'],control,vision,range_sample=further)
        if again['status']=='planned':range_sample,combined=further,again
    save(out/'range_sample.json',range_sample)
    save(out/'geometry.json',combined)
    summary={**source_note,'status':combined['status'],'target':None,'motor_commands_sent':False}
    if combined['status']=='planned':
        detail=combined['details']
        target={'schema':'r1_target_control.v1','kind':'vision_head_and_arm_approx',
                'joints_rad':combined['joints_rad'],'details':detail,
                'policy_sha256':info['policy_sha256'],'created_utc':datetime.now(timezone.utc).isoformat(),
                'collision_checked':False,'balance_validated':False,'label':proposal['label'],
                'target_id':result['target']['target_id'],'observation_id':observation['observation_id'],
                'source_image_sha256':capture['image_sha256'],'preferred_arm':detail['preferred_arm'],
                'selected_arm':detail['selected_arm'],'assumed_range_m':vision['assumed_range_m'],
                **{key:detail[key] for key in ('range_source','range_used_m','range_fallback_reason','range_is_measured')}}
        save(out/'target.json',target)
        summary.update(target='target.json',preferred_arm=detail['preferred_arm'],selected_arm=detail['selected_arm'],
                       arm_fallback_used=detail['arm_fallback_used'],head_pitch_yaw_deg=detail['head']['candidate_pitch_yaw_deg'])
    return summary


def save_failure(out,stages,exc,execute_requested):
    save(out/'failure.json',{'status':'cancelled' if isinstance(exc,KeyboardInterrupt) else 'failed',
         'message':str(exc),'execute_requested':execute_requested,
         'motor_commands_may_have_been_sent':any(s['stage']=='robot_stream' for s in stages),
         'note':'Check stages and logs; no fallback to an invented target.'})


def run_captured_view(*,capture_dir,query,output_dir,bbox_config,vision_config,runtime_root,control_config=None,
                      assumed_range_m=None,query_fn=None,argv=None):
    """pipeline.py --capture-dir DIR as one call: same checks and files, no child process, no robot.
    Returns pipeline.json's summary with output_dir; a failure is raised and written to failure.json."""
    capture_dir,bbox_config,vision_config,runtime_root=map(Path,(capture_dir,bbox_config,vision_config,runtime_root))
    control_config=Path(control_config) if control_config else HERE/'config.json'
    if not query:raise ValueError('query required')
    if query_fn is None and not os.environ.get('OPENAI_API_KEY','').strip():
        raise ValueError('OPENAI_API_KEY is missing; no capture or motion started')
    control,vision,info=load_setup(control_config,vision_config,runtime_root,assumed_range_m)
    out=Path(output_dir).resolve();out.mkdir(parents=True,exist_ok=False)
    write_run_files(out,control=control,vision=vision,info=info,control_config=control_config,vision_config=vision_config,
                    bbox_config=bbox_config,runtime_root=runtime_root,mode='existing_capture',query=query,api_called=True,
                    execute_requested=False,interface=DEFAULT_INTERFACE,robot=None,robot_runtime_root=DEFAULT_ROBOT_RUNTIME_ROOT,
                    argv=sys.argv if argv is None else argv)
    stages=[]
    try:
        copy_capture(out,capture_dir)
        capture,image=check_capture(out/'capture',control,info)
        bbox=out/'bbox'
        inline_bbox(out,stages,image=image,query=query,bbox_config=bbox_config,bbox_dir=bbox,query_fn=query_fn)
        summary=plan_view(out,bbox,capture,image,query,None,vision,control,info)
        save(out/'pipeline.json',summary)
        return {'output_dir':str(out),**summary}
    except (Exception,KeyboardInterrupt) as exc:
        save_failure(out,stages,exc,False)
        raise
