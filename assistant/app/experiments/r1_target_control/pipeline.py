#!/usr/bin/env python3
"""Capture/replay -> OpenAI bbox -> coordinated head+arm target -> optional owner stream."""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import uuid

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
sys.path.insert(0,str(ROOT))
from view_core import (CAPTURE_SCRIPT,BBOX_SCRIPT,DEFAULT_ROBOT_RUNTIME_ROOT,DEFAULT_INTERFACE,save,read_bbox,load_setup,
                       write_run_files,copy_capture,check_capture,inline_bbox,plan_view,save_failure)


def validate_robot(value):
    if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.@:-]*',value):
        raise ValueError('invalid SSH robot address')
    return value


def main():
    p=argparse.ArgumentParser(description=__doc__)
    source=p.add_mutually_exclusive_group(required=True)
    source.add_argument('--capture-dir',type=Path,help='Existing matching frame.jpg + capture.json')
    source.add_argument('--robot',help='Fresh read-only capture over SSH, e.g. unitree@10.42.0.114')
    p.add_argument('--query',help='One requested object, Vietnamese supported')
    p.add_argument('--bbox-run',type=Path,help='Replay matching bbox without API call')
    p.add_argument('--control-config',type=Path,default=HERE/'config.json')
    p.add_argument('--vision-config',type=Path,default=HERE/'vision_config.json')
    p.add_argument('--bbox-config',type=Path,default=ROOT/'experiments/r1_object_grounding/p2_bbox_baseline/config.json')
    p.add_argument('--runtime-root',type=Path,default=ROOT/'third_party/Happy-Baby-R1-develop')
    p.add_argument('--assumed-range-m',type=float)
    p.add_argument('--interface',default=DEFAULT_INTERFACE)
    p.add_argument('--execute',action='store_true',help='Fresh --robot only: copy bounded target client and stream to existing robot owner')
    p.add_argument('--inline-bbox',action='store_true',help='Run the bbox stage in this process, not in a child (ignored with --bbox-run)')
    p.add_argument('--robot-runtime-root',default=DEFAULT_ROBOT_RUNTIME_ROOT)
    p.add_argument('--output-dir',type=Path,required=True)
    a=p.parse_args()
    if a.robot:validate_robot(a.robot)
    if a.robot and a.bbox_run:p.error('fresh capture cannot reuse an older bbox')
    if not a.bbox_run and not a.query:p.error('--query required for an API call')
    if not a.bbox_run and not os.environ.get('OPENAI_API_KEY','').strip():
        p.error('OPENAI_API_KEY is missing on workstation; no capture or motion started')
    if a.execute and not a.robot:p.error('--execute requires fresh --robot capture; replay is offline')
    control,vision,info=load_setup(a.control_config,a.vision_config,a.runtime_root,a.assumed_range_m)
    out=a.output_dir.resolve();out.mkdir(parents=True,exist_ok=False)
    write_run_files(out,control=control,vision=vision,info=info,control_config=a.control_config,vision_config=a.vision_config,
                    bbox_config=a.bbox_config,runtime_root=a.runtime_root,mode='fresh_capture' if a.robot else 'existing_capture',
                    query=a.query,api_called=a.bbox_run is None,execute_requested=a.execute,interface=a.interface,
                    robot=a.robot,robot_runtime_root=a.robot_runtime_root,argv=sys.argv)
    stages=[]
    def command(argv,name):
        record={'stage':name,'command':shlex.join(argv),'returncode':None}
        stages.append(record);save(out/'stages.json',stages)
        try:
            process=subprocess.run(argv,capture_output=True,text=True,timeout=180)
        except subprocess.TimeoutExpired as exc:
            def text(value):return value.decode(errors='replace') if isinstance(value,bytes) else (value or '')
            (out/(name+'.log')).write_text(text(exc.stdout)+text(exc.stderr))
            record['failure']='timeout';save(out/'stages.json',stages)
            raise RuntimeError(f'{name} timeout; remote command may have started') from None
        (out/(name+'.log')).write_text(process.stdout+process.stderr)
        record['returncode']=process.returncode;save(out/'stages.json',stages)
        if process.returncode:raise RuntimeError(f'{name} failed; see {name}.log')
    token='r1_vision_'+uuid.uuid4().hex
    def execute_on_robot(target_file):
        work='/home/unitree/r1_target_control_runs/'+token
        command(['ssh',a.robot,shlex.join(['mkdir','-p',work+'/client'])],'robot_prepare')
        client_files=[HERE/'run.py',HERE/'control.py',HERE/'state.py']
        command(['scp',*map(str,client_files),a.robot+':'+work+'/client/'],'robot_copy_client')
        command(['scp',str(a.control_config),a.robot+':'+work+'/client/config.json'],'robot_copy_config')
        command(['scp',str(target_file),a.robot+':'+work+'/target.json'],'robot_copy_target')
        argv=['python3',work+'/client/run.py','--config',work+'/client/config.json','--runtime-root',a.robot_runtime_root,
              'stream','--target',work+'/target.json','--interface',a.interface,'--output-dir',work+'/stream']
        command(['ssh',a.robot,shlex.join(argv)],'robot_stream')
        local=out/'robot_stream';local.mkdir()
        command(['scp',a.robot+':'+work+'/stream/result.json',a.robot+':'+work+'/stream/trace.csv',str(local)+'/'],'robot_fetch_stream')
        return json.loads((local/'result.json').read_text())
    try:
        capture_dir=out/'capture'
        if a.robot:
            capture_dir.mkdir()
            remote_script='/tmp/'+token+'_capture.py';remote_dir='/tmp/'+token
            command(['scp',str(CAPTURE_SCRIPT),a.robot+':'+remote_script],'copy_capture_script')
            command(['ssh',a.robot,shlex.join(['python3',remote_script,'--interface',a.interface,'--output-dir',remote_dir])],'capture')
            command(['scp',a.robot+':'+remote_dir+'/frame.jpg',a.robot+':'+remote_dir+'/capture.json',str(capture_dir)+'/'],'fetch_capture')
        else:copy_capture(out,a.capture_dir)
        capture,image=check_capture(capture_dir,control,info)
        bbox=out/'bbox'
        if a.bbox_run:
            # Verify source linkage before copying/reusing a model result.
            read_bbox(a.bbox_run,capture)
            stored_query=json.loads((a.bbox_run/'resolved_config.json').read_text())['query']
            if a.query is not None and a.query!=stored_query:raise ValueError('replay query differs from recorded query')
            bbox.mkdir()
            for name in ['result.json','observation.json','frame.png','annotated.png','resolved_config.json']:
                shutil.copy2(a.bbox_run/name,bbox/name)
            for name in ['response.json','provenance.json','submitted.jpg','submitted.png']:
                if (a.bbox_run/name).is_file():shutil.copy2(a.bbox_run/name,bbox/name)
            query=stored_query
        else:
            query=a.query
            if a.inline_bbox:inline_bbox(out,stages,image=image,query=query,bbox_config=a.bbox_config,bbox_dir=bbox)
            else:command([sys.executable,str(BBOX_SCRIPT),'--image',str(image),'--query',query,
                          '--config',str(a.bbox_config),'--output-dir',str(bbox)],'bbox')
        summary=plan_view(out,bbox,capture,image,query,a.bbox_run,vision,control,info)
        if a.execute and summary['status']=='planned':
            stream=execute_on_robot(out/'target.json')
            summary.update(status='stream_finished_check_tracking',motor_commands_sent=stream['packets_sent']>0,
                           robot_stream_result=stream)
        save(out/'pipeline.json',summary);print(json.dumps({'output_dir':str(out),**summary},ensure_ascii=False,indent=2))
        return 0
    except (Exception,KeyboardInterrupt) as exc:
        save_failure(out,stages,exc,a.execute)
        raise


if __name__=='__main__':raise SystemExit(main())
