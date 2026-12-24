#!/usr/bin/env python3
"""P4a/P4b bounded search: offline replay or explicit external process adapter."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import signal
import sys
from backends import prune_missed,Replay,FeedbackReplay,ProcessBackend,AgentBackend,PipelineBackend,FrontGateReplay,FrontGatePipelineBackend
from front_gate import FrontGatePipeline,QwenHttpGrounder,validate_front_gate_config,watched_words
from perception_worker import ViewPool,settings_from_args
from search import Finished,Search,validate_config
import watcher

HERE=Path(__file__).resolve().parent


def main():
    p=argparse.ArgumentParser(description=__doc__)
    mode=p.add_mutually_exclusive_group(required=True)
    mode.add_argument('--replay',type=Path)
    mode.add_argument('--robot',help='Live SSH bridge to prepared P4 owner/agent')
    mode.add_argument('--adapter-argv',type=Path,help='JSON argv array for your hardware adapter')
    p.add_argument('--config',type=Path,default=HERE/'config.json')
    p.add_argument('--query',required=True)
    p.add_argument('--vision-config',type=Path,help='Override existing head/arm vision config')
    p.add_argument('--runtime-root',type=Path,help='Runtime root for vision geometry and policy hash')
    p.add_argument('--bbox-config',type=Path,help='BBox config, including camera calibration path')
    p.add_argument('--body-turns',type=int,help='Limit number of body offsets, e.g. 1 for first hardware turn')
    p.add_argument('--body-step-deg',type=float,help='Scan stage in degrees; up to 180 per body command')
    p.add_argument('--interactive',action='store_true',help='Ask clarification in terminal and continue, up to 3 rounds')
    p.add_argument('--head-only',action='store_true')
    p.add_argument('--face-only',action='store_true',help='When found: rest arms, centre head, turn body to the target heading; no pointing')
    p.add_argument('--batch-head-capture',action='store_true',help='Capture all three head views before processing; one selected view is enough')
    p.add_argument('--front-gate',action='store_true',help='Run synchronous head=0 check and YOLO26n coarse filter before verifier')
    p.add_argument('--front-gate-config',type=Path,help='JSON config for YOLO26n front-gate filter and verifier')
    p.add_argument('--current-view-only',action='store_true',help='Check only the current front view without scanning or pointing')
    p.add_argument('--prefer-heading-deg',type=float,help='Body-frame IMU heading where the object was last seen; candidates there go first')
    p.add_argument('--known-target',type=lambda text:[float(v) for v in text.split(',')],help='HEADING,ELEVATION in deg of the object found a moment ago: face it and look again instead of searching')
    p.add_argument('--resume-run',type=Path,help='Reuse two candidate boxes and capture from a prior clarification')
    p.add_argument('--candidate-index',type=int,choices=(0,1))
    p.add_argument('--cancel-file',type=Path)
    p.add_argument('--output-dir',type=Path,required=True)
    p.add_argument('--perception-workers',type=int,choices=(1,2),default=2,help='Warm worker processes for the views of a live search')
    p.add_argument('--perception-ready-timeout-s',type=float,default=10)
    p.add_argument('--perception-view-timeout-s',type=float,default=120)
    a=p.parse_args()
    if not 1<=a.perception_ready_timeout_s<=30:p.error('--perception-ready-timeout-s must be 1..30')
    if not 5<=a.perception_view_timeout_s<=120:p.error('--perception-view-timeout-s must be 5..120')
    if a.resume_run and a.candidate_index is None:p.error('--resume-run requires --candidate-index')
    fg_cfg=validate_front_gate_config(json.loads(a.front_gate_config.read_text())) if a.front_gate_config else None
    fg_local=bool(a.front_gate and fg_cfg and fg_cfg.get('verifier_backend') in ('qwen','none'))
    if not a.replay and not a.resume_run and not fg_local and not os.environ.get('OPENAI_API_KEY','').strip():
        p.error('OPENAI_API_KEY is missing on workstation; no robot commands sent. Export it before live search.')
    c=json.loads(a.config.read_text())
    if a.interactive and a.replay:p.error('--interactive requires live backend')
    if a.body_turns is not None:
        if a.body_turns<1:p.error('--body-turns must be >=1')
        c['body_offsets_deg']=c['body_offsets_deg'][:a.body_turns]
    if a.body_step_deg is not None:
        if not 0<a.body_step_deg<=180:p.error('--body-step-deg must be in (0,180]')
        c['body_offsets_deg']=[a.body_step_deg*(i+1) for i in range(len(c['body_offsets_deg']))]
    if a.head_only:c['enable_body']=False
    if a.batch_head_capture:c['batch_head_capture']=True
    if a.face_only:c['face_only']=True
    if a.front_gate:c['front_gate']=True
    if a.current_view_only:c['current_view_only']=True
    validate_config(c)
    out=a.output_dir.resolve();out.mkdir(parents=True,exist_ok=False)
    def save(name,value):(out/name).write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')
    if a.robot:
        bridge=HERE/'hardware/workstation_bridge.py'
        a.adapter_argv=out/'adapter_argv.json'
        save('adapter_argv.json',[sys.executable,str(bridge),'--robot',a.robot,'--cache-dir',str(out/'captures')])
    save('resolved_config.json',{'search':c,'query':a.query,'mode':'replay' if a.replay else 'external_adapter',
                                'resume_run':str(a.resume_run.resolve()) if a.resume_run else None,
                                'candidate_index':a.candidate_index,
                                'input':str((a.replay or a.adapter_argv).resolve()),
                                'vision_config_override':str(a.vision_config.resolve()) if a.vision_config else None,
                                'runtime_root_override':str(a.runtime_root.resolve()) if a.runtime_root else None,
                                'bbox_config_override':str(a.bbox_config.resolve()) if a.bbox_config else None})
    (out/'command.txt').write_text(shlex.join([sys.executable,*sys.argv])+'\n')
    sources=([HERE/'hardware/workstation_bridge.py',HERE/'hardware/robot_agent.py',HERE/'hardware/SearchYawReceiver.hpp',HERE/'hardware/prepare_owner.py'] if a.robot else [])+[v for v in [a.vision_config,a.bbox_config] if v]+[HERE/n for n in ['run.py','search.py','backends.py','feedback.py']]+[a.config,a.replay or a.adapter_argv]+([] if a.replay else [HERE/'perception_worker.py'])
    snapshot=out/'source_snapshot';snapshot.mkdir()
    for i,f in enumerate(sources):(snapshot/(str(i)+'_'+f.name)).write_bytes(f.read_bytes())
    save('source_sha256.json',{str(f.resolve()):hashlib.sha256(f.read_bytes()).hexdigest() for f in sources})
    pool=None; fg_pipeline=None
    if a.front_gate:
        local=(fg_cfg or {}).get('verifier_backend','qwen')=='qwen'
        fg_pipeline=FrontGatePipeline(fg_cfg or {'enabled':True},grounder=QwenHttpGrounder(fg_cfg['qwen_url']) if local and fg_cfg else None)
    fg_scope='current_view' if a.current_view_only else 'search'
    if a.replay:
        scenario=json.loads(a.replay.read_text())
        b=(FrontGateReplay(scenario,fg_pipeline,turn_id=out.name,scope=fg_scope)
           if fg_pipeline and scenario.get('views') else FeedbackReplay(scenario))
    else:
        argv=json.loads(a.adapter_argv.read_text())
        if len(argv)>=2 and Path(argv[1]).name=='local_bridge.py':
            # Robot-local agent: talk to its socket in-process instead of one process per RPC.
            port=int(argv[argv.index('--port')+1]) if '--port' in argv else 5572
            transport=AgentBackend(port,a.cancel_file,c['adapter_timeout_s'])
        else:transport=ProcessBackend(argv,a.cancel_file,c['adapter_timeout_s'])
        args=['--vision-config',str(a.vision_config.resolve())] if a.vision_config else []
        if fg_pipeline and hasattr(fg_pipeline.detector,'warm_gpu'):fg_pipeline.detector.warm_gpu()
        if a.runtime_root:args+=['--runtime-root',str(a.runtime_root.resolve())]
        if a.bbox_config:args+=['--bbox-config',str(a.bbox_config.resolve())]
        pool=ViewPool(a.perception_workers,settings_from_args(args),a.perception_ready_timeout_s,a.perception_view_timeout_s)
        b=(FrontGatePipelineBackend(transport,out,fg_pipeline,args,pool,turn_id=out.name,scope=fg_scope)
           if fg_pipeline else PipelineBackend(transport,out,args,pool))
        if fg_pipeline:b.face_only=a.face_only;b.warm()
    if fg_pipeline and not a.replay and fg_pipeline.detector is not None and fg_pipeline.config['watch']['enabled']:
        b.seen_words,b.seen_name=watched_words(a.query,fg_pipeline.config,fg_pipeline.detector.names)
        b.seen=watcher.recall(b.seen_words);save('remembered.json',b.seen)
    if a.prefer_heading_deg is not None:b.expected={'heading_deg':a.prefer_heading_deg,'elevation_deg':None,'tolerance_deg':2*c['same_object_deg'],'required':False}
    if a.known_target is not None:c['known_target']=dict(zip(('heading_deg','elevation_deg'),a.known_target))
    original=b.cancelled;cancelled=[False]
    b.cancelled=lambda:cancelled[0] or (a.cancel_file is not None and a.cancel_file.exists()) or original()
    handlers={}
    for sig in [signal.SIGINT,signal.SIGTERM]:
        handlers[sig]=signal.signal(sig,lambda *_:cancelled.__setitem__(0,True))
    try:
        if pool:
            pool.cancelled=b.cancelled
            # Warmed while the arms rest and the head turns; the search does not wait for it. A resumed run reuses its
            # captured view and starts the workers only if it has to look again.
            # A local verifier plans in this process: the two workers would only take the CPU while the search begins.
            if not a.resume_run and not fg_local:pool.start()
        with (out/'events.jsonl').open('w') as log:
            def emit(event):log.write(json.dumps({'round':round_index+1,**event},ensure_ascii=False)+'\n');log.flush()
            episodes=[];query=a.query;round_index=0
            if a.resume_run:
                prior=json.loads((a.resume_run/'result.json').read_text())
                pending=prior.get('pending_candidates')
                if prior.get('status')!='needs_clarification' or not pending or len(pending.get('candidates',[]))!=2:
                    raise ValueError('prior run has no reusable candidates')
                engine=Search(b,c,emit)
                try:
                    selected=b.resume_candidate(pending,a.candidate_index,query)
                    action=engine.engage(query,selected)
                    result=engine.result('found' if action else 'failed',None,action)
                except Finished as done:
                    result=engine.result(done.status,done.reason,done.action)
                except Exception as exc:
                    result=engine.result('failed',type(exc).__name__+': '+str(exc),None)
                finally:
                    try:b.stop()
                    except Exception as exc:result=engine.result('failed','stop failed: '+str(exc),None)
                episodes.append({'query':query,'result':result});save('episodes.json',episodes)
            else:
                for round_index in range(3):
                    result=Search(b,c,emit).run(query)
                    episodes.append({'query':query,'result':result})
                    save('episodes.json',episodes)
                    if not a.interactive or result['status']!='needs_clarification' or round_index==2:break
                    print(result['reason'] or 'Bạn muốn chọn vật nào?',flush=True)
                    try:reply=input('Mô tả rõ vật (Enter để dừng): ').strip()
                    except (EOFError,KeyboardInterrupt):break
                    if not reply:break
                    query=a.query+'; Làm rõ yêu cầu: '+reply
        answer={'found':'Đã tìm thấy mục tiêu và đã thực hiện bước nhìn/chỉ; xem kết quả tracking.',
                'not_found_in_observed_views':'Chưa tìm thấy vật trong các hướng đã quan sát.',
                'needs_clarification':result.get('reason'),
                'needs_body_turn':result.get('reason'),
                'target_unreachable':result.get('reason'),
                'target_lost_after_recenter':result.get('reason'),
                'cancelled':'Đã hủy tìm kiếm.', 'failed':'Tác vụ chưa hoàn thành: '+str(result.get('reason'))}
        result['answer']=answer[result['status']]
        result['mode']='replay' if a.replay else 'external_adapter'
        if fg_pipeline is not None:
            result['front_gate_stats']=fg_pipeline.snapshot_stats()
        save('result.json',result);print(json.dumps({'output_dir':str(out),**result},ensure_ascii=False,indent=2))
        return 1 if result['status']=='failed' else 0
    finally:
        if pool:
            pool.close();save('perception_workers.json',pool.stats);prune_missed(out.parent)
            watcher.learn(getattr(b,'looked',[]))   # what this search saw in the other directions helps the next one
        for sig,handler in handlers.items():signal.signal(sig,handler)


if __name__=='__main__':raise SystemExit(main())
