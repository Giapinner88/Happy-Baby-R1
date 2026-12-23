"""Segmented visual approach in pelvis coordinates; no DDS or motor transport.

Distances integrated here describe commands, never measured foot displacement.
Transition images retain capture time. Without calibrated motion compensation,
an image captured after zero command is required before starting another segment.
"""
import math
from ai_modules.vision.range_window import range_ready


class VisualSegments:
    def __init__(self, config, controller, gait):
        self.config=dict(config);self.controller=dict(controller);self.gait=dict(gait)
        limits={'segment_commanded_m':.3,'max_drive_s':5.,'recheck_timeout_s':3.,
                'max_total_commanded_m':3.,'max_duration_s':120.}
        for key,cap in limits.items():
            value=config.get(key)
            if type(value) not in (int,float) or not math.isfinite(value) or not 0<value<=cap:
                raise ValueError('invalid visual segments '+key)
        # 'all_commands' (legacy): segment length includes the sub-threshold ramp.
        # 'above_gait_threshold': only command integral with vx > gait threshold counts.
        # Both are command integrals, never measured displacement.
        self.segment_basis=config.get('segment_basis','all_commands')
        if self.segment_basis not in ('all_commands','above_gait_threshold'):raise ValueError('invalid segment_basis')
        self.gait_threshold=gait.get('gait_threshold_mps',.15)
        if type(self.gait_threshold) not in (int,float) or not .1<=self.gait_threshold<.16:raise ValueError('invalid gait_threshold_mps')
        self.max_segments=config.get('max_segments')
        if self.max_segments is not None and (type(self.max_segments) is not int or not 1<=self.max_segments<=20):
            raise ValueError('invalid max_segments')
        for key,cap in [('max_v_mps',.16),('max_w_radps',.3),('max_accel_mps2',.1),
                        ('max_yaw_accel_radps2',.3),('max_source_age_s',.6)]:
            value=gait[key]
            if type(value) not in (int,float) or not math.isfinite(value) or not 0<value<=cap:
                raise ValueError('invalid visual segment envelope '+key)
        # Segment-only freshness limit; operator-approved 2026-11-19 for testing at 0.8 and 1.0 s (hard cap 1.0).
        # Falls back to the gait envelope (0.6). Cost: open-loop travel on an older image, <= v*age
        # (0.13 m at 0.8 s, 0.16 m at 1.0 s with v=0.16). No obstacle sensing in this flow.
        self.max_age=config.get('max_source_age_s',gait['max_source_age_s'])
        if type(self.max_age) not in (int,float) or not math.isfinite(self.max_age) or not 0<self.max_age<=1.:
            raise ValueError('invalid visual segments max_source_age_s')
        if not self.gait_threshold<gait['max_v_mps']<=.16:raise ValueError('visual segment gait threshold')
        self.phase='ACQUIRE';self.start=self.last_time=self.phase_start=None
        self.identity=None;self.measurement=None;self.last_stamp=None
        self.vx=self.wz=self.segment_m=self.total_m=0.
        self.segment_started=None;self.zero_since=None;self.segment_index=0
        self.transition_stamp=None;self.early_sequence=None;self.early_measurement=None;self.capture_epoch=0
        self.terminal=None;self.reset_segment_stats()
        # Opt-in 'look once' mode (operator-selected 2026-11-19, exploratory): one valid look at ACQUIRE sets a
        # bounded planned length; ADVANCE/BRAKE then ignore perception (no freshness, tracker or goal checks).
        # Still enforced: planned length, max_drive_s, max_total_commanded_m, duration, cancel. No obstacle sensing.
        self.look_once=bool(config.get('look_once',False));self.blind=False;self.plan_m=None
        self.look_once_fraction=config.get('look_once_fraction',1.);self.look_once_max_m=config.get('look_once_max_m',.3)
        # Ramp+brake also move the robot (0.116+0.124 m measured, ruler/total-command ~1.0 in 3 runs); not part of plan_m.
        self.look_once_overhead_m=config.get('look_once_overhead_m',0.);self.look_once_min_plan_m=.02
        # Plan from the median of K distinct fresh frames taken while stationary (first look scatters +-7-12 %).
        self.look_once_frames=config.get('look_once_frames',1);self.look_buf=[];self.look_buf_stamp=None
        # Turn in place toward the target before walking when |bearing| exceeds this tolerance (0 disables).
        # Yaw is a command integral (no yaw-displacement validation); each turn ends with a stationary re-look.
        self.align_tol=config.get('look_once_align_tolerance_rad',0.);self.align_target=None;self.yaw_done=0.;self.align_count=0
        # Look-once never aborts on perception after a first valid look: a lost tracker, perception error or missing
        # stationary frames switch to dead reckoning from the last look (remaining = look distance - commands since).
        self.look_distance=None;self.look_total=0.;self.vision_lost=None
        if self.look_once:
            if type(self.look_once_fraction) not in (int,float) or not 0<self.look_once_fraction<=1.:raise ValueError('invalid look_once_fraction')
            if type(self.look_once_max_m) not in (int,float) or not 0<self.look_once_max_m<=1.:raise ValueError('invalid look_once_max_m')
            if type(self.look_once_overhead_m) not in (int,float) or not 0<=self.look_once_overhead_m<=.4:raise ValueError('invalid look_once_overhead_m')
            if type(self.look_once_frames) is not int or not 1<=self.look_once_frames<=9:raise ValueError('invalid look_once_frames')
            if type(self.align_tol) not in (int,float) or not 0<=self.align_tol<=self.gait['arc_heading_rad']:raise ValueError('invalid look_once_align_tolerance_rad')
        # Profile B options (exploratory, default off = baseline behaviour):
        # arc_steering: a look within arc_heading_rad starts a blind segment on a constant-curvature arc
        #   (wz = vx * curvature) instead of stopping to turn in place. The curvature makes the robot face the
        #   target at the end of the planned travel L, which matters with a large standoff (1.15 m, then 1.0 m on 2026-12-14):
        #   small-angle, target at (D, y) = d(cos b, sin b): lateral kL^2/2 + heading kL*(D-L) = y
        #   => k = y / (L (D - L/2)). An arc through the target would leave a bearing of b - kL/2 at the stop.
        # heading_hold_gain: during a blind segment, wz += gain * (planned yaw - measured odometry yaw).
        # odom_align: an in-place ALIGN ends on measured odometry yaw instead of the command integral.
        # Odometry yaw is the vendor IMU/odom yaw (frame_verified false); only its change is used.
        self.arc_steering=config.get('arc_steering',False);self.heading_hold_gain=config.get('heading_hold_gain',0.)
        self.odom_align=config.get('odom_align',False);self.odom_max_age=config.get('odom_max_age_s',.3)
        if type(self.arc_steering) is not bool or type(self.odom_align) is not bool:raise ValueError('invalid visual segments steering flags')
        if type(self.heading_hold_gain) not in (int,float) or not 0<=self.heading_hold_gain<=3.:raise ValueError('invalid heading_hold_gain')
        if type(self.odom_max_age) not in (int,float) or not 0<self.odom_max_age<=.5:raise ValueError('invalid odom_max_age_s')
        if (self.arc_steering or self.heading_hold_gain>0 or self.odom_align) and not self.look_once:raise ValueError('steering options require look_once')
        # Longer blind segments are allowed only with heading hold: without it the gait drift seen on
        # 2026-12-14 (bearing 0.12 -> 0.46 rad over 0.74 m) pushes the target out of view.
        if self.look_once and self.look_once_max_m>(1. if self.heading_hold_gain>0 else .5):raise ValueError('invalid look_once_max_m')
        self.odom=None;self.arc_kappa=0.;self.segment_yaw0=None;self.align_yaw0=None;self.align_measured=None
        self.heading_hold_degraded=False
        # Target-loss handling (2026-12-14, default off = baseline: dead reckoning continues blind segments).
        # reacquire_gate_m/_rad: a point from a re-acquired or re-grounded tracker is used only if its range lies in
        #   [remaining - gate, look distance + gate] (the command integral over-states travel, so the object can only
        #   be farther than remaining_m, never beyond the last look) and its bearing is within gate_rad of the last
        #   look's bearing corrected by the odometry yaw change.
        # blind_after_loss false: a lost target never starts another blind segment.
        # reground: stand still (phase REGROUND) and let the runtime ground the query again in the same round;
        #   at most reground_max times, each bounded by reground_timeout_s.
        self.gate_m=config.get('reacquire_gate_m',.35);self.gate_rad=config.get('reacquire_gate_rad',.35)
        self.blind_after_loss=config.get('blind_after_loss',True);self.reground=config.get('reground',False)
        self.reground_max=config.get('reground_max',1);self.reground_timeout=config.get('reground_timeout_s',15.)
        if type(self.gate_m) not in (int,float) or not .1<=self.gate_m<=1.:raise ValueError('invalid reacquire_gate_m')
        if type(self.gate_rad) not in (int,float) or not .05<=self.gate_rad<=.8:raise ValueError('invalid reacquire_gate_rad')
        if type(self.blind_after_loss) is not bool or type(self.reground) is not bool:raise ValueError('invalid target-loss flags')
        if type(self.reground_max) is not int or not 0<=self.reground_max<=3:raise ValueError('invalid reground_max')
        if type(self.reground_timeout) not in (int,float) or not 3<=self.reground_timeout<=25:raise ValueError('invalid reground_timeout_s')
        if self.reground and (not self.look_once or self.blind_after_loss):raise ValueError('reground requires look_once and blind_after_loss false')
        self.reacq_seen=0;self.gen_seen=0;self.min_generation=0;self.pending_gate=None
        self.look_bearing=None;self.look_yaw=None;self.reground_count=0;self.reground_request=None;self.reground_outcome=None
        self.gate_rejections=0

    def reset_segment_stats(self):
        self.stats={'ramp_s':0.,'ramp_commanded_m':0.,'above_gait_s':0.,'above_gait_commanded_m':0.,
                    'brake_s':0.,'brake_commanded_m':0.,'above_gait_ticks':0}

    def accumulate(self,dt):
        step=self.vx*dt
        if self.phase=='BRAKE':key='brake'
        elif self.phase!='ADVANCE' or self.vx==0:return
        elif self.vx>self.gait_threshold:key='above_gait';self.stats['above_gait_ticks']+=1
        else:key='ramp'
        self.stats[key+'_s']+=dt;self.stats[key+'_commanded_m']+=step

    def start_segment(self,now):
        self.transition('ADVANCE',now);self.segment_started=now;self.segment_m=0.;self.segment_index+=1
        self.reset_segment_stats();self.segment_yaw0=self.odom_yaw(now)

    def feed_odom(self,yaw,stamp):
        """Latest vendor odometry yaw (rad, CCW) and its receive time on the control clock."""
        if type(yaw) in (int,float) and type(stamp) in (int,float) and math.isfinite(yaw) and math.isfinite(stamp):
            self.odom=(float(yaw),float(stamp))

    def odom_yaw(self,now):
        if self.odom is None or not 0<=now-self.odom[1]<=self.odom_max_age:return None
        return self.odom[0]

    @staticmethod
    def wrap(angle):return math.atan2(math.sin(angle),math.cos(angle))

    def remaining_m(self):
        """Distance left from the last look, minus commands since; command integral, not measured travel."""
        if self.look_distance is None:return None
        return self.look_distance-(self.total_m-self.look_total)

    def collect_look(self,now,after=None):
        """Add the newest distinct fresh stationary measurement; return (median_distance, median_bearing) once K are held, else None."""
        m=self.measurement
        if m is not None and m['stamp']!=self.look_buf_stamp and 0<=now-m['stamp']<=self.max_age and (after is None or m['stamp']>after):
            x,y,_=m['point'];self.look_buf_stamp=m['stamp'];self.look_buf.append((math.hypot(x,y),math.atan2(y,x)))
        if len(self.look_buf)<self.look_once_frames:return None
        return self.median_buf()

    def median_buf(self):
        d=sorted(v[0] for v in self.look_buf);b=sorted(v[1] for v in self.look_buf);mid=len(d)//2
        return (d[mid],b[mid]) if len(d)%2 else ((d[mid-1]+d[mid])/2,(b[mid-1]+b[mid])/2)

    def begin_look_once(self,look,now):
        distance,bearing=look
        arc=self.arc_steering and abs(bearing)<=self.gait['arc_heading_rad']
        if not arc and self.align_tol>0 and abs(bearing)>self.align_tol and distance>self.controller['standoff_m']+self.controller['goal_tolerance_m']:
            if self.align_count>=3:
                if abs(bearing)>self.gait['arc_heading_rad']:self.terminal=('ABORTED','look_once alignment not converged');return
            else:
                self.look_buf=[];self.look_distance=distance;self.align_target=bearing;self.yaw_done=0.;self.align_count+=1
                self.blind=True;self.transition('ALIGN',now);self.align_yaw0=self.odom_yaw(now);self.align_measured=None;return
        try:self.plan_m=self.plan_look_once(distance,bearing)
        except ValueError as exc:self.terminal=('ABORTED',str(exc));return
        self.look_buf=[];self.look_distance=distance;self.look_total=self.total_m
        self.look_bearing=bearing;self.look_yaw=self.odom_yaw(now)
        self.arc_kappa=self.face_target_curvature(distance,bearing) if self.arc_steering and self.plan_m is not None else 0.
        if self.plan_m is None:self.terminal=('DONE','estimated_visual_goal')
        else:self.blind=True;self.start_segment(now)

    def dead_reckon(self,now,why):
        """Continue without vision from the last look; abort only if there never was one."""
        self.vision_lost=self.vision_lost or why;self.look_buf=[]
        if self.look_distance is None:self.terminal=('ABORTED',why);return
        remaining=self.look_distance-(self.total_m-self.look_total)
        plan=min(self.look_once_max_m,self.look_once_fraction*(remaining-self.controller['standoff_m'])-self.look_once_overhead_m)
        if plan<self.look_once_min_plan_m:self.terminal=('DONE','estimated_goal_dead_reckoned');return
        self.plan_m=plan;self.look_distance=remaining;self.look_total=self.total_m;self.arc_kappa=0.;self.blind=True;self.start_segment(now)

    def after_loss(self,now,why):
        """Target lost while stationary: stop at the goal, re-ground in place, stop, or (baseline) dead-reckon on."""
        self.vision_lost=self.vision_lost or why;self.look_buf=[]
        if self.look_distance is None:self.terminal=('ABORTED',why);return
        remaining=self.remaining_m()
        plan=min(self.look_once_max_m,self.look_once_fraction*(remaining-self.controller['standoff_m'])-self.look_once_overhead_m)
        if plan<self.look_once_min_plan_m:self.terminal=('DONE','estimated_goal_dead_reckoned');return
        if str(self.vision_lost).startswith('reground target inconsistent'):self.terminal=('ABORTED','reground_inconsistent');return
        if self.reground and self.reground_count<self.reground_max:
            self.reground_count+=1;self.reground_request=self.reground_count;self.reground_outcome=None
            self.vx=self.wz=0.;self.transition('REGROUND',now);return
        if not self.blind_after_loss:self.terminal=('ABORTED','target_lost_stopped');return
        self.dead_reckon(now,why)

    def reground_result(self,status,generation=None):
        """Runtime outcome of a REGROUND request: reseeded (with tracker generation), not_found, ambiguous or failed."""
        if status not in ('reseeded','not_found','ambiguous','failed'):raise ValueError('invalid reground outcome')
        if status=='reseeded' and (type(generation) is not int or generation<=self.min_generation):raise ValueError('invalid reseed generation')
        self.reground_outcome={'status':status,'generation':generation}

    def gate(self,distance,bearing,now):
        """True if a re-acquired/re-grounded point agrees with the prediction from the last look."""
        if self.look_distance is None:return True
        if not self.remaining_m()-self.gate_m<=distance<=self.look_distance+self.gate_m:return False
        if self.look_bearing is None:return True
        expected=self.look_bearing;yaw=self.odom_yaw(now)
        if yaw is not None and self.look_yaw is not None:expected-=self.wrap(yaw-self.look_yaw)
        return abs(self.wrap(bearing-expected))<=self.gate_rad

    def face_target_curvature(self,distance,bearing):
        """Arc curvature (1/m, CCW positive) that faces the target after plan_m + ramp/brake travel."""
        travel=self.plan_m+self.look_once_overhead_m
        ahead=distance*math.cos(bearing)-travel/2
        if travel<=0 or ahead<=.1:return 0.
        return distance*math.sin(bearing)/(travel*ahead)

    def plan_look_once(self,distance,bearing):
        """Planned commanded length from one look; None means no motion is warranted."""
        if abs(bearing)>self.gait['arc_heading_rad']:raise ValueError('look_once target not aligned')
        plan=min(self.look_once_max_m,self.look_once_fraction*(distance-self.controller['standoff_m'])-self.look_once_overhead_m)
        return plan if plan>=self.look_once_min_plan_m else None

    def segment_progress(self):
        if self.segment_basis=='above_gait_threshold':return self.stats['above_gait_commanded_m']
        return self.segment_m

    def transition(self, phase, now):
        self.phase=phase;self.phase_start=now
        if phase in ('BRAKE','RECHECK'):
            self.capture_epoch+=1
        if phase=='BRAKE':
            self.transition_stamp=now;self.early_sequence=None;self.early_measurement=None
        if phase=='RECHECK':self.zero_since=now

    def observe(self,event,now):
        if not event:return
        if event.get('error'):raise ValueError(event['error'])
        track=event.get('tracker') or {};body=event.get('body_frame_proposal') or {}
        generation=track.get('seed_generation',0)
        if type(generation) is int and generation<self.min_generation:return   # events of a replaced tracker
        if track.get('status')=='lost_latched':raise ValueError('target_lost_latched')
        if not ((event.get('capture') or {}).get('ok') is True and track.get('status')=='tracked'
                and range_ready(event.get('temporal',{})) and body.get('status')=='diagnostic_proposal'
                and body.get('frame')=='pelvis_link'):
            return
        stamp=event.get('local_requested_monotonic_s')
        point=body.get('estimated_point_body_m')
        if type(stamp) not in (int,float) or not math.isfinite(stamp):raise ValueError('invalid visual stamp')
        if not 0<=now-stamp<=self.max_age:return
        if not isinstance(point,(list,tuple)) or len(point)!=3 or not all(type(v) in (float,int) and math.isfinite(v) for v in point):
            raise ValueError('invalid visual body point')
        identity=track.get('target_id')
        if not isinstance(identity,str) or not identity:raise ValueError('missing visual target identity')
        if self.identity is not None and identity!=self.identity:raise ValueError('target identity changed')
        if self.last_stamp is not None and stamp<self.last_stamp:raise ValueError('out of order visual frame')
        if stamp==self.last_stamp:return
        reacquisitions=track.get('reacquisitions',0)
        if type(generation) is int and generation>self.gen_seen:
            self.gen_seen=generation;self.reacq_seen=reacquisitions if type(reacquisitions) is int else 0;self.pending_gate='reground'
        elif type(reacquisitions) is int and reacquisitions>self.reacq_seen:
            self.reacq_seen=reacquisitions;self.pending_gate=self.pending_gate or 'reacquire'
        if self.pending_gate:
            x,y,_=point
            if not self.gate(math.hypot(x,y),math.atan2(y,x),now):
                self.gate_rejections+=1
                raise ValueError(self.pending_gate+' target inconsistent with last look')
            self.pending_gate=None
        self.identity=identity;self.last_stamp=stamp
        self.measurement={'stamp':stamp,'sequence':event.get('sequence'),'point':list(point)}
        if self.early_measurement is None and self.transition_stamp is not None and stamp>=self.transition_stamp and self.phase in ('BRAKE','RECHECK'):
            self.early_sequence=event.get('sequence')
            self.early_measurement=dict(self.measurement)

    def update(self,event,now,cancelled=False):
        if not math.isfinite(now):raise ValueError('invalid control clock')
        if self.start is None:self.start=self.last_time=self.phase_start=now
        dt=now-self.last_time
        if not 0<=dt<=(.25 if self.look_once else .1):raise ValueError('visual segment control gap')
        # This is an integral of previously emitted commands, not foot odometry.
        if self.vx>0:self.accumulate(dt)
        self.total_m+=self.vx*dt;self.segment_m+=self.vx*dt;self.last_time=now;self.yaw_done+=self.wz*dt
        reason='visual_segment_'+self.phase.lower()
        try:
            if not self.blind and not self.vision_lost:
                try:self.observe(event,now)
                except ValueError as exc:
                    if not self.look_once:raise
                    self.vision_lost=str(exc);self.measurement=None
            if cancelled:raise ValueError('cancelled')
            if now-self.start>=self.config['max_duration_s']:raise ValueError('visual segment time budget')
            if self.total_m>=self.config['max_total_commanded_m']:raise ValueError('commanded distance budget')
        except ValueError as exc:self.terminal=('ABORTED',str(exc))
        recovering=(event or {}).get('tracker') or {}
        if not self.terminal and not self.blind and recovering.get('status')=='recovering' and self.phase not in ('ACQUIRE','RECHECK','REGROUND'):
            self.vx=self.wz=0.;self.transition('RECHECK',now)
        fresh=self.measurement is not None and 0<=now-self.measurement['stamp']<=self.max_age
        distance=bearing=None
        if self.measurement:
            x,y,_=self.measurement['point'];distance=math.hypot(x,y);bearing=math.atan2(y,x)
        goal=fresh and distance<=self.controller['standoff_m']+self.controller['goal_tolerance_m']
        if not self.terminal:
            if self.phase=='ACQUIRE':
                look=self.collect_look(now) if self.look_once and not self.vision_lost else None
                if look is not None:self.begin_look_once(look,now)
                elif self.look_once and not self.terminal:
                    if self.vision_lost:self.dead_reckon(now,self.vision_lost)
                    elif now-self.phase_start>=self.config['recheck_timeout_s']:self.terminal=('ABORTED','initial visual measurement timeout')
                elif fresh:
                    if goal:self.terminal=('DONE','estimated_visual_goal')
                    else:self.start_segment(now)
                elif now-self.phase_start>=self.config['recheck_timeout_s']:self.terminal=('ABORTED','initial visual measurement timeout')
            elif self.phase=='ALIGN':
                remaining=abs(self.align_target)-abs(self.yaw_done)
                yaw=self.odom_yaw(now) if self.odom_align and self.align_yaw0 is not None else None
                if yaw is not None:
                    self.align_measured=self.wrap(yaw-self.align_yaw0)
                    remaining=abs(self.align_target)-math.copysign(1.,self.align_target)*self.align_measured
                stop_yaw=self.wz*self.wz/(2*self.gait['max_yaw_accel_radps2'])
                if remaining<=stop_yaw or now-self.phase_start>=self.config['max_drive_s']:self.transition('BRAKE',now)
            elif self.phase=='ADVANCE':
                if self.blind:
                    if self.segment_progress()>=self.plan_m or now-self.segment_started>=self.config['max_drive_s']:self.transition('BRAKE',now)
                elif not fresh:
                    # Expired perception never renews moving commands. Reacquire at zero.
                    self.vx=self.wz=0.;self.transition('RECHECK',now);reason='visual_expired_zero_command'
                elif goal or self.segment_progress()>=self.config['segment_commanded_m'] or now-self.segment_started>=self.config['max_drive_s']:
                    self.transition('BRAKE',now)
            elif self.phase=='REGROUND':
                outcome=self.reground_outcome
                if outcome is None:
                    if now-self.phase_start>=self.reground_timeout:self.terminal=('ABORTED','reground_failed')
                elif outcome['status']=='reseeded':
                    # Fresh grounding seeded a new tracker generation: take K stationary looks from it (gated).
                    self.min_generation=outcome['generation'];self.vision_lost=None;self.measurement=None
                    self.look_buf=[];self.reground_request=None;self.reground_outcome=None
                    self.transition('RECHECK',now)
                else:self.terminal=('ABORTED','reground_'+outcome['status'])
            elif self.phase=='RECHECK':
                if self.max_segments is not None and self.segment_index>=self.max_segments:
                    self.terminal=('DONE','segment_trial_complete')
                elif self.look_once:
                    look=None if self.vision_lost else self.collect_look(now,after=self.zero_since)
                    if look is not None:self.begin_look_once(look,now)
                    elif self.vision_lost:self.after_loss(now,self.vision_lost)
                    elif now-self.phase_start>=self.config['recheck_timeout_s']:
                        if self.look_buf:self.look_once_frames_short=len(self.look_buf);self.begin_look_once(self.median_buf(),now)
                        else:self.after_loss(now,'visual recheck timeout')
                elif fresh and self.measurement['stamp']>self.zero_since:
                    if goal:self.terminal=('DONE','estimated_visual_goal')
                    else:self.start_segment(now)
                elif now-self.phase_start>=self.config['recheck_timeout_s']:self.terminal=('ABORTED','visual recheck timeout')
        if self.terminal:
            self.vx=self.wz=0.;state,reason=self.terminal
        elif self.phase=='ALIGN':
            state='ALIGN'
            self.vx=0.;target=math.copysign(self.gait['max_w_radps'],self.align_target)
            self.wz=self.slew(self.wz,target,self.gait['max_yaw_accel_radps2']*dt)
        elif self.phase=='ADVANCE':
            state='APPROACH'
            if self.blind:
                # Baseline: straight, no stale bearing. Profile B: arc feedforward + odometry heading hold.
                desired_v,desired_w=self.gait['max_v_mps'],self.vx*self.arc_kappa
                if self.heading_hold_gain>0:
                    yaw=self.odom_yaw(now)
                    if yaw is not None and self.segment_yaw0 is not None:
                        desired_w+=self.heading_hold_gain*self.wrap(self.segment_yaw0+self.arc_kappa*self.segment_m-yaw)
                    else:self.heading_hold_degraded=True
                desired_w=max(-self.gait['max_w_radps'],min(self.gait['max_w_radps'],desired_w))
            else:
                aligned=abs(bearing)<=self.gait['arc_heading_rad']
                desired_v=self.gait['max_v_mps'] if aligned else 0.
                desired_w=max(-self.gait['max_w_radps'],min(self.gait['max_w_radps'],self.gait['heading_gain']*bearing))
            self.vx=self.slew(self.vx,desired_v,self.gait['max_accel_mps2']*dt)
            self.wz=self.slew(self.wz,desired_w,self.gait['max_yaw_accel_radps2']*dt)
        elif self.phase=='BRAKE':
            state='APPROACH'
            if not fresh and not self.blind:self.vx=self.wz=0.
            else:
                self.vx=self.slew(self.vx,0.,self.gait['max_accel_mps2']*dt)
                self.wz=self.slew(self.wz,0.,self.gait['max_yaw_accel_radps2']*dt)
            if abs(self.vx)<1e-8 and abs(self.wz)<1e-8:
                self.vx=self.wz=0.;self.transition('RECHECK',now);self.blind=False
        else:state='WAITING';self.vx=self.wz=0.
        if not self.terminal and reason!='visual_expired_zero_command':reason='visual_segment_'+self.phase.lower()
        if not self.terminal and recovering.get('status')=='recovering':reason='tracking_recovery_zero_command'
        return {'state':state,'reason':reason,'phase':self.phase,'proposal':{'vx_mps':self.vx,'wz_radps':self.wz},
                'hardware_authority':False,'navigation_ready':False,'physical_arrival_verified':False,
                'source_age_s':None if not self.measurement else now-self.measurement['stamp'],
                'measurement_stamp_monotonic_s':None if not self.measurement else self.measurement['stamp'],
                'target_id':self.identity,'visual_range_m':distance,'visual_bearing_rad':bearing,
                'segment_index':self.segment_index,'segment_commanded_m':self.segment_m,
                'total_commanded_m':self.total_m,'segment_basis':self.segment_basis,'freshness_limit_s':self.max_age,
                'gait_threshold_mps':self.gait_threshold,'look_once':self.look_once,'blind_advance':self.blind,'plan_m':self.plan_m,'look_once_overhead_m':self.look_once_overhead_m,'look_once_frames':self.look_once_frames,'look_distance_m':getattr(self,'look_distance',None),'align_target_rad':self.align_target,'yaw_commanded_rad':self.yaw_done,'align_count':self.align_count,'vision_lost':self.vision_lost,'segment_command_profile':dict(self.stats),'distance_source':'command_integral_not_measured_steps',
                'remaining_m':self.remaining_m(),'arc_curvature_1pm':self.arc_kappa,'odom_yaw_rad':self.odom_yaw(now),
                'odom_age_s':None if self.odom is None else now-self.odom[1],'segment_yaw0_rad':self.segment_yaw0,
                'align_measured_rad':self.align_measured,'heading_hold_degraded':self.heading_hold_degraded,
                'capture_epoch':self.capture_epoch,'transition_stamp_s':self.transition_stamp,
                'transition_image_sequence':self.early_sequence,'transition_measurement':self.early_measurement,
                'zero_command_since_s':self.zero_since,
                'reground_request':self.reground_request,'reground_count':self.reground_count,
                'tracker_generation':self.min_generation,'reacquisitions_seen':self.reacq_seen,
                'pending_gate':self.pending_gate,'gate_rejections':self.gate_rejections,
                'blind_after_loss':self.blind_after_loss,
                'stationary_verified':False,'position_source':'live_camera_body_point'}

    @staticmethod
    def slew(value,target,step):return max(value-step,min(value+step,target))
