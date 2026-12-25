"""Deterministic replay and process adapter; no robot connection by default."""
import json
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path
import math
import threading


MISSED,MISSED_KEPT='missed.jpg',200   # pictures of views without the object, over all searches together
# A refused place is judged again when the camera turned more than this, or when the box is so much better.
SAME_VIEW_DEG,BETTER_SCORE,BETTER_AREA=5.,.3,2.
# Width / height of the chosen box may change by this factor over the turn: up to 1.25 for one thing in the stored searches, and 1.9 when
# YOLO first took a round table and a can together for a chair and then the can alone.
SAME_SHAPE=1.5


def prune_missed(root,keep=MISSED_KEPT):
    """Delete the oldest missed.jpg of the search folders below `root` beyond `keep`; nothing else is touched."""
    found=[]
    for path in Path(root).glob('*/view_*/'+MISSED):
        try:found.append((path.stat().st_mtime,str(path)))
        except OSError:pass
    for _,path in sorted(found,reverse=True)[keep:]:
        try:Path(path).unlink()
        except OSError:pass


def rotate_point_into_heading(point,delta_heading_deg):
    """Transform an old waist-frame target into a new yaw-only body frame."""
    if len(point)!=3 or not all(math.isfinite(v) for v in point) or not math.isfinite(delta_heading_deg):
        raise ValueError('finite 3D point and heading required')
    angle=math.radians(delta_heading_deg)
    return [math.cos(angle)*point[0]+math.sin(angle)*point[1],
            -math.sin(angle)*point[0]+math.cos(angle)*point[1],point[2]]


class Replay:
    def __init__(self,scenario):
        self.scenario=scenario;self.t=0.;self.head=0.;self.body=0.;self.waist=0.;self.index=0;self.stops=0
    def now(self):return self.t
    def sleep(self,seconds):self.t+=seconds
    def cancelled(self):return self.t>=self.scenario.get('cancel_at_s',float('inf'))
    def state(self):
        return {'time_s':self.t,'head_yaw_deg':self.head,'body_heading_deg':self.body,
                'head_speed_deg_s':0.,'body_speed_deg_s':0.,
                'waist_yaw_deg':8. if self.t<self.scenario.get('waist_unstable_until_s',-1) else self.waist,
                'waist_speed_deg_s':4. if self.t<self.scenario.get('waist_unstable_until_s',-1) else 0.}
    def move_head(self,yaw):
        if not self.scenario.get('stuck_head'):self.head=yaw
    def move_body(self,heading):
        if not self.scenario.get('stuck_body'):self.body=heading
    def move_waist(self,waist,head):
        if not waist or not self.scenario.get('stuck_waist'):self.waist=waist
        else:raise RuntimeError('waist did not move')
        self.move_head(head)
    def stop(self):self.stops+=1;self.waist=0.
    def stop_body(self):pass
    def rest_arms(self):self.waist=0.
    def observe(self,query):
        records=self.scenario.get('observations',[])
        if self.index>=len(records):raise ValueError('replay exhausted; missing observation')
        record=dict(records[self.index]);self.index+=1
        expected=record.pop('expected_pose',None)
        if expected and any(abs(self.state()[k]-v)>1e-6 for k,v in expected.items()):
            raise ValueError('replay view does not match requested pose')
        return {'observation_id':'replay_'+str(self.index),'image_sha256':'synthetic_replay_no_image',
                'pose':self.state(),'captured_at_s':self.now(),**record}
    def capture_view(self):
        return {'pose':self.state(),'captured_at_s':self.now(),
                'image_sha256':'synthetic_replay_no_image'}
    def process_view(self,query,captured):
        records=self.scenario.get('observations',[])
        if self.index>=len(records):raise ValueError('replay exhausted; missing observation')
        record=dict(records[self.index]);self.index+=1
        expected=record.pop('expected_pose',None)
        if expected and any(abs(captured['pose'][k]-v)>1e-6 for k,v in expected.items()):
            raise ValueError('replay view does not match captured pose')
        return {'observation_id':'replay_'+str(self.index),'image_sha256':captured['image_sha256'],
                'pose':captured['pose'],'captured_at_s':captured['captured_at_s'],**record}
    def act(self,observation):
        return {'status':'replay_action_requested','observation_id':observation['observation_id'],
                'identity_key':observation['identity_key'],'motor_commands_sent':False}


class ProcessBackend:
    """One JSON request stdin/response stdout per process invocation.
    External adapter owns feedback control, image capture and pipeline execution.
    argv is a list; shell=False. A failed RPC ends search, then attempts stop RPC.
    """
    def __init__(self,argv,cancel_file=None,timeout_s=30):
        if not argv or not all(isinstance(x,str) for x in argv):raise ValueError('adapter argv required')
        self.argv=argv;self.cancel_file=Path(cancel_file) if cancel_file else None;self.timeout=timeout_s
    def rpc(self,method,**params):
        p=subprocess.run(self.argv,input=json.dumps({'method':method,'params':params}),
                         text=True,capture_output=True,timeout=self.timeout,check=True)
        result=json.loads(p.stdout)
        if result.get('error'):raise RuntimeError(str(result['error']))
        return result['result']
    def now(self):return time.monotonic()
    def sleep(self,s):time.sleep(s)
    def cancelled(self):return self.cancel_file is not None and self.cancel_file.exists()
    def state(self):return self.rpc('state')
    def move_head(self,yaw):return self.rpc('move_head',yaw_deg=yaw)
    def move_body(self,heading):return self.rpc('move_body',heading_deg=heading)
    def move_waist(self,waist,head):return self.rpc('move_waist',waist_deg=waist,head_yaw_deg=head)
    def rest_arms(self):return self.rpc('rest_arms')
    def release(self):return self.rpc('release')
    def observe(self,query):return self.rpc('observe',query=query)
    def act(self,o):return self.rpc('act',observation=o)
    def stop(self):return self.rpc('stop')
    def stop_body(self):return self.rpc('stop_body')


class AgentBackend(ProcessBackend):
    """Same RPC contract as ProcessBackend through the local R1 agent socket, without spawning
    one local_bridge.py process per call (state is polled every poll_s while settling).
    Reuses local_bridge.bridge, so method whitelist and capture-directory checks are unchanged."""
    def __init__(self,port=5572,cancel_file=None,timeout_s=30):
        import sys
        here=Path(__file__).resolve().parents[1]/'p6_onboard'
        if str(here) not in sys.path:sys.path.insert(0,str(here))
        from local_bridge import bridge
        self._bridge=bridge;self.port=port;self.argv=['agent_socket',str(port)]
        self.cancel_file=Path(cancel_file) if cancel_file else None;self.timeout=timeout_s
    def rpc(self,method,**params):
        return self._bridge({'method':method,'params':params},self.port)


class FeedbackReplay(Replay):
    """Kinematic feedback fixture only; does not model locomotion or balance."""
    def __init__(self,scenario):
        super().__init__(scenario)
        self.head_goal=0.;self.body_goal=0.;self.hspeed=0.;self.bspeed=0.
    def move_head(self,yaw):self.head_goal=yaw
    def move_body(self,heading):self.body_goal=heading
    def stop(self):
        super().stop();self.stop_body()
    def stop_body(self):self.body_goal=self.body;self.bspeed=0.
    def state(self):
        s=super().state();s.update(head_speed_deg_s=self.hspeed,body_speed_deg_s=self.bspeed);return s
    def sleep(self,seconds):
        from feedback import yaw_rate
        self.hspeed=0. if self.scenario.get('stuck_head') else yaw_rate(self.head_goal,self.head,5,35,.05)
        self.bspeed=0. if self.scenario.get('stuck_body') else yaw_rate(self.body_goal,self.body,2,15,.05)
        self.head+=self.hspeed*seconds;self.body+=self.bspeed*seconds;self.t+=seconds


class PipelineBackend:
    """Real vision orchestration around an explicitly supplied motion/capture adapter.
    Adapter capture returns a LOCAL capture_dir plus pose and captured_at_s in
    workstation monotonic clock. No movement or cloud calls during construction.
    """
    def __init__(self,transport,output_dir,pipeline_args=None,pool=None):
        self.transport=transport;self.out=Path(output_dir);self.index=0
        self.args=pipeline_args or [];self.plans={};self.pool=pool  # perception_worker.ViewPool, needed by process_view only
        self.perception_lock=threading.Lock();self.expected=self.setup=None  # expected: see FrontGatePipelineBackend.near_expected
    def __getattr__(self,name):return getattr(self.transport,name)
    def capture_view(self):
        captured=self.transport.rpc('capture')
        directory=Path(captured['capture_dir']).resolve()
        capture=json.loads((directory/'capture.json').read_text())
        captured['image_sha256']=capture['image_sha256'];self._number(captured)
        return captured
    def observe(self,query):
        return self.process_view(query,self.capture_view())
    def process_view(self,query,captured):
        started=time.monotonic()
        directory=Path(captured['capture_dir']).resolve()
        index=captured.get('view_id') or self._next_view()
        out=self.out/('view_%03d'%index)
        self._process_in_worker(directory,query,out,captured,index)
        proposal=json.loads((out/'bbox/result.json').read_text())
        observation=json.loads((out/'bbox/observation.json').read_text())
        # Link adapter pose to the same image consumed by the vision pipeline.
        capture=json.loads((directory/'capture.json').read_text())
        if capture['image_sha256']!=captured.get('image_sha256'):
            raise ValueError('staged capture changed before perception')
        if observation['source_sha256']!=capture['image_sha256']:
            raise ValueError('capture changed during perception')
        q=capture['state_near_rpc_midpoint_proxy']['q_rad']
        if abs(math_degrees(q['head_yaw_joint'])-captured['pose']['head_yaw_deg'])>1:
            raise ValueError('adapter pose differs from capture encoder')
        result={'decision':proposal['decision'],'observation_id':proposal['observation_id'],
                'perception_started_monotonic_s':started,
                'perception_finished_monotonic_s':time.monotonic(),
                'image_sha256':observation['source_sha256'],'pose':captured['pose'],
                'captured_at_s':captured['captured_at_s']}
        p=proposal['proposal']
        if proposal['decision']=='selected':
            box=p['bbox'];result.update(identity_key=query,
                bbox=[box[n]/1000 for n in ['x_min','y_min','x_max','y_max']])
            geometry=json.loads((out/'geometry.json').read_text())
            point=geometry['details']['approximate_target_waist_xyz_m']
            # The waist joints of the capture come below.
            # Geometry already includes captured head pose and camera mounting.
            # Adding head yaw here again would double-count it.
            result['target_heading_deg']=captured['pose']['body_heading_deg']+self.body_bearing_deg(point,q)
            with self.perception_lock:
                self.plans[result['observation_id']]=out
        else:
            result['clarification']=p.get('clarification')
            if proposal['decision']=='ask' and len(p.get('candidates',[]))==2:
                result['candidates']=p['candidates']
                result['capture_dir']=str(directory)
                result['bbox_run']=str(out/'bbox')
        return result

    def resume_candidate(self,prior,choice,query):
        """Plan one saved ambiguous box using the original capture, with no API call."""
        candidate=prior['candidates'][choice]
        directory=Path(prior['capture_dir']).resolve()
        old_bbox=Path(prior['bbox_run']).resolve()
        if not (directory/'capture.json').is_file() or not old_bbox.is_dir():
            raise ValueError('cached capture unavailable')
        capture=json.loads((directory/'capture.json').read_text())
        if capture['image_sha256']!=prior['image_sha256']:
            raise ValueError('cached image hash differs')
        age=self.now()-prior['captured_at_s']
        if not 0<=age<=60:
            raise ValueError('cached capture expired')
        state=self.state()
        if abs(state['body_heading_deg']-prior['pose']['body_heading_deg'])>5:
            raise ValueError('robot heading changed since ambiguous capture')
        proposal={'decision':'selected','label':candidate['label'],'bbox':candidate['bbox'],
                  'clarification':None,'candidates':[]}
        proposal_path=self.out/'cached_selection.json'
        proposal_path.write_text(json.dumps(proposal,ensure_ascii=False,indent=2)+'\n')
        bbox=self.out/'cached_bbox'
        cfg=json.loads((old_bbox/'resolved_config.json').read_text())
        # The original resolved config records the exact calibration and model settings.
        saved_cfg=self.out/'cached_bbox_config.json'
        saved_cfg.write_text(json.dumps({k:cfg[k] for k in ('model','reasoning_effort','image_detail','max_output_tokens','timeout_s','calibration','verification') if k!='verification' or k in cfg}))
        try:
            summary=run_bbox(image=directory/'frame.jpg',query=query,config=saved_cfg,output_dir=bbox,proposal_json=proposal_path)
        except Exception:
            (self.out/'cached_bbox.log').write_text(traceback.format_exc())
            raise RuntimeError('cached bbox replay failed') from None
        (self.out/'cached_bbox.log').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n')
        out=self.out/'cached_view';withdrawn(bbox)
        pipeline=Path(__file__).resolve().parents[2]/'r1_target_control/pipeline.py'
        cmd=[sys.executable,str(pipeline),'--capture-dir',str(directory),'--bbox-run',str(bbox),
             '--query',query,'--output-dir',str(out),*self.args]
        process=subprocess.run(cmd,text=True,capture_output=True,timeout=60)
        (self.out/'cached_pipeline.log').write_text(process.stdout+process.stderr)
        if process.returncode:raise RuntimeError('cached target planning failed')
        result=json.loads((bbox/'result.json').read_text())
        geometry=json.loads((out/'geometry.json').read_text())
        point=geometry['details']['approximate_target_waist_xyz_m']
        observation={**prior,'decision':'selected','observation_id':result['observation_id'],
            'bbox':[candidate['bbox'][k]/1000 for k in ('x_min','y_min','x_max','y_max')],
            'identity_key':query,
            'target_heading_deg':prior['pose']['body_heading_deg']+self.body_bearing_deg(point,capture['state_near_rpc_midpoint_proxy']['q_rad'])}
        self.plans[observation['observation_id']]=out
        return observation
    def act(self,observation):
        out=self.plans[observation['observation_id']]
        summary=json.loads((out/'pipeline.json').read_text())
        if summary['status']!='planned':raise ValueError('no reachable coordinated target: '+summary['status'])
        target=json.loads((out/'target.json').read_text())
        if target['observation_id']!=observation['observation_id']:raise ValueError('target observation mismatch')
        result=self.transport.rpc('execute_target',target=target)
        if not isinstance(result,dict) or result.get('status') in ['failed','cancelled']:
            raise RuntimeError('target execution failed')
        return with_range(result,target)

    on_waist_turn=staticmethod(lambda:None)   # set by the search: the object can be reached, the waist turns to it before the arm rises

    def act_with_waist(self,observation,limit_deg):
        """Point without a step: turn waist and head towards the object, then plan arm and head for the measured waist."""
        out=self.plans[observation['observation_id']]
        geometry=json.loads((out/'geometry.json').read_text())
        folder,vision,_,urdf=self._view_setup()
        from control import JOINTS
        from vision_geometry import body_to_waist,waist_to_body,plan_point
        q=json.loads((out/'capture/capture.json').read_text())['state_near_rpc_midpoint_proxy']['q_rad']
        point=waist_to_body(geometry['details']['approximate_target_waist_xyz_m'],q,urdf)
        bearing=math.degrees(math.atan2(point[1],point[0]))
        low,high=[math.degrees(v) for v in vision['head_command_yaw_rad']]
        # Straight when the head reaches the object from there; else the smallest turn that leaves the head 5 deg of room.
        waist=0. if low+5<=bearing<=high-5 else max(-limit_deg,min(limit_deg,bearing-(high-5 if bearing>0 else low+5)))
        if (waist==0. and abs(math.degrees(q['waist_yaw_joint']))<=5
                and json.loads((out/'pipeline.json').read_text())['status']=='planned'):
            return self.act(observation)
        control=json.loads((folder/'config.json').read_text())
        def plan(state,yaw_rad):
            joints=dict(zip(JOINTS,state['q']),waist_roll_joint=state['waist_roll_rad'],waist_yaw_joint=yaw_rad)
            found=plan_point(body_to_waist(point,joints,urdf),joints,urdf,control,vision)
            if found['status']!='planned':
                raise ValueError('unreachable_without_steps: bearing %.0f deg, %s' % (bearing,found['status']))
            return found
        first=plan(self.transport.rpc('state'),math.radians(waist))   # before any motion: can it be reached at all
        self.on_waist_turn()
        self.transport.rpc('move_waist',waist_deg=waist,head_yaw_deg=math.degrees(first['joints_rad']['head_yaw_joint']))
        state=self.transport.rpc('state');planned=plan(state,state['waist_yaw_rad'])
        original=json.loads((out/'bbox/result.json').read_text())
        target={'schema':'r1_target_control.v1','kind':'vision_head_and_arm_approx','joints_rad':planned['joints_rad'],
                'policy_sha256':control['policy_sha256'],'observation_id':observation['observation_id'],
                'source_image_sha256':observation['image_sha256'],'target_id':original['target']['target_id'],
                'selected_arm':planned['details']['selected_arm'],'preferred_arm':planned['details']['preferred_arm'],
                'waist_yaw_deg':math.degrees(state['waist_yaw_rad']),
                'approximate_target_waist_xyz_m':planned['details']['approximate_target_waist_xyz_m'],
                'range_is_measured':geometry['details'].get('range_is_measured',False),
                'collision_checked':False,'balance_validated':False}
        (out/'target_after_waist.json').write_text(json.dumps(target,ensure_ascii=False,indent=2)+'\n')
        result=self.transport.rpc('execute_target',target=target)
        if not isinstance(result,dict) or result.get('status') in ('failed','cancelled'):
            raise RuntimeError('target execution failed')
        return with_range(result,geometry['details'])

    def act_after_turn(self,observation,actual_heading_deg):
        """Replan from the old image ray after a measured body turn, without another API call."""
        import sys
        from pathlib import Path
        out=self.plans[observation['observation_id']]
        geometry=json.loads((out/'geometry.json').read_text())
        old=geometry['details']['approximate_target_waist_xyz_m']
        old_heading=observation['pose']['body_heading_deg']
        point=rotate_point_into_heading(old,actual_heading_deg-old_heading)
        root=Path(__file__).resolve().parents[2]/'r1_target_control'
        if str(root) not in sys.path:sys.path.insert(0,str(root))
        from control import point_arm,limits,validate_target
        from vision_geometry import solve_head_point,preferred_arm
        def option(flag,default):
            return Path(self.args[self.args.index(flag)+1]) if flag in self.args else default
        runtime=option('--runtime-root',Path(__file__).resolve().parents[3]/'third_party/Happy-Baby-R1-develop')
        urdf=runtime/'teleop/src/assets/R1.urdf'
        control=json.loads((root/'config.json').read_text())
        vision=json.loads(option('--vision-config',root/'vision_config.json').read_text())
        capture=json.loads((out/'capture/capture.json').read_text())
        pitch=capture['state_near_rpc_midpoint_proxy']['q_rad']['head_pitch_joint']
        head=solve_head_point(urdf,point,[pitch,0.],control,vision)
        if not head['solved']:raise ValueError('unreachable_head after body turn')
        side,_=preferred_arm(head['joints_rad']['head_yaw_joint'],vision['arm_side_deadband_deg'])
        arm=point_arm(urdf,side,point,control)
        if not arm['solved']:raise ValueError('unreachable_arm after body turn')
        joints={**head['joints_rad'],**arm['joints_rad']}
        validate_target(joints,limits(urdf,control))
        original=json.loads((out/'bbox/result.json').read_text())
        target={'schema':'r1_target_control.v1','kind':'vision_head_and_arm_approx',
                'joints_rad':joints,'policy_sha256':control['policy_sha256'],
                'observation_id':observation['observation_id'],
                'source_image_sha256':observation['image_sha256'],
                'target_id':original['target']['target_id'],
                'selected_arm':side,'preferred_arm':side,
                'replanned_from_old_view':True,'body_heading_at_capture_deg':old_heading,
                'body_heading_after_turn_deg':actual_heading_deg,
                'approximate_target_waist_xyz_m':point,
                'range_is_measured':False,'collision_checked':False,'balance_validated':False}
        (out/'target_after_turn.json').write_text(json.dumps(target,ensure_ascii=False,indent=2)+'\n')
        result=self.transport.rpc('execute_target',target=target)
        if not isinstance(result,dict) or result.get('status') in ('failed','cancelled'):
            raise RuntimeError('target execution failed after body turn')
        return with_range(result,geometry['details'])

    def _view_setup(self):
        """(r1_target_control folder, vision config, camera calibration, URDF) of this run, read once."""
        if self.setup:return self.setup
        app=Path(__file__).resolve().parents[3];target=app/'experiments/r1_target_control'
        for path in (target,app):
            if str(path) not in sys.path:sys.path.insert(0,str(path))
        import view_core
        def option(flag,default):return Path(self.args[self.args.index(flag)+1]) if flag in self.args else Path(default)
        _,vision,info=view_core.load_setup(target/'config.json',option('--vision-config',target/'vision_config.json'),option('--runtime-root',app/'third_party/Happy-Baby-R1-develop'))
        bbox=json.loads(option('--bbox-config',app/'experiments/r1_object_grounding/p2_bbox_baseline/config.json').read_text())
        self.setup=(target,vision,app/bbox['calibration'],info['urdf'])
        return self.setup
    def body_bearing_deg(self,point,q):
        """Bearing of a waist-frame point from the pelvis, whose yaw is the body heading: the waist is not straight while standing."""
        urdf=self._view_setup()[3]
        from vision_geometry import waist_to_body
        point=waist_to_body(point,q,urdf)
        return math.degrees(math.atan2(point[1],point[0]))
    def _number(self,captured):
        """Number views in capture order, not in the order their threads start."""
        captured['view_id']=self._next_view()
    def _next_view(self):
        with self.perception_lock:
            self.index+=1;return self.index

    def _process_in_worker(self,directory,query,out,captured,index):
        """A warm worker writes `out`; its log goes next to it. A view is handed out once: a failure here is final."""
        reply=self.pool.process({'v':1,'op':'process_view','task_id':self.out.name,'view_id':index,
            'capture_dir':str(directory),'output_dir':str(out),'query':query,
            'capture_sha256':captured.get('image_sha256'),'captured_at_s':captured.get('captured_at_s')})
        (self.out/('view_%03d.log'%index)).write_text(reply['log'])
        if reply['error_code']=='capture_changed':raise ValueError('staged capture changed before perception')
        if not reply['ok']:raise RuntimeError('vision pipeline failed; inspect view log')


def run_bbox(**options):
    """The bbox stage in this process. Imported late: a replay or a plain search never needs the image libraries here."""
    app=Path(__file__).resolve().parents[3]
    for root in (app,app/'experiments/r1_target_control'):
        if str(root) not in sys.path:sys.path.insert(0,str(root))
    import view_core
    return view_core.run_bbox(**options)


def with_range(result,detail):
    """The answer of the arm plus the range it was planned with, so that a fallback to the assumed one shows in result.json."""
    return {**result,**{key:detail.get(key) for key in ('range_source','range_used_m','range_fallback_reason')}}


def withdrawn(bbox):
    """Stop a cached selection that the second look refused: no geometry, no plan, no execution."""
    result=json.loads((bbox/'result.json').read_text())
    if result['decision']=='selected':return
    from search import Finished
    if result['decision']=='ask':raise Finished('needs_clarification',result['proposal'].get('clarification'))
    raise Finished('not_found_in_observed_views','Vật đã chọn không khớp với mô tả khi xem lại ảnh.')


def math_degrees(value):
    import math
    return math.degrees(value)


class FrontGateReplay(FeedbackReplay):
    """Replay using real frames on disk and the shared FrontGatePipeline (YOLO + verifier)."""
    def __init__(self,scenario,pipeline,turn_id='replay_t1',scope=None,cancel_event=None):
        super().__init__(scenario)
        self.pipeline=pipeline
        self.turn_id=turn_id
        self.scope=scope
        self.cancel_event=cancel_event
        self.head_history=[]
        self.observations_log=[]
    def move_head(self,yaw):
        self.head_history.append(yaw)
        return super().move_head(yaw)
    def _cancelled_fn(self):
        if self.cancelled():return True
        if self.cancel_event is None:return False
        return bool(self.cancel_event() if callable(self.cancel_event) else self.cancel_event.is_set())
    def _record_for_pose(self,pose):
        records=self.scenario.get('views',[])
        for rec in records:
            exp=rec.get('expected_pose',{})
            if all(abs(pose.get(k,0)-v)<=1e-6 for k,v in exp.items()):
                return rec
        if self.index<len(records):
            return records[self.index]
        return None
    def capture_view(self):
        import hashlib
        rec=self._record_for_pose(self.state())
        if rec is None:raise ValueError('front-gate replay exhausted; missing view')
        path=Path(rec['image_path'])
        sha=hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else rec.get('image_sha256','missing')
        return {'pose':self.state(),'captured_at_s':self.now(),'image_sha256':sha,
                'image_path':str(path),'_view_index':self.index}
    def process_view(self,query,captured):
        import cv2
        self.index+=1
        im=cv2.imread(captured['image_path'])
        if 'latency_s' in self.scenario:self.t+=float(self.scenario['latency_s'])
        evaluated=self.pipeline.evaluate_view(
            im,query,image_id=captured['image_sha256'],turn_id=self.turn_id,
            scope=self.scope,cancel_event=self._cancelled_fn,
        )
        obs={'observation_id':'fg_replay_'+str(self.index),
             'image_sha256':captured['image_sha256'],
             'pose':captured['pose'],
             'captured_at_s':captured['captured_at_s'],
             'target_heading_deg':captured['pose']['body_heading_deg']+captured['pose'].get('waist_yaw_deg',0)+captured['pose']['head_yaw_deg'],
             **evaluated}
        self.observations_log.append(obs)
        return obs
    def observe(self,query):
        return self.process_view(query,self.capture_view())


class FrontGatePipelineBackend(PipelineBackend):
    """External adapter backend that runs FrontGatePipeline before the full target pipeline."""
    chosen_box=None   # (box, picture size) of the object that this search chose last
    face_only=False   # True: the search only turns to the object for a walk, so a view gives its direction and no arm plan
    def __init__(self,transport,output_dir,pipeline,pipeline_args=None,pool=None,
                 turn_id=None,scope=None,cancel_event=None):
        super().__init__(transport,output_dir,pipeline_args=pipeline_args,pool=pool)
        self.pipeline=pipeline
        self.turn_id=turn_id or self.out.name
        self.scope=scope
        self.cancel_event=cancel_event
        self.refused=[]   # the views with what the verifier said no to in this search
        self.seen=[];self.seen_words={};self.seen_name=None;self.looked=[]   # watcher.recall, its English name, and the pictures for watcher.learn
    def warm(self):
        """Load what the first found view needs while the arms rest: it took 0.5 s after the find on the robot."""
        def load():
            try:
                self._view_setup()
                import view_core
                from PIL import Image,ImageDraw
                view_core.bbox_module()
            except Exception as exc:print('not warmed: %r' % exc,file=sys.stderr,flush=True)   # the view itself reports it
        thread=threading.Thread(target=load,daemon=True);thread.start()
        return thread
    def keep_missed(self,directory,out):
        """The picture and the pose of a view that did not give the object, next to the reason in front_gate.json."""
        try:
            shutil.copyfile(directory/'frame.jpg',out/MISSED)
            shutil.copyfile(directory/'capture.json',out/'missed_capture.json')
        except OSError as exc:print('missed view not kept: %r' % exc,file=sys.stderr,flush=True)
    def hints(self):
        """Headings where the watcher saw the object, newest first."""
        return [e['heading_deg'] for e in self.seen]
    def remembered(self,captured,shape):
        """Boxes that the watcher saw from exactly this pose a moment ago, when YOLO finds none in this one picture. Qwen still decides."""
        from front_gate import _candidate
        from watcher import PRESENT_S,SAME_POSE_DEG,apart
        pose=captured['pose'];found=[]
        for e in self.seen:
            if (0<=captured['captured_at_s']-e['captured_at_s']<=PRESENT_S and apart(e['body_deg'],pose['body_heading_deg'])<=SAME_POSE_DEG
                    and abs(e['head_deg']-pose['head_yaw_deg'])<=SAME_POSE_DEG and abs(e['waist_deg']-pose.get('waist_yaw_deg',e['waist_deg']))<=SAME_POSE_DEG):
                box=[v*shape[1-i%2] for i,v in enumerate(e['box'])]
                c=_candidate(box,e['word'],e['score'],(shape[1],shape[0]),captured['image_sha256'],self.turn_id,len(found)+1)
                if c:found.append({**c,'remembered':True,**({'name_en':self.seen_name} if self.seen_name else {})})
        return found[:self.pipeline.config['max_candidates']]
    def directions(self,directory,captured,shape,boxes_px):
        """(heading, elevation from the camera) in degrees of each box centre. A turn on the spot changes neither."""
        _,vision,calibration,urdf=self._view_setup()
        from vision_geometry import camera_pose
        from ai_modules.vision.openai_grounding import optical_ray
        q=json.loads((directory/'capture.json').read_text())['state_near_rpc_midpoint_proxy']['q_rad']
        T=camera_pose(urdf,[q['head_pitch_joint'],q['head_yaw_joint']],vision);found=[]
        for x0,y0,x1,y1 in boxes_px:
            ray=optical_ray([(x0+x1)/2,(y0+y1)/2],(shape[1],shape[0]),calibration)['unit_xyz']
            way=[sum(T[i,j]*ray[j] for j in range(3)) for i in range(3)]
            point=[T[i,3]+vision['assumed_range_m']*way[i] for i in range(3)]
            found.append((captured['pose']['body_heading_deg']+self.body_bearing_deg(point,q),math.degrees(math.asin(max(-1.,min(1.,way[2]))))))
        return found
    def not_refused(self,directory,captured,shape,candidates):
        """The verifier said no to a trash can, and 0.6 s later YOLO alone took it for a chair (0.41, then 0.51; 2026-12-24). So a "no" holds:
        the same view shows nothing new and the box is dropped, unless it is clearly better now; from another view the verifier decides again.
        A "no" to a thing that the picture edge cut says nothing about the whole thing in the next view."""
        if not self.refused or not candidates:return candidates
        from front_gate import SAME_PLACE_DEG
        from search import direction_off_deg
        for r in self.refused:
            if 'ways' not in r:r['ways']=self.directions(*r['view'],[c['bbox_px'] for c in r['candidates']])
        def area(c):x0,y0,x1,y1=c['bbox_px'];return (x1-x0)*(y1-y0)
        def cut(r,c):x0,y0,x1,y1=c['bbox_px'];h,w=r['view'][2][:2];return min(x0,y0,w-x1,h-y1)<=2
        def same_view(r):
            a,b=r['view'][1]['pose'],captured['pose']
            return all(abs((a.get(k,0)-b.get(k,0)+180)%360-180)<=SAME_VIEW_DEG for k in ('body_heading_deg','waist_yaw_deg','head_yaw_deg'))
        found=[]
        for c,way in zip(candidates,self.directions(directory,captured,shape,[c['bbox_px'] for c in candidates])):
            no=[(same_view(r),old) for r in self.refused for old,place in zip(r['candidates'],r['ways']) if direction_off_deg(way,place)<=SAME_PLACE_DEG and (same_view(r) or not cut(r,old))]
            if any(same and c['score']<old['score']+BETTER_SCORE and area(c)<BETTER_AREA*area(old) for same,old in no):continue
            found.append({**c,'refused_before':True} if no else c)
        return found
    def same_shape(self,box,shape):
        """The box chosen before the turn and this one may be the same thing. One that the picture edge cuts tells nothing."""
        if self.chosen_box is None:return True
        ratio=[]
        for (x0,y0,x1,y1),(h,w) in (self.chosen_box,(box,shape[:2])):
            if min(x0,y0,w-x1,h-y1)<=2:return True
            ratio.append((x1-x0)/(y1-y0))
        return max(ratio)<=SAME_SHAPE*min(ratio)
    place=None      # heading -> bool while the search looks only where the person said
    def near_expected(self,directory,captured,shape,candidates,seen=False):
        """Keep the candidates in the expected direction. `expected` = {'heading_deg','elevation_deg' or None,'tolerance_deg','required'}:
        when required, only the nearest one may pass (the object already chosen); otherwise all pass if none is there (it may have moved).
        For a `chosen` object the nearest one alone passes while one is there, and one that YOLO has `seen` in this picture says how near."""
        expected=self.expected
        if not (expected or self.place) or not candidates:return candidates
        from search import direction_off_deg
        ways=self.directions(directory,captured,shape,[c['bbox_px'] for c in candidates])
        if self.place:      # "cái ghế bên trái bạn": the one in front may be in the picture, too, and is not meant however sure YOLO is
            there=[n for n,way in enumerate(ways) if self.place(way[0])]
            candidates,ways=[candidates[n] for n in there],[ways[n] for n in there]
            if not expected:return candidates
        near=[(off,n) for n,way in enumerate(ways) for off in [direction_off_deg(way,(expected['heading_deg'],expected['elevation_deg']))] if off<=expected['tolerance_deg']]
        if expected['required'] or near and expected.get('chosen'):
            if not near:return []
            off,n=min(near);seen=seen and self.same_shape(candidates[n]['bbox_px'],shape)
            return [{**candidates[n],**({'same_place_deg':round(off,2)} if seen else {})}]
        return [candidates[n] for _,n in near] or candidates
    def _cancelled_fn(self):
        if hasattr(self.transport,'cancelled') and self.transport.cancelled():return True
        if self.cancel_event is None:return False
        return bool(self.cancel_event() if callable(self.cancel_event) else self.cancel_event.is_set())
    def process_view(self,query,captured):
        import cv2
        directory=Path(captured['capture_dir']).resolve()
        index=captured.get('view_id') or self._next_view()
        frame=directory/'frame.jpg'
        im=cv2.imread(str(frame));self.looked.append(str(directory))
        memory=[self.remembered(captured,im.shape)]   # once: a second look must not ask about the same boxes again
        evaluated=self.pipeline.evaluate_view(
            im,query,image_id=captured['image_sha256'],turn_id=self.turn_id,
            scope=self.scope,cancel_event=self._cancelled_fn,
            candidate_filter=lambda found:self.near_expected(directory,captured,im.shape,
                self.not_refused(directory,captured,im.shape,found or (memory.pop() if memory else [])),bool(found)),
        )
        out=self.out/('view_%03d'%index)
        out.mkdir(parents=True,exist_ok=True)
        (out/'front_gate.json').write_text(json.dumps(evaluated,ensure_ascii=False,indent=2)+'\n')
        if evaluated.get('cancelled'):
            raise InterruptedError('cancelled')
        if evaluated.get('verifier_status')=='rejected' and evaluated.get('candidates'):
            self.refused.append({'view':(directory,captured,im.shape),'candidates':evaluated['candidates']})
        if evaluated['decision']=='selected' and evaluated.get('selected_candidate'):
            self.chosen_box=(evaluated['selected_candidate']['bbox_px'],im.shape[:2])
        if evaluated['decision']!='selected':
            self.keep_missed(directory,out)
            return {'observation_id':'fg_%03d'%index,'image_sha256':captured['image_sha256'],
                    'pose':captured['pose'],'captured_at_s':captured['captured_at_s'],
                    'target_heading_deg':captured['pose']['body_heading_deg']+captured['pose'].get('waist_yaw_deg',0)+captured['pose']['head_yaw_deg'],
                    **evaluated}
        # For local verifier backends (qwen/none), bypass OpenAI bbox API by feeding the verified
        # candidate's bbox_norm_1000 directly into run_bbox(proposal_json=...) + view_core.plan_view.
        if self.pipeline.config.get('verifier_backend') in ('qwen','none'):
            if self.face_only:return self._direction_only(index,captured,directory,out,evaluated,im.shape)
            return self._plan_local_selected(query,captured,directory,out,evaluated)
        # Only a verified candidate with valid image/turn/candidate_id reaches target geometry planning.
        return super().process_view(query,captured)

    def _direction_only(self,index,captured,directory,out,evaluated,shape):
        """Where the box is, all that a turn to it needs. The pictures and the arm plan of _plan_local_selected cost about 0.9 s of every such look on the robot."""
        self._view_setup()
        import view_core
        view_core.copy_capture(out,directory)   # checks the picture against its record, too
        if json.loads((out/'capture/capture.json').read_text())['image_sha256']!=captured['image_sha256']:
            raise ValueError('staged capture changed before local planning')
        box=[evaluated['bbox_norm_1000'][k]*shape[k[0]=='x']/1000 for k in ('x_min','y_min','x_max','y_max')]
        heading,elevation=self.directions(directory,captured,shape,[box])[0]
        from point_depth import thing_range
        _,vision,calibration,urdf=self._view_setup();chosen=evaluated.get('selected_candidate') or {}
        thing=thing_range(box,(shape[1],shape[0]),json.loads((directory/'capture.json').read_text()),urdf,vision,calibration,chosen.get('class_name'),chosen.get('furniture') or ())
        return {'observation_id':'fg_%03d'%index,'image_sha256':captured['image_sha256'],
                'pose':captured['pose'],'captured_at_s':captured['captured_at_s'],
                'target_heading_deg':heading,'target_elevation_deg':elevation,'support':(thing or {}).get('support'),**evaluated}

    def _plan_local_selected(self,query,captured,directory,out,evaluated):
        capture=json.loads((directory/'capture.json').read_text())
        if capture['image_sha256']!=captured.get('image_sha256'):
            raise ValueError('staged capture changed before local planning')
        app=Path(__file__).resolve().parents[3]
        target_root=app/'experiments/r1_target_control'
        for path in (target_root,app):
            if str(path) not in sys.path:sys.path.insert(0,str(path))
        import view_core
        def option(flag,default):
            return Path(self.args[self.args.index(flag)+1]) if flag in self.args else Path(default)
        bbox_cfg=option('--bbox-config',app/'experiments/r1_object_grounding/p2_bbox_baseline/config.json')
        vision_cfg=option('--vision-config',target_root/'vision_config.json')
        runtime_root=option('--runtime-root',app/'third_party/Happy-Baby-R1-develop')
        control_cfg=target_root/'config.json'
        control,vision,info=view_core.load_setup(control_cfg,vision_cfg,runtime_root)
        view_core.copy_capture(out,directory)
        cap_copy,image=view_core.check_capture(out/'capture',control,info)
        proposal_path=out/'front_gate_proposal.json'
        proposal={'decision':'selected','label':query,'bbox':evaluated['bbox_norm_1000'],
                  'clarification':None,'candidates':[]}
        proposal_path.write_text(json.dumps(proposal,ensure_ascii=False,indent=2)+'\n')
        bbox_dir=out/'bbox'
        run_bbox(image=image,query=query,config=bbox_cfg,output_dir=bbox_dir,proposal_json=proposal_path)
        obs_doc=json.loads((bbox_dir/'observation.json').read_text())
        if obs_doc['source_sha256']!=cap_copy['image_sha256']:
            raise ValueError('local proposal observation mismatch')
        chosen=evaluated.get('selected_candidate') or {}
        summary=view_core.plan_view(out,bbox_dir,cap_copy,image,query,None,vision,control,info,word=chosen.get('class_name'),furniture=chosen.get('furniture') or ())
        (out/'pipeline.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n')
        bbox_res=json.loads((bbox_dir/'result.json').read_text())
        target_heading=captured['pose']['body_heading_deg']
        geom_path=out/'geometry.json'
        if geom_path.is_file():
            geom=json.loads(geom_path.read_text())
            pt=(geom.get('details') or {}).get('approximate_target_waist_xyz_m')
            if pt and len(pt)==3 and all(math.isfinite(v) for v in pt):
                target_heading=captured['pose']['body_heading_deg']+self.body_bearing_deg(pt,capture['state_near_rpc_midpoint_proxy']['q_rad'])
        import cv2
        shape=cv2.imread(str(image)).shape;box=[evaluated['bbox_norm_1000'][k]*shape[k[0]=='x']/1000 for k in ('x_min','y_min','x_max','y_max')]
        elevation=self.directions(directory,captured,shape,[box])[0][1]
        obs_id=bbox_res['observation_id']
        self.plans[obs_id]=out
        return {'observation_id':obs_id,'image_sha256':cap_copy['image_sha256'],
                'pose':captured['pose'],'captured_at_s':captured['captured_at_s'],
                'target_heading_deg':target_heading,'target_elevation_deg':elevation,**evaluated}
