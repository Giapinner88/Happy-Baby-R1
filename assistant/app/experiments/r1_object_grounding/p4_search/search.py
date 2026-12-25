"""Finite search orchestration. Angles in degrees, positive left; heading is unwrapped.
Backend state timestamps use the same monotonic clock as backend.now().
No motor publisher or cloud client in this module.
"""
import math
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor, wait


# Only a side of the robot, at the end of the words: "bên phải cái bàn" is a side of the table.
_SIDE=re.compile(r"(?:(?:bên|phía|tay) (phải|trái)(?: (?:của )?(?:bạn|robot|em))?|on (?:the|your) (right|left))"
                 r"(?: (?:đấy|ấy|đó|kia|này|nhé|nha|đi|với|giúp|ạ))*$")


# Also a place seen from the robot, but no side: both turned pictures reach behind it.
_AROUND=re.compile(r"(?:(?:sau|trước) (?:lưng|mặt)|(?:phía|đằng) (?:sau|trước))(?: (?:của )?(?:bạn|robot|em|mình))?"
                   r"(?: (?:đấy|ấy|đó|kia|này|nhé|nha|đi|với|giúp|ạ))*$")


# Behind the robot, with what may stand before it: "cái ghế ở đằng sau". "Sau lưng mình" is the back of the person, "sau cái bàn" is at the table.
_BEHIND=re.compile(r"(?:\s+(?:nằm|ở|phía|đằng|bên|tít))*\s+(?:sau lưng|(?<=phía )sau|(?<=đằng )sau|(?<=bên )sau|sau(?= (?:bạn|robot|em)\b))(?: (?:của )?(?:bạn|robot|em))?"
                   r"(?: (?:đấy|ấy|đó|kia|này|nhé|nha|đi|với|giúp|ạ))*$|\s+behind (?:you|the robot)$")
SIDE_FROM_DEG=30    # nearer to straight ahead than this is "in front", not "on the left"
BEHIND_FROM_DEG=90


def without_behind(query):
    """The thing alone when the person said that it is behind the robot ("cái ghế sau lưng bạn"), else None."""
    words=' '.join(re.findall(r'\w+',unicodedata.normalize('NFC',query).lower()))
    found=_BEHIND.search(words)
    return words[:found.start()] if found else None


def in_place(side,initial):
    """Whether a heading lies where the person said. side: 1 left, -1 right, 0 behind the robot as it stood at heading `initial`."""
    def there(heading):
        off=(heading-initial+180)%360-180
        return off*side>=SIDE_FROM_DEG if side else abs(off)>=BEHIND_FROM_DEG
    return there


def seen_from_robot(query):
    """True when the place in the request is only a direction from the robot, not a place next to another thing."""
    words=' '.join(re.findall(r'\w+',unicodedata.normalize('NFC',query).lower()))
    return bool(_SIDE.search(words) or _AROUND.search(words))


def named_side(query):
    """1 for the left of the robot, -1 for its right, 0 when the person named no side."""
    side=_SIDE.search(' '.join(re.findall(r'\w+',unicodedata.normalize('NFC',query).lower())))
    return 0 if side is None else 1 if (side[1] or side[2]) in ('trái','left') else -1


def named_side_first(query,views):
    """The same views, those on the side that the person named first. Positive angles are left."""
    sign=named_side(query)
    if not sign:return list(views)
    return sorted(views,key=lambda view:((view[0] or 0)+view[1])*sign<0)   # stable: the order within a side stays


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
    # kHeadYawMin and kHeadYawMax of the controller, which clamps in silence: a view beyond them never settles and ends the search.
    low,high=c.get('head_yaw_range_deg',[-c['head_limit_deg'],c['head_limit_deg']])
    if not -90<=low<0<high<=90:raise ValueError('invalid head_yaw_range_deg')
    views=c.get('scan_views_deg',[])+c.get('waist_views_deg',[])
    for head in c['head_yaws_deg']+[pair[1] for pair in views if isinstance(pair,(list,tuple)) and len(pair)==2 and type(pair[1]) in (int,float)]:
        if not max(low,-c['head_limit_deg'])<=head<=min(high,c['head_limit_deg']):
            raise ValueError('the head cannot turn to %s deg, only %s to %s' % (head,low,high))
    step=c['usable_hfov_deg']*(1-c['overlap_fraction'])
    if any(b-a>step for a,b in zip(sorted(c['head_yaws_deg']),sorted(c['head_yaws_deg'])[1:])):
        raise ValueError('head scan leaves gaps under configured FOV')
    for pair in c.get('scan_views_deg',[]):
        if len(pair)!=2 or any(type(x) not in (int,float) or not math.isfinite(x) for x in pair) or abs(pair[1])>c['head_limit_deg']:
            raise ValueError('invalid scan_views_deg')
    if c.get('scan_mode','body_steps') not in ('waist','body_steps'):raise ValueError('invalid scan_mode')
    if c.get('scan_mode')=='waist':
        limit,views=c.get('waist_limit_deg'),c.get('waist_views_deg')
        if type(limit) not in (int,float) or not 0<limit<=95:raise ValueError('invalid waist_limit_deg')
        if not views or any(len(p)!=2 or any(type(x) not in (int,float) or not math.isfinite(x) for x in p)
                            or abs(p[0])>limit or abs(p[1])>c['head_limit_deg'] for p in views):
            raise ValueError('invalid waist_views_deg')


def iou(a,b):
    def area(x): return max(0,x[2]-x[0])*max(0,x[3]-x[1])
    intersection=area([max(a[0],b[0]),max(a[1],b[1]),min(a[2],b[2]),min(a[3],b[3])])
    return intersection/max(1e-12,area(a)+area(b)-intersection)


STILL_TRIES=3   # pictures of one view, when the robot still moved during the ones before
STILL_S=.1   # a robot found still so short ago needs no second check before the picture
CUT_SCORE,EDGE_1000=.2,2   # a cut-off thing at the picture edge counts from this score; how near the edge, in 1/1000 of the width


def direction_off_deg(a,b):
    """Angle between two (heading, elevation) directions; an unknown elevation is left out."""
    turn=(a[0]-b[0]+180)%360-180
    return abs(turn) if a[1] is None or b[1] is None else math.hypot(turn*math.cos(math.radians(b[1])),a[1]-b[1])


class RobotMoved(ValueError):
    """The picture does not belong to one standing pose. Another one may be taken; this one is never used."""


class Finished(Exception):
    def __init__(self,status,reason=None,action=None):
        self.status=status;self.reason=reason;self.action=action


class Search:
    """Backend: now/sleep/state, move_head/move_body/stop/rest_arms,
    observe(query), act(observation), cancelled(). observe returns selected/ask/not_found,
    observation_id, image_sha256, pose, and selected requires bbox+identity_key.
    act must re-use this exact observation for existing bbox/head/arm pipeline.
    """
    second=None   # the first view with a thing that will do when no view has a better one
    def __init__(self,backend,config,emit=lambda event:None):
        validate_config(config)
        self.b=backend; self.c=config; self.emit=emit; self.events=[]; self.views=[]
        self.seen=set(); self.count=0; self.capture_count=0; self.travel=0; self.start=backend.now()
        self.similar=False; self.pending=self.target=self.shown=None; self.head_moves=[]; self.scan_head_moves=[]; self.arms_rested=False
        self.still=(-math.inf,0,0)   # when settle() last found the robot still, with which head and waist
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

    def settle(self,head,body,waist=0):
        begin=self.b.now();good=0;last=None;last_log=-float('inf');diagnostic=None
        while self.b.now()-begin<=self.c['settle_timeout_s']:
            s=self.state()
            # Repeated reads of the same packet do not count as fresh samples.
            if s['time_s'] != last:
                last=s['time_s']
                ok=(abs(s['head_yaw_deg']-head)<=self.c['head_tolerance_deg'] and
                    (body is None or abs(s['body_heading_deg']-body)<=self.c['body_tolerance_deg']) and
                    abs(s['waist_yaw_deg']-waist)<=self.c['waist_tolerance_deg'] and
                    max(abs(s['head_speed_deg_s']),abs(s.get('head_pitch_speed_deg_s',0.)),abs(s['body_speed_deg_s']),abs(s['waist_speed_deg_s']))<=self.c['speed_tolerance_deg_s'])
                good=good+1 if ok else 0
                diagnostic={'head_target_deg':head,'body_target_deg':body,
                    'head_actual_deg':s['head_yaw_deg'],'body_actual_deg':s['body_heading_deg'],
                    'head_error_deg':s['head_yaw_deg']-head,'body_error_deg':None if body is None else s['body_heading_deg']-body,
                    'head_speed_deg_s':s['head_speed_deg_s'],'body_speed_deg_s':s['body_speed_deg_s'],
                    'waist_target_deg':waist,'waist_yaw_deg':s['waist_yaw_deg'],'waist_speed_deg_s':s['waist_speed_deg_s'],
                    'consecutive_good_samples':good}
                if self.b.now()-last_log>=.5:
                    self.log('SETTLE_SAMPLE',**diagnostic);last_log=self.b.now()
                if good>=self.c['settle_samples']:self.still=(self.b.now(),head,waist);return s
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
            raise RobotMoved('staged capture differs from settled pose')
        self.log('CAPTURED_VIEW',head_yaw_deg=head,body_heading_deg=body,
                 image_sha256=captured.get('image_sha256'))
        return captured

    def observe(self,query,head,body,captured=None):
        if captured is None:self.settle(head,body)
        self.check()
        if self.count>=self.c['max_observations']:raise TimeoutError('observation budget')
        o=self.b.process_view(query,captured) if captured is not None else self.b.observe(query)
        return self.accept_observation(o,head,body,captured)

    def look_still(self,query,head,body,waist=0,captured=None):
        """(observation, its picture, body heading) from a standing robot. A picture during which the robot still moved is thrown away and
        taken again once it stands: after a walk the body may turn on for a second. The tolerances stay, and STILL_TRIES pictures are the limit."""
        for attempt in range(1,STILL_TRIES+1):
            try:
                if captured is None:captured=self.capture_staged(head,body,settled=True)
                return self.observe(query,head,body,captured),captured,body
            except RobotMoved as exc:
                self.log('PICTURE_REFUSED',attempt=attempt,reason=str(exc),body_target_deg=body,body_actual_deg=self.state()['body_heading_deg'])
                if attempt==STILL_TRIES:raise
            captured=None;body=self.settle(head,None,waist)['body_heading_deg']

    def _move_head(self,yaw,*,scan=False):
        self.head_moves.append(yaw)
        if scan:self.scan_head_moves.append(yaw)
        return self.b.move_head(yaw)

    def accept_observation(self,o,head,body,captured=None):
        """Validate worker results on the motion/orchestration thread only."""
        self.count+=1;self.check();self.similar|=o.get('similar') is True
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
            raise RobotMoved('robot moved during perception')
        if abs(pose['head_yaw_deg']-head)>self.c['head_tolerance_deg'] or abs(pose['body_heading_deg']-body)>self.c['body_tolerance_deg']:
            raise RobotMoved('capture pose differs from settled pose')
        if o['decision'] not in ['selected','ask','not_found']:raise ValueError('invalid decision')
        if o['decision']=='selected':
            box=o['bbox']
            if len(box)!=4 or not all(math.isfinite(x) for x in box) or not (0<=box[0]<box[2]<=1 and 0<=box[1]<box[3]<=1) or not o.get('identity_key'):
                raise ValueError('invalid selected target')
        if 'waist_yaw_deg' in pose and abs(current['waist_yaw_deg']-pose['waist_yaw_deg'])>self.c['waist_tolerance_deg']:
            raise RobotMoved('waist moved during perception')
        bearing=pose['head_yaw_deg']+pose['body_heading_deg']+pose.get('waist_yaw_deg',0)
        self.views.append({'observation_id':o['observation_id'],'bearing_deg':bearing,
                           'interval_deg':[bearing-self.c['usable_hfov_deg']/2,bearing+self.c['usable_hfov_deg']/2]})
        self.log('OBSERVATION',observation=o);self.shown=captured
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
        if not self.c.get('face_only',False):
            # For an order to walk there next. Known before the arm moves: that order often comes while it still points.
            self.target={'heading_deg':observation.get('target_heading_deg'),'elevation_deg':observation.get('target_elevation_deg')}
            return self.point_or_recenter(query,observation)
        action=self.face_target(observation)
        look=self.already_faced(observation) or self.confirm_faced(query,action)   # it may update the action
        return dict(action,look=look)

    def engage_again(self,query,observation):
        """engage() for an object of an earlier view: the arm never points from that old picture."""
        chosen=(observation['target_heading_deg'],observation.get('target_elevation_deg'))
        off=(chosen[0]-self.state()['body_heading_deg']+180)%360-180
        if self.c.get('face_only',False):return self.engage(query,observation)     # it turns and looks again itself
        if abs(off)<=30:return self.engage(query,self.look_again(query,chosen)[0])     # well inside the picture straight ahead
        self.target={'heading_deg':chosen[0],'elevation_deg':chosen[1]}
        return self.turn_and_point(query,observation)

    def already_faced(self,observation):
        """The picture of the find itself, when it was taken from exactly this position: head and waist ahead, the body not turned since.
        A second look at the same view cost 1.7 s. The walk still has to find the object again in its first picture (match_seed)."""
        shown=self.shown or {};pose=observation.get('pose') or {}
        if not shown.get('capture_dir') or shown.get('image_sha256')!=observation['image_sha256']:return None
        if (abs(pose['head_yaw_deg'])>self.c['head_tolerance_deg'] or abs(pose.get('waist_yaw_deg',0))>self.c['waist_tolerance_deg'] or
                abs((self.state()['body_heading_deg']-pose['body_heading_deg']+180)%360-180)>self.c['body_tolerance_deg']):return None
        self.log('ALREADY_FACED',image_sha256=observation['image_sha256'])
        return self.look_of(observation,shown)

    @staticmethod
    def look_of(o,seen):
        return {'image':seen.get('capture_dir') and seen['capture_dir']+'/frame.jpg','image_sha256':o['image_sha256'],'bbox':o['bbox'],
                'captured_at_s':o['captured_at_s'],'target_heading_deg':o['target_heading_deg'],'support':o.get('support')}   # how high it stands: the range of the walk needs it

    def go_to_known(self,query):
        """The robot pointed at this object a moment ago: turn to it and see it again, without a search. When it is not
        there, the search follows as if nothing were known."""
        known=self.c['known_target']
        self.log('KNOWN_TARGET',**known)
        try:
            action=self.face_target({'observation_id':'known','target_heading_deg':known['heading_deg'],'target_elevation_deg':known['elevation_deg']})
            look=self.confirm_faced(query,action);action=dict(action,look=look)   # it may update the action
        except Finished as gone:
            if gone.status!='target_lost_after_recenter':raise
            self.b.expected=None;self.log('KNOWN_TARGET_GONE')
            return
        raise Finished('found',action=action)

    def confirm_faced(self,query,action):
        """One more look at head 0 for the walk. It starts from the chosen object, not from a twin next to it; but when that object now stands
        somewhere else in the picture, the robot turns to the new place and goes on, without a new search."""
        o,seen=self.look_again(query,(action['target_heading_deg'],action['target_elevation_deg']),moved=True)
        if direction_off_deg((o['target_heading_deg'],o.get('target_elevation_deg')),(action['target_heading_deg'],action['target_elevation_deg']))>self.c['same_object_deg']:
            self.log('TARGET_MOVED',from_heading_deg=action['target_heading_deg'],target_heading_deg=o['target_heading_deg'])
            action.update(self.face_target(o))
            look=self.already_faced(o)
            if look:return look
            o,seen=self.look_again(query,(o['target_heading_deg'],o.get('target_elevation_deg')))
        return self.look_of(o,seen)

    def look_again(self,query,chosen,moved=False):
        """A fresh picture at head 0 that shows the chosen (heading, elevation) again: that observation and its capture.
        moved: when it is not there, the same thing elsewhere in the picture will do."""
        tolerance=self.c['same_object_deg']
        self.b.expected={'heading_deg':chosen[0],'elevation_deg':chosen[1],'tolerance_deg':tolerance,'required':not moved,'chosen':True}
        for attempt in range(2):
            # The turn ended with the same check a moment ago: once more cost 0.12 to 0.58 s (2026-12-24). A second try waits again.
            if attempt or self.still[1:]!=(0,0) or not 0<=self.b.now()-self.still[0]<=STILL_S:self.settle(0,None)
            o,seen,_=self.look_still(query,0,self.state()['body_heading_deg'])
            if o['decision']=='ask':raise Finished('needs_clarification',o.get('clarification'))
            heading=o.get('target_heading_deg') if o['decision']=='selected' else None
            off=None if heading is None else direction_off_deg((heading,o.get('target_elevation_deg')),chosen)
            self.log('CONFIRM_FACED',attempt=attempt+1,decision=o['decision'],off_deg=off)
            if off is not None and (moved or off<=tolerance):return o,seen
            # The verifier looked and it is something else: then any other one in the picture will do. A real chair (0.88) stood next to
            # the trash can that was refused (2026-12-24).
            if o.get('verifier_status')=='rejected' and not named_side(query):self.b.expected=None;moved=True
        raise Finished('target_lost_after_recenter','Mình quay lại nhìn thì chưa thấy chắc vật đó, bạn chỉ lại giúp mình nhé.')

    def turn_and_point(self,query,observation):
        """Out of reach of arm and waist: the only step of the waist mode. Face the object in one turn, the shortest way,
        see it again and point. Never points from the old picture."""
        unreachable=Finished('target_unreachable','Đã thấy vật nhưng mình chưa chỉ tới đúng vật đó được.')
        heading=observation.get('target_heading_deg')
        if heading is None or not math.isfinite(heading):raise unreachable
        if not self.c['enable_body']:
            raise Finished('needs_body_turn','Đã thấy vật nhưng cần bật xoay thân để hướng đầu và chỉ tay tới vật.')
        delta=(heading-self.state()['body_heading_deg']+180)%360-180
        if abs(delta)<=self.c.get('face_tolerance_deg',5):raise unreachable   # it faces the object already: a turn does not help
        self.log('CENTER_WAIST');self.b.move_waist(0,0)
        body=self.settle(0,None)['body_heading_deg']
        self.log('TARGET_TURN',target_heading_deg=heading,source_observation_id=observation['observation_id'])
        self.turn_body(body+(heading-body+180)%360-180)
        seen,_=self.look_again(query,(heading,observation.get('target_elevation_deg')))
        self.log('LOOK_AND_POINT',observation_id=seen['observation_id'])
        try:return self.b.act_with_waist(seen,self.c['waist_limit_deg'])
        except (ValueError,RuntimeError) as exc:
            if 'unreachable' not in str(exc) and 'waist did not move' not in str(exc):raise
            self.log('TARGET_STILL_UNREACHABLE',reason=str(exc));raise unreachable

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
        if self.c.get('scan_mode')=='waist' and hasattr(self.b,'act_with_waist'):
            self.check();self.log('LOOK_AND_POINT',observation_id=observation['observation_id'])
            self.b.on_waist_turn=lambda:self.log('WAIST_TO_TARGET',observation_id=observation['observation_id'])
            try:return self.b.act_with_waist(observation,self.c['waist_limit_deg'])
            except (ValueError,RuntimeError) as exc:
                if 'unreachable' not in str(exc) and 'waist did not move' not in str(exc):raise
                self.log('TARGET_NEEDS_STEPS',reason=str(exc))
            return self.turn_and_point(query,observation)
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
            # A scan moves no arm and 'unreachable' is found before any motion: the rest at the start still holds.
            # turn_body waits for the head and the body together, so no settle of its own is needed then.
            if self.arms_rested:self.b.move_head(0)
            else:self.b.rest_arms();self.b.move_head(0);self.settle(0,body)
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

    def first_picture(self):
        """(body heading, picture) before the arms move, when the robot already stands still and looks ahead; else None, the usual way.

        The arms then rest while YOLO and Qwen look at it, instead of before."""
        if not all(hasattr(self.b,name) for name in ('release','capture_view','process_view')):return None
        self.check()
        try:
            self.b.release();last=None;good=0   # nobody commands anything yet; this also clears the fault of an expired lease
            for _ in range(3*self.c['settle_samples']):
                s=self.state()
                if s['time_s']!=last:
                    last=s['time_s']
                    if (abs(s['head_yaw_deg'])>self.c['head_tolerance_deg'] or abs(s['waist_yaw_deg'])>self.c['waist_tolerance_deg'] or
                            max(abs(s[k]) for k in ('head_speed_deg_s','body_speed_deg_s','waist_speed_deg_s'))>self.c['speed_tolerance_deg_s']):return None
                    good+=1
                    if good>=self.c['settle_samples']:
                        self.log('ALREADY_STILL')
                        return s['body_heading_deg'],self.capture_staged(0,s['body_heading_deg'],settled=True)
                self.b.sleep(self.c['poll_s']/2)
        except InterruptedError:raise
        except Exception as exc:self.log('FIRST_PICTURE_FAILED',error=str(exc))
        return None

    def likely_first(self,query,views,initial):
        """The scan views, the one towards the last place where the object was seen first, unless the person named a side.
        Only the order: every view still has its turn."""
        hints=[] if named_side(query) else getattr(getattr(self,'b',None),'hints',list)()
        hints=[h for h in hints if direction_off_deg((h,None),(initial,None))>self.c['usable_hfov_deg']/2-10]
        if not hints:return views
        ordered=sorted(views,key=lambda view:direction_off_deg((initial+sum(v or 0 for v in view),None),(hints[0],None)))
        self.log('SCAN_ORDER',seen_heading_deg=hints[0],views=ordered)
        return ordered

    def cut_side_first(self,query,views,front):
        """The scan views, those of one side first when the front view shows something at that edge of the picture that may be the thing: the chair
        next to the robot was a corner (0.36) at the right, and the search went left and chose a thing 6 m away (2026-12-24). Only the order."""
        if named_side(query) or getattr(getattr(self,'b',None),'hints',list)():return views
        cut=[(c.get('score') or 0,side) for c in front.get('candidates') or [] for box in [c.get('bbox_norm_1000')] if box
             for side in ([1] if box['x_min']<=EDGE_1000 else [])+([-1] if box['x_max']>=1000-EDGE_1000 else [])]
        score,side=max(cut,default=(0,0))
        if score<CUT_SCORE:return views
        ordered=sorted(views,key=lambda view:sum(v or 0 for v in view)*side<=0)
        self.log('SCAN_ORDER',cut_at='left' if side>0 else 'right',views=ordered)
        return ordered

    def _front_gate_check(self,query,body,captured=None):
        """Capture head=0 synchronously and hold head still until perception finishes."""
        if captured is not None:
            obs,_,body=self.look_still(query,0,body,captured=captured)
            return self._front_gate_record(obs,body)
        cur=self.state()
        if abs(cur['head_yaw_deg'])>self.c['head_tolerance_deg']:
            self.log('CENTER_HEAD');self._move_head(0,scan=False)
        body=self.settle(0,None)['body_heading_deg']   # where it stands now: `body` may come from a robot that was still turning
        if hasattr(self.b,'capture_view') and hasattr(self.b,'process_view'):
            obs,captured,body=self.look_still(query,0,body)
            self.log('FRONT_HEAD_HELD',head_yaw_deg=0,body_heading_deg=body,image_sha256=captured['image_sha256'])
        else:
            self.log('FRONT_HEAD_HELD',head_yaw_deg=0,body_heading_deg=body)
            obs=self.observe(query,0,body)
        return self._front_gate_record(obs,body)

    def _front_gate_record(self,obs,body):
        rec={'head_yaw_deg':0,'body_heading_deg':body,'decision':obs['decision'],
             'gate_status':obs.get('gate_status'),'verifier_status':obs.get('verifier_status'),
             'verifier_called':obs.get('verifier_called'),'selected_id':obs.get('selected_id'),
             'image_sha256':obs.get('image_sha256'),'turn_id':obs.get('turn_id'),
             'detector_ms':obs.get('detector_ms'),'verifier_ms':obs.get('verifier_ms')}
        self.front_gate_decisions.append(rec)
        self.log('FRONT_GATE_DECISION',**rec)
        return obs

    def turns_first(self,query):
        """The side that the person named ("bên phải bạn đấy"), when the waist can turn there before anything else; 0 otherwise."""
        waist=self.c.get('scan_mode')=='waist' and self.c['enable_body'] and not self.c.get('current_view_only',False)
        return named_side(query) if waist else 0

    place=None   # heading -> bool, while only a part of the room counts
    def look_where(self,place):
        self.place=self.b.place=place

    def looks_behind(self,query):
        """The thing alone when it is ordered from behind the robot and the robot can look there; None otherwise."""
        return without_behind(query) if self.c['enable_body'] and not self.c.get('current_view_only',False) else None

    def behind_scan(self,thing,initial,handle):
        """Only what is behind: the two turned pictures, then one straight back, where those two only just meet. The front is never looked at, so a
        chair there cannot be taken for the one behind."""
        if self.c.get('scan_mode')=='waist':
            for waist,head in self.c['waist_views_deg']:
                if abs(waist+head)<BEHIND_FROM_DEG:continue
                self.check();self.log('SCAN_VIEW',waist_deg=waist,head_yaw_deg=head)
                self.head_moves.append(head);self.scan_head_moves.append(head)
                try:self.b.move_waist(waist,head)
                except RuntimeError as exc:
                    if 'waist did not move' not in str(exc):raise
                    self.log('WAIST_UNAVAILABLE',reason=str(exc),fallback='body_turn');break
                body=self.settle(head,None,waist)['body_heading_deg']
                handle(self.look_still(thing,head,body,waist)[0])
            self.log('CENTER_WAIST');self.b.move_waist(0,0);self.settle(0,None)
        self.check();self.log('SCAN_VIEW',body_offset_deg=180,head_yaw_deg=0)
        body=self.turn_body(initial+180)
        handle(self.look_still(thing,0,body)[0])

    def gated_scan(self,query,initial,current_only=False,captured=None):
        """The front view, then views to the left and the right with waist and head turned together, about 360 deg in all.
        Neighbours overlap by half a picture: what stands at the edge of one is in the middle of the next.

        In each picture YOLO proposes and the verifier decides. Raises Finished at the first view with the object; returns when no
        view has it. Without body turns only the head looks left and right. A view the verifier could not judge is not an empty view:
        the search then fails instead of saying that the object is not here."""
        unjudged=[]
        def handle(o):
            place=self.place
            if place and o['decision']=='selected' and not place(o['target_heading_deg']):
                self.log('NOT_WHERE_SAID',observation_id=o['observation_id'],target_heading_deg=o['target_heading_deg']);return
            if o.get('verifier_status') in ('timeout','unavailable','error'):unjudged.append(o['verifier_status'])
            if o['decision']=='ask':
                self.pending=o if len(o.get('candidates',[]))==2 else None
                raise Finished('needs_clarification',o.get('clarification'))
            if o.get('second_best') and not current_only:      # a laptop for "màn hình": only when no view has a TV or a monitor
                self.second=self.second or o;return
            if o['decision']=='selected' and not current_only:
                self.look_where(None)                          # chosen: from here on it is this one object
                action=self.engage(query,o)
                if action is not None:raise Finished('found',action=action)
                self.look_where(place)
        thing=self.looks_behind(query)
        if thing:
            query=thing;self.look_where(in_place(0,initial))       # the pictures show what is behind, the words need not say it again
            self.behind_scan(thing,initial,handle)
            if unjudged:raise RuntimeError('verifier '+unjudged[0])
            self.log('SCAN_ROUND_RESULT',decision='not_found',views_processed=self.capture_count)
            if self.second:raise Finished('found',action=self.engage_again(thing,self.second))
            return
        side=0 if current_only else self.turns_first(query)
        if side:self.look_where(in_place(side,initial))
        if not side:front=self._front_gate_check(query,initial,**({'captured':captured} if captured else {}));initial=front.get('pose',{}).get('body_heading_deg',initial);handle(front)
        if current_only:
            if unjudged:raise RuntimeError('verifier '+unjudged[0])
            if front['decision']=='selected':
                raise Finished('found',reason=front.get('reason'),
                               action={'status':'observed_front','observation_id':front['observation_id'],
                                       'selected_id':front.get('selected_id'),'bbox':front.get('bbox'),
                                       'motor_commands_sent':False})
            raise Finished('not_found_in_observed_views',
                           front.get('reason') or 'Mình chưa thấy vật phù hợp trong khung hình trước mặt.')
        if self.c['enable_body'] and self.c.get('scan_mode')=='waist':
            views=self.likely_first(query,named_side_first(query,self.c['waist_views_deg']),initial)
            if side:
                on_side=sum(waist*side>0 for waist,_ in views)
                views=[*views[:on_side],[0,0],*views[on_side:]]   # the front comes after the side that the person named
            else:views=self.cut_side_first(query,views,front)
            turning=True;front_seen=not side
            for waist,head in views:  # never a step, also without a waist that turns
                front_again=abs(head)<self.c['head_limit_deg']/2   # what this view is when the waist does not turn
                if not turning and front_again and front_seen:continue
                if waist*side<=0:self.look_where(None)           # nothing on the side that was named: then any other one
                self.check();self.log('SCAN_VIEW',waist_deg=waist if turning else 0,head_yaw_deg=head)
                self.head_moves.append(head);self.scan_head_moves.append(head)
                try:self.b.move_waist(waist if turning else 0,head)
                except RuntimeError as exc:
                    if not turning or 'waist did not move' not in str(exc):raise
                    # The rest of the scan looks with the head alone; what is behind stays unobserved and is reported so.
                    turning=False;self.log('WAIST_UNAVAILABLE',reason=str(exc),fallback='head_only_no_steps')
                    self.b.move_waist(0,head);waist=0
                if not turning:
                    if front_again:
                        if front_seen:continue
                        front_seen=True
                    waist=0
                body=self.settle(head,None,waist)['body_heading_deg']
                handle(self.look_still(query,head,body,waist)[0])
            self.log('CENTER_WAIST');self.b.move_waist(0,0);self.settle(0,None)
        else:
            views=self.c['scan_views_deg'] if self.c['enable_body'] else [[None,h] for h in self.c['head_yaws_deg']]
            for offset,head in self.likely_first(query,named_side_first(query,views),initial):
                self.check();self.log('SCAN_VIEW',body_offset_deg=offset,head_yaw_deg=head)
                if offset is None:self._move_head(head,scan=True);body=self.settle(head,None)['body_heading_deg']
                else:body=self.turn_body(initial+offset,head)
                handle(self.look_still(query,head,body)[0])
        if unjudged:raise RuntimeError('verifier '+unjudged[0])
        self.log('SCAN_ROUND_RESULT',decision='not_found',views_processed=len(views)+(not side))
        if self.second:
            self.log('SECOND_BEST',observation_id=self.second['observation_id'],target_heading_deg=self.second.get('target_heading_deg'))
            raise Finished('found',action=self.engage_again(query,self.second))

    def run(self,query):
        status='failed';action=None;reason=None
        try:
            self.check()
            if self.c.get('known_target') and self.c.get('face_only',False):self.go_to_known(query)
            early=self.first_picture() if self.c.get('front_gate',False) and not self.turns_first(query) and not self.looks_behind(query) else None
            self.log('REST_ARMS');self.b.rest_arms();self.arms_rested=True
            initial=early[0] if early else self.state()['body_heading_deg'];body=initial
            # The waist scan is the staged scan, with or without the front gate: the loop below would turn by steps.
            use_gate=self.c.get('front_gate',False) or self.c.get('scan_mode')=='waist' and self.c['enable_body']
            current_only=self.c.get('current_view_only',False)
            if use_gate:self.gated_scan(query,initial,current_only,early and early[1])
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
        return {'status':status,'reason':reason,'action':action,'target':self.target,'observations':self.count,
                'pending_candidates':self.pending,'similar':self.similar,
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
