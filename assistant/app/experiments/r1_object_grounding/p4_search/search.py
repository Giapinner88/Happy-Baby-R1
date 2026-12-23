"""Finite search orchestration. Angles in degrees, positive left; heading is unwrapped.
Backend state timestamps use the same monotonic clock as backend.now().
No motor publisher or cloud client in this module.
"""
import math
from concurrent.futures import ThreadPoolExecutor, wait


def validate_config(c):
    positive = ['head_limit_deg','usable_hfov_deg','max_observations','max_duration_s',
                'max_body_travel_deg','settle_samples','settle_timeout_s','body_command_timeout_s','poll_s',
                'state_max_age_s','max_observation_age_s','adapter_timeout_s','head_tolerance_deg','body_tolerance_deg',
                'waist_tolerance_deg','speed_tolerance_deg_s']
    for k in positive:
        if type(c[k]) not in (float,int) or not math.isfinite(c[k]) or c[k] <= 0:
            raise ValueError('invalid '+k)
    for k in ['max_observations','settle_samples']:
        if type(c[k]) is not int: raise ValueError(k+' must be integer')
    if type(c['enable_body']) is not bool: raise ValueError('enable_body must be bool')
    if type(c.get('fast_recenter_without_recapture',False)) is not bool:
        raise ValueError('fast_recenter_without_recapture must be bool')
    if type(c.get('batch_head_capture',False)) is not bool:
        raise ValueError('batch_head_capture must be bool')
    if type(c.get('face_only',False)) is not bool:
        raise ValueError('face_only must be bool')
    if type(c.get('parallel_perception',False)) is not bool:
        raise ValueError('parallel_perception must be bool')
    if type(c.get('early_select_stop',False)) is not bool:
        raise ValueError('early_select_stop must be bool')
    if type(c.get('front_gate',False)) is not bool:
        raise ValueError('front_gate must be bool')
    if type(c.get('current_view_only',False)) is not bool:
        raise ValueError('current_view_only must be bool')
    if type(c.get('recenter_attempts',2)) is not int or not 0<=c.get('recenter_attempts',2)<=4:
        raise ValueError('invalid recenter_attempts')
    step=c.get('recenter_step_deg',60)
    if type(step) not in (int,float) or not math.isfinite(step) or not 0<step<=90:raise ValueError('invalid recenter_step_deg')
    if not 0 <= c['overlap_fraction'] < 1 or not 0 <= c['confirm_iou_min'] <= 1:
        raise ValueError('invalid overlap/IoU')
    for k in ['head_yaws_deg','body_offsets_deg']:
        if not isinstance(c[k],list) or not c[k] or any(type(x) not in (int,float) or not math.isfinite(x) for x in c[k]):
            raise ValueError('invalid '+k)
    if any(abs(x)>c['head_limit_deg'] for x in c['head_yaws_deg']):
        raise ValueError('head scan must respect envelope')
    step=c['usable_hfov_deg']*(1-c['overlap_fraction'])
    if any(b-a>step for a,b in zip(sorted(c['head_yaws_deg']),sorted(c['head_yaws_deg'])[1:])):
        raise ValueError('head scan leaves gaps under configured FOV')
    for pair in c.get('scan_views_deg',[]):
        if len(pair)!=2 or any(type(x) not in (int,float) or not math.isfinite(x) for x in pair) or abs(pair[1])>c['head_limit_deg']:
            raise ValueError('invalid scan_views_deg')


def iou(a,b):
    def area(x): return max(0,x[2]-x[0])*max(0,x[3]-x[1])
    intersection=area([max(a[0],b[0]),max(a[1],b[1]),min(a[2],b[2]),min(a[3],b[3])])
    return intersection/max(1e-12,area(a)+area(b)-intersection)


def direction_off_deg(a,b):
    """Angle between two (heading, elevation) directions; an unknown elevation is left out."""
    turn=(a[0]-b[0]+180)%360-180
    return abs(turn) if a[1] is None or b[1] is None else math.hypot(turn*math.cos(math.radians(b[1])),a[1]-b[1])


class Finished(Exception):
    def __init__(self,status,reason=None,action=None):
        self.status=status;self.reason=reason;self.action=action


class Search:
    """Backend: now/sleep/state, move_head/move_body/stop/rest_arms,
    observe(query), act(observation), cancelled(). observe returns selected/ask/not_found,
    observation_id, image_sha256, pose, and selected requires bbox+identity_key.
    act must re-use this exact observation for existing bbox/head/arm pipeline.
    """
    def __init__(self,backend,config,emit=lambda event:None):
        validate_config(config)
        self.b=backend; self.c=config; self.emit=emit; self.events=[]; self.views=[]
        self.seen=set(); self.count=0; self.capture_count=0; self.travel=0; self.start=backend.now()
        self.pending=None; self.head_moves=[]; self.scan_head_moves=[]
        self.front_gate_decisions=[]; self.verifier_calls=0; self.verifier_skipped=0; self.detector_calls=0

    def log(self,state,**data):
        event={'time_s':self.b.now()-self.start,'state':state,**data}
        self.events.append(event);self.emit(event)

    def check(self):
        if self.b.cancelled(): raise InterruptedError('cancelled')
        if self.b.now()-self.start > self.c['max_duration_s']: raise TimeoutError('search deadline')

    def state(self):
        self.check();s=self.b.state()
        keys=['head_yaw_deg','body_heading_deg','head_speed_deg_s','body_speed_deg_s',
              'waist_yaw_deg','waist_speed_deg_s','time_s']
        if any(not math.isfinite(s[k]) for k in keys):raise ValueError('nonfinite state')
        age=self.b.now()-s['time_s']
        if not 0<=age<=self.c['state_max_age_s']:raise TimeoutError('stale state')
        return s

    def settle(self,head,body):
        begin=self.b.now();good=0;last=None;last_log=-float('inf');diagnostic=None
        while self.b.now()-begin<=self.c['settle_timeout_s']:
            s=self.state()
            # Repeated reads of the same packet do not count as fresh samples.
            if s['time_s'] != last:
                last=s['time_s']
                ok=(abs(s['head_yaw_deg']-head)<=self.c['head_tolerance_deg'] and
                    (body is None or abs(s['body_heading_deg']-body)<=self.c['body_tolerance_deg']) and
                    abs(s['waist_yaw_deg'])<=self.c['waist_tolerance_deg'] and
                    max(abs(s['head_speed_deg_s']),abs(s['body_speed_deg_s']),abs(s['waist_speed_deg_s']))<=self.c['speed_tolerance_deg_s'])
                good=good+1 if ok else 0
                diagnostic={'head_target_deg':head,'body_target_deg':body,
                    'head_actual_deg':s['head_yaw_deg'],'body_actual_deg':s['body_heading_deg'],
                    'head_error_deg':s['head_yaw_deg']-head,'body_error_deg':None if body is None else s['body_heading_deg']-body,
                    'head_speed_deg_s':s['head_speed_deg_s'],'body_speed_deg_s':s['body_speed_deg_s'],
                    'waist_yaw_deg':s['waist_yaw_deg'],'waist_speed_deg_s':s['waist_speed_deg_s'],
                    'consecutive_good_samples':good}
                if self.b.now()-last_log>=.5:
                    self.log('SETTLE_SAMPLE',**diagnostic);last_log=self.b.now()
                if good>=self.c['settle_samples']:return s
            self.b.sleep(self.c['poll_s'])
        self.log('SETTLE_TIMEOUT',last_sample=diagnostic,head_target_deg=head,body_target_deg=body)
        if (diagnostic and abs(diagnostic['head_error_deg'])>self.c['head_tolerance_deg']
                and abs(diagnostic['head_speed_deg_s'])<=self.c['speed_tolerance_deg_s']):
            raise TimeoutError('head target not tracking; check START upper-body authority and UTL1 receiver; last sample='+str(diagnostic))
        raise TimeoutError('motion did not settle; last sample='+str(diagnostic))

    def turn_body(self,target,head=None):
        """Send one bounded yaw goal, then use the stationary measured IMU yaw. head: turn the head to it at the same time and keep it."""
        actual=self.state()['body_heading_deg']
        self.check()
        delta=target-actual
        command=actual+max(-180,min(180,delta))
        if self.travel+abs(command-actual)>self.c['max_body_travel_deg']:
            raise TimeoutError('body travel budget')
        self.log('BODY_TURN_COMMAND',from_heading_deg=actual,target_heading_deg=command)
        self.b.move_body(command)
        if head is not None:self._move_head(head,scan=True)
        began=self.b.now();reached=False
        while self.b.now()-began<=self.c['body_command_timeout_s']:
            s=self.state()
            if abs(s['body_heading_deg']-command)<=4.5:
                reached=True;break
            self.b.sleep(self.c['poll_s'])
        self.b.stop() if head is None else self.b.stop_body()   # stop also gives the head back
        stationary=self.settle(head or 0,None)
        new_actual=stationary['body_heading_deg']
        progress=abs(new_actual-actual)
        self.travel+=progress
        self.log('BODY_TURN_RESULT',requested_heading_deg=command,actual_heading_deg=new_actual,
                 measured_progress_deg=progress,reached_window=reached)
        if not reached or progress<1 and abs(command-actual)>6:   # a turn of 5 deg may end after the first half degree
            raise TimeoutError('body turn did not make sufficient progress')
        return new_actual

    def capture_staged(self,head,body,settled=False):
        if not settled:self.settle(head,body)
        self.check()
        captured=self.b.capture_view();self.capture_count+=1
        pose=captured['pose'];stamp=captured['captured_at_s']
        if not all(math.isfinite(x) for x in (stamp,pose['time_s'],pose['head_yaw_deg'],pose['body_heading_deg'])):
            raise ValueError('nonfinite staged capture pose')
        if not 0<=self.b.now()-stamp<=self.c['max_observation_age_s']:
            raise ValueError('staged capture expired')
        if abs(stamp-pose['time_s'])>self.c['state_max_age_s']:
            raise ValueError('stale staged capture pose')
        if abs(pose['head_yaw_deg']-head)>self.c['head_tolerance_deg'] or abs(pose['body_heading_deg']-body)>self.c['body_tolerance_deg']:
            raise ValueError('staged capture differs from settled pose')
        self.log('CAPTURED_VIEW',head_yaw_deg=head,body_heading_deg=body,
                 image_sha256=captured.get('image_sha256'))
        return captured

    def observe(self,query,head,body,captured=None):
        if captured is None:self.settle(head,body)
        self.check()
        if self.count>=self.c['max_observations']:raise TimeoutError('observation budget')
        o=self.b.process_view(query,captured) if captured is not None else self.b.observe(query)
        return self.accept_observation(o,head,body,captured)

    def _move_head(self,yaw,*,scan=False):
        self.head_moves.append(yaw)
        if scan:self.scan_head_moves.append(yaw)
        return self.b.move_head(yaw)

    def accept_observation(self,o,head,body,captured=None):
        """Validate worker results on the motion/orchestration thread only."""
        self.count+=1;self.check()
        if o.get('cancelled') is True:raise InterruptedError('cancelled')
        if o.get('verifier_called') is True:self.verifier_calls+=1
        elif o.get('verifier_status')=='skipped':self.verifier_skipped+=1
        if 'gate_status' in o and o.get('gate_status') not in ('unassessable','cancelled'):
            self.detector_calls+=1
        if o['observation_id'] in self.seen:raise ValueError('reused observation ID')
        self.seen.add(o['observation_id'])
        if not o.get('image_sha256'):raise ValueError('missing image hash')
        pose=o['pose'];captured_at=o['captured_at_s']
        if not all(math.isfinite(x) for x in [captured_at,pose['time_s'],pose['head_yaw_deg'],pose['body_heading_deg']]):
            raise ValueError('nonfinite observation pose')
        age=self.b.now()-captured_at
        if not 0<=age<=self.c['max_observation_age_s']:raise ValueError('expired observation')
        if abs(captured_at-pose['time_s'])>self.c['state_max_age_s']:raise ValueError('stale capture pose')
        if captured is not None and (o['image_sha256']!=captured.get('image_sha256') or
                                     abs(captured_at-captured['captured_at_s'])>self.c['state_max_age_s']):
            raise ValueError('processed view differs from staged capture')
        current=self.state()
        if (captured is None and abs(current['head_yaw_deg']-head)>self.c['head_tolerance_deg']) or abs(current['body_heading_deg']-body)>self.c['body_tolerance_deg']:
            raise ValueError('robot moved during perception')
        if abs(pose['head_yaw_deg']-head)>self.c['head_tolerance_deg'] or abs(pose['body_heading_deg']-body)>self.c['body_tolerance_deg']:
            raise ValueError('capture pose differs from settled pose')
        if o['decision'] not in ['selected','ask','not_found']:raise ValueError('invalid decision')
        if o['decision']=='selected':
            box=o['bbox']
            if len(box)!=4 or not all(math.isfinite(x) for x in box) or not (0<=box[0]<box[2]<=1 and 0<=box[1]<box[3]<=1) or not o.get('identity_key'):
                raise ValueError('invalid selected target')
        bearing=pose['head_yaw_deg']+pose['body_heading_deg']
        self.views.append({'observation_id':o['observation_id'],'bearing_deg':bearing,
                           'interval_deg':[bearing-self.c['usable_hfov_deg']/2,bearing+self.c['usable_hfov_deg']/2]})
        self.log('OBSERVATION',observation=o)
        return o

    def parallel_round(self,query,body,heads=None):
        """Only perception runs in workers; camera/motion and validation stay serial.

        Each worker owns a captured image and its recorded pose. All workers are
        joined before any action/body rotation, including cancellation/failure.
        Capture order determines selection, never network completion order.
        """
        head_list=self.c['head_yaws_deg'] if heads is None else list(heads)
        jobs=[]
        early=self.c.get('early_select_stop',False)
        with ThreadPoolExecutor(max_workers=2) as pool:
            for head in head_list:
                self.check()
                if early and self.earlier_view_decided(jobs,len(head_list)):break
                if self.count+len(jobs)>=self.c['max_observations']:
                    raise TimeoutError('observation budget')
                self.log('HEAD_SCAN',target_yaw_deg=head);self._move_head(head,scan=True)
                self.settle(head,body)
                # Perception of an earlier view may finish while the head settles.
                if early and self.earlier_view_decided(jobs):break
                captured=self.capture_staged(head,body,settled=True)
                self.log('PERCEPTION_SUBMITTED',image_sha256=captured['image_sha256'],head_yaw_deg=head)
                jobs.append((head,captured,pool.submit(self.b.process_view,query,captured)))
            observations=[]
            for head,captured,future in jobs:
                while not future.done():
                    self.check()
                    # Keep the adapter lease alive without issuing motion.
                    self.state();wait([future],timeout=self.c['poll_s'])
                observations.append(self.accept_observation(future.result(),head,body,captured))
        return observations

    def earlier_view_decided(self,jobs,total=None):
        """True when a finished earlier view already selected a target or asks to clarify.

        Skips only views that were not captured yet; every submitted view is still joined and
        validated, in capture order, before any action. Failed workers are left to the join.
        """
        planned=len(self.c['head_yaws_deg']) if total is None else total
        for head,captured,future in jobs:
            if not future.done() or future.exception() is not None:continue
            decision=future.result().get('decision')
            if decision in ('selected','ask'):
                self.log('EARLY_SELECT_STOP',decided_head_yaw_deg=head,decision=decision,
                         skipped_views=planned-len(jobs))
                return True
        return False

    def engage(self,query,observation):
        if not self.c.get('face_only',False):return self.point_or_recenter(query,observation)
        action=self.face_target(observation)
        return dict(action,look=self.confirm_faced(query,action))

    def confirm_faced(self,query,action):
        """One more look at head 0 for the walk, which starts from exactly this object: same direction, not just the same words."""
        chosen,tolerance=(action['target_heading_deg'],action['target_elevation_deg']),self.c['same_object_deg']
        self.b.expected={'heading_deg':chosen[0],'elevation_deg':chosen[1],'tolerance_deg':tolerance,'required':True}
        for attempt in range(2):
            self.settle(0,None)
            seen=self.capture_staged(0,self.state()['body_heading_deg'])
            o=self.observe(query,0,seen['pose']['body_heading_deg'],seen)
            if o['decision']=='ask':raise Finished('needs_clarification',o.get('clarification'))
            off=None if o['decision']!='selected' else direction_off_deg((o['target_heading_deg'],o.get('target_elevation_deg')),chosen)
            self.log('CONFIRM_FACED',attempt=attempt+1,decision=o['decision'],off_deg=off)
            if off is not None and off<=tolerance:
                return {'image':seen.get('capture_dir') and seen['capture_dir']+'/frame.jpg','image_sha256':o['image_sha256'],'bbox':o['bbox'],
                        'captured_at_s':o['captured_at_s'],'target_heading_deg':o['target_heading_deg']}
        raise Finished('target_lost_after_recenter','Mình quay lại nhìn thì chưa thấy chắc vật đó, bạn chỉ lại giúp mình nhé.')

    def face_target(self,observation):
        """Approach hand-off: arms rested, head centred, body turned to the target heading (measured yaw loop)."""
        heading=observation.get('target_heading_deg')
        if heading is None or not math.isfinite(heading):raise ValueError('target heading unavailable for facing')
        self.check();self.log('FACE_TARGET',observation_id=observation['observation_id'],target_heading_deg=heading)
        self.b.rest_arms();self.b.move_head(0)
        body=self.settle(0,None)['body_heading_deg']
        delta=(heading-body+180)%360-180
        if abs(delta)>self.c.get('face_tolerance_deg',5):
            if not self.c['enable_body']:raise Finished('needs_body_turn','Đã thấy vật nhưng cần bật xoay thân để quay về phía vật.')
            body=self.turn_body(body+delta)
        residual=(heading-body+180)%360-180
        self.log('FACED',body_heading_deg=body,residual_deg=residual)
        return {'status':'faced','target_heading_deg':heading,'body_heading_deg':body,'residual_deg':residual,
                'target_elevation_deg':observation.get('target_elevation_deg'),'observation_id':observation['observation_id'],'bbox':observation.get('bbox')}

    def point_or_recenter(self,query,observation):
        for attempt in range(self.c.get('recenter_attempts',2)+1):
            self.check();self.log('LOOK_AND_POINT',observation_id=observation['observation_id'])
            try:return self.b.act(observation)
            except ValueError as exc:
                if 'unreachable_head' not in str(exc):raise
                self.log('TARGET_OUTSIDE_HEAD_RANGE',reason=str(exc))
            heading=observation.get('target_heading_deg')
            if heading is None:return None  # Legacy/replay adapter: retain scan behavior.
            if not self.c['enable_body']:
                raise Finished('needs_body_turn','Đã thấy vật nhưng cần bật xoay thân để hướng đầu và chỉ tay tới vật.')
            if attempt>=self.c.get('recenter_attempts',2):
                raise Finished('target_unreachable','Đã thấy vật nhưng chưa đưa được mục tiêu vào tầm đầu sau khi xoay thân.')
            if not math.isfinite(heading):raise ValueError('nonfinite target heading')
            body=self.state()['body_heading_deg']
            delta=(heading-body+180)%360-180
            step=self.c.get('recenter_step_deg',60)
            target=body+max(-step,min(step,delta))
            travel=abs(target-body)
            if travel<self.c['body_tolerance_deg']:
                raise Finished('target_unreachable','Hướng ngang đã phù hợp nhưng tư thế đầu vẫn ngoài tầm; cần kiểm tra độ cao vật hoặc mapping camera.')
            if self.travel+travel>self.c['max_body_travel_deg']:raise TimeoutError('body travel budget')
            self.b.rest_arms();self.b.move_head(0);self.settle(0,body)
            self.log('TARGET_RECENTER',attempt=attempt+1,target_heading_deg=target,source_observation_id=observation['observation_id'])
            actual=self.turn_body(target)
            if self.c.get('fast_recenter_without_recapture',False) and hasattr(self.b,'act_after_turn'):
                self.log('FAST_RECENTER_POINT',source_observation_id=observation['observation_id'],
                         measured_heading_deg=actual)
                try:return self.b.act_after_turn(observation,actual)
                except ValueError as exc:
                    if 'unreachable_head' not in str(exc):raise
                    self.log('FAST_RECENTER_NEEDS_MORE_TURN',reason=str(exc))
                    continue
            # The slower path acquires a new view after rotation.
            first=self.observe(query,0,actual)
            if first['decision']=='ask':raise Finished('needs_clarification',first.get('clarification'))
            if first['decision']!='selected':raise Finished('target_lost_after_recenter','Chưa thấy lại vật sau khi xoay thân; vui lòng mô tả lại mục tiêu.')
            second=self.observe(query,0,actual)
            if second['decision']=='ask':raise Finished('needs_clarification',second.get('clarification'))
            if second['decision']!='selected' or first['identity_key']!=second.get('identity_key') or iou(first['bbox'],second['bbox'])<self.c['confirm_iou_min']:
                raise Finished('target_lost_after_recenter','Chưa xác nhận ổn định mục tiêu sau khi xoay thân.')
            observation=second

    def _front_gate_check(self,query,body):
        """Capture head=0 synchronously and hold head still until perception finishes."""
        cur=self.state()
        if abs(cur['head_yaw_deg'])>self.c['head_tolerance_deg']:
            self.log('CENTER_HEAD');self._move_head(0,scan=False)
        self.settle(0,body)
        if hasattr(self.b,'capture_view') and hasattr(self.b,'process_view'):
            captured=self.capture_staged(0,body,settled=True)
            self.log('FRONT_HEAD_HELD',head_yaw_deg=0,body_heading_deg=body,image_sha256=captured['image_sha256'])
            obs=self.observe(query,0,body,captured)
        else:
            self.log('FRONT_HEAD_HELD',head_yaw_deg=0,body_heading_deg=body)
            obs=self.observe(query,0,body)
        rec={'head_yaw_deg':0,'body_heading_deg':body,'decision':obs['decision'],
             'gate_status':obs.get('gate_status'),'verifier_status':obs.get('verifier_status'),
             'verifier_called':obs.get('verifier_called'),'selected_id':obs.get('selected_id'),
             'image_sha256':obs.get('image_sha256'),'turn_id':obs.get('turn_id'),
             'detector_ms':obs.get('detector_ms'),'verifier_ms':obs.get('verifier_ms')}
        self.front_gate_decisions.append(rec)
        self.log('FRONT_GATE_DECISION',**rec)
        return obs

    def gated_scan(self,query,initial,current_only=False):
        """The front view, then the left and the right one with body and head turned together: about 360 deg in three pictures.

        In each picture YOLO proposes and the verifier decides. Raises Finished at the first view with the object; returns when no
        view has it. Without body turns only the head looks left and right. A view the verifier could not judge is not an empty view:
        the search then fails instead of saying that the object is not here."""
        unjudged=[]
        def handle(o):
            if o.get('verifier_status') in ('timeout','unavailable','error'):unjudged.append(o['verifier_status'])
            if o['decision']=='ask':
                self.pending=o if len(o.get('candidates',[]))==2 else None
                raise Finished('needs_clarification',o.get('clarification'))
            if o['decision']=='selected' and not current_only:
                action=self.engage(query,o)
                if action is not None:raise Finished('found',action=action)
        front=self._front_gate_check(query,initial);handle(front)
        if current_only:
            if unjudged:raise RuntimeError('verifier '+unjudged[0])
            if front['decision']=='selected':
                raise Finished('found',reason=front.get('reason'),
                               action={'status':'observed_front','observation_id':front['observation_id'],
                                       'selected_id':front.get('selected_id'),'bbox':front.get('bbox'),
                                       'motor_commands_sent':False})
            raise Finished('not_found_in_observed_views',
                           front.get('reason') or 'Mình chưa thấy vật phù hợp trong khung hình trước mặt.')
        views=self.c['scan_views_deg'] if self.c['enable_body'] else [[None,h] for h in self.c['head_yaws_deg']]
        for offset,head in views:
            self.check();self.log('SCAN_VIEW',body_offset_deg=offset,head_yaw_deg=head)
            if offset is None:self._move_head(head,scan=True);body=self.settle(head,None)['body_heading_deg']
            else:body=self.turn_body(initial+offset,head)
            handle(self.observe(query,head,body,self.capture_staged(head,body,settled=True)))
        if unjudged:raise RuntimeError('verifier '+unjudged[0])
        self.log('SCAN_ROUND_RESULT',decision='not_found',views_processed=1+len(views))

    def run(self,query):
        status='failed';action=None;reason=None
        try:
            self.check();self.log('REST_ARMS');self.b.rest_arms();initial=self.state()['body_heading_deg'];body=initial
            use_gate=self.c.get('front_gate',False)
            current_only=self.c.get('current_view_only',False)
            if use_gate:self.gated_scan(query,initial,current_only)
            offsets=[] if use_gate else [0]+(self.c['body_offsets_deg'] if self.c['enable_body'] else [])
            for offset in offsets:
                self.check();target=initial+offset
                if offset!=0:
                    self.log('CENTER_HEAD');self._move_head(0,scan=False);self.settle(0,body)
                    travel=abs(target-body)
                    if self.travel+travel>self.c['max_body_travel_deg']:raise TimeoutError('body travel budget')
                    self.log('BODY_TURN',target_heading_deg=target)
                    body=self.turn_body(target)
                round_heads=self.c['head_yaws_deg']
                if self.c.get('parallel_perception',False):
                    observations=self.parallel_round(query,body,round_heads)
                    for o in observations:
                        if o['decision']=='ask':
                            self.pending=o if len(o.get('candidates',[]))==2 else None
                            raise Finished('needs_clarification',o.get('clarification'))
                    for o in observations:
                        if o['decision']!='selected':continue
                        action=self.engage(query,o)
                        if action is not None:raise Finished('found',action=action)
                    self.log('SCAN_ROUND_RESULT',body_offset_deg=offset,decision='not_found',
                             views_processed=len(observations))
                    continue
                if self.c.get('batch_head_capture',False):
                    if not all(hasattr(self.b,name) for name in ('capture_view','process_view')):
                        raise ValueError('backend does not support staged capture')
                    staged=[]
                    for head in round_heads:
                        self.log('HEAD_SCAN',target_yaw_deg=head);self._move_head(head,scan=True)
                        staged.append((head,self.capture_staged(head,body)))
                    self.log('PROCESS_STAGED_VIEWS',capture_count=len(staged))
                    for head,captured in staged:
                        o=self.observe(query,head,body,captured)
                        if o['decision']=='ask':
                            self.pending=o if len(o.get('candidates',[]))==2 else None
                            raise Finished('needs_clarification',o.get('clarification'))
                        if o['decision']!='selected':continue
                        action=self.engage(query,o)
                        if action is not None:raise Finished('found',action=action)
                    self.log('SCAN_ROUND_RESULT',body_offset_deg=offset,decision='not_found',
                             views_processed=len(staged))
                    continue
                for head in round_heads:
                    self.log('HEAD_SCAN',target_yaw_deg=head);self._move_head(head,scan=True)
                    o=self.observe(query,head,body)
                    if o['decision']=='ask':
                        self.pending=o if len(o.get('candidates',[]))==2 else None
                        raise Finished('needs_clarification',o.get('clarification'))
                    if o['decision']!='selected':continue
                    # Confirm from the same settled viewpoint: IoU is meaningful here.
                    # Do not compare pixel boxes across head/body rotations.
                    self.log('CONFIRM',candidate=o['observation_id'])
                    confirm=self.observe(query,head,body)
                    if confirm['decision']=='ask':raise Finished('needs_clarification',confirm.get('clarification'))
                    if confirm['decision']!='selected' or confirm['identity_key']!=o['identity_key'] or iou(confirm['bbox'],o['bbox'])<self.c['confirm_iou_min']:
                        self.log('CONFIRM_REJECTED');continue
                    action=self.engage(query,confirm)
                    if action is None:continue
                    raise Finished('found',action=action)
                self.log('SCAN_ROUND_RESULT',body_offset_deg=offset,decision='not_found',
                         views_processed=len(round_heads))
            status='not_found_in_observed_views'
        except Finished as done:status=done.status;reason=done.reason;action=done.action
        except InterruptedError as exc:status='cancelled';reason=str(exc)
        except Exception as exc:status='failed';reason=type(exc).__name__+': '+str(exc)
        finally:
            # Stop is attempted for every exit, including errors/cancel; never masks evidence.
            try:self.b.stop();self.log('STOP')
            except Exception as exc:
                self.log('STOP_FAILED',error=str(exc));status='failed';reason='stop failed: '+str(exc)
        return self.result(status,reason,action)

    def coverage_summary(self):
        intervals=[]
        for view in self.views:
            low,high=view['interval_deg'];width=high-low
            if width>=360:return {'observed_intervals_deg':[[0,360]],'unobserved_intervals_deg':[]}
            low=low%360;high=low+width
            intervals.extend([[low,min(high,360)]]+([[0,high-360]] if high>360 else []))
        merged=[]
        for low,high in sorted(intervals):
            if merged and low<=merged[-1][1]:merged[-1][1]=max(merged[-1][1],high)
            else:merged.append([low,high])
        gaps=[];end=0
        for low,high in merged:
            if low>end:gaps.append([end,low])
            end=high
        if end<360:gaps.append([end,360])
        return {'observed_intervals_deg':merged,'unobserved_intervals_deg':gaps}

    def result(self,status,reason,action):
        return {'status':status,'reason':reason,'action':action,'observations':self.count,
                'pending_candidates':self.pending,
                'captures':self.capture_count,
                'head_moves_deg':list(self.head_moves),
                'head_turn_count':len(self.head_moves),
                'scan_head_turn_count':len(self.scan_head_moves),
                'front_gate':{'enabled':bool(self.c.get('front_gate',False)),
                              'current_view_only':bool(self.c.get('current_view_only',False)),
                              'detector_calls':self.detector_calls,
                              'verifier_calls':self.verifier_calls,
                              'verifier_skipped':self.verifier_skipped,
                              'decisions':list(self.front_gate_decisions)},
                'body_travel_deg':self.travel,'coverage':self.views,'angular_coverage':self.coverage_summary(),
                'coverage_assumed_fov':True,'hardware_validated':False}
