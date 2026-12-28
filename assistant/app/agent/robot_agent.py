#!/usr/bin/env python3
"""Robot-local loopback RPC + bounded UTL1/head stream + measured-heading yaw.
No LowCmd publisher. Existing run_r1 remains the only motor owner.
"""
import argparse
import base64
from collections import deque
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import select
import signal
import socket
import socketserver
import statistics
import struct
import subprocess
import sys
import threading
import time
import uuid

HERE=Path(__file__).resolve().parent
POINTING=HERE.parent/'experiments/r1_target_control'
sys.path.insert(0,str(HERE.parent));sys.path.insert(0,str(HERE/'target_control'));sys.path.append(str(POINTING))
from control import (JOINTS,HEAD_JOINTS,ARM_JOINTS,IDL,packet,limits,validate_target,
                     runtime_info,ramp_duration,interpolate,load_chain,chain_fk)
from droop import droop,finger_angle_deg
from feedback import unwrap,yaw_rate

ARRIVE_S=.4        # from the end of the ramp until the arm counts as on the target
AIM_OK_DEG=3.      # the weight of the arm is in the command from the start; only a finger that is still further off moves a second time
SAG_GAIN=1.        # that arm is corrected once, so by all it hangs below the command: with .8 it still pointed 2 to 3 deg low (2026-12-23)
SWAY_MAX_RAD=.05   # an arm that moves more than this in the hold is not hanging still enough to be corrected
REAIM_MAX_RAD=.2   # a bigger change of a joint is another pose of the arm, not the same aim from a body that leaned
RAISED_M=-.38      # an object higher than this in the pelvis frame (0.35 m above the floor) stands on something with an edge
POINT_FAR_M=1.     # from here on the arm points directly, whatever carries the object
# Shoulder pitch, roll, yaw, elbow, wrist: the hand comes up close to the body before the arm extends over a desk. The arm bends by this
# pose without a stop. The two values are the shortest way whose hand stays as high over an edge 0.35 to 0.45 m ahead as in the end pose,
# also with 5 deg of sag and an elbow that lags 0.1 s behind (kinematic simulation, 2026-12-26).
LIFT_RAD={'right':(-.24,-.3,0.,-1.2,0.),'left':(-.24,.3,0.,-1.2,0.)}
BACK_OUT_SPEED={'arm_max_velocity_rad_s':1.3,'arm_max_acceleration_rad_s2':3.}   # an arm that something held comes back slowly
LIFT_OVERLAP=.3    # the arm begins to extend at this part of the lift
TURN_PLAN_S=.3     # time to work out the way back while the arm still moves
# A raised arm that meets something: the command keeps running, the force grows and the arm jumps free. So the command never leads the
# measured joint by more than this. An arm that is that far behind and hardly comes nearer goes back. Being behind alone says nothing: a free
# arm lags with its speed, 14 deg at 1.3 rad/s and more than 15 at 2.2, but it keeps coming nearer (simulation, 2026-12-28).
STUCK_RAD=math.radians(15.)
STUCK_S=2.
STUCK_PROGRESS_RAD=math.radians(10.)   # a joint that comes less than this nearer to its command within STUCK_S is held
STUCK_MOVED_RAD=math.radians(5.)   # an arm that never left its place is one that nobody listens for, not a stuck one
HOLD_LIMIT_S=12.   # an arm on its target comes back after this long, whatever the caller asked or if it died
ARM_REST_TOL_RAD=.16       # ~9 deg around default_arm_rad: tolerates gravity sag while catching raised/stuck arms
ARM_REST_SPEED_RAD_S=.25   # arm joints still enough to count as rested
ARM_REST_WAIT_S=2.5        # bounded wait when rest_arms finds arms still raised or moving
LOWSTATE_PERIOD_S=.006   # about 150 states per second; the arm stream, the turns and the settling need fewer
IDLE_LOWSTATE_PERIOD_S=.02   # nothing asked of this agent for a second, for example while the robot walks to an object
CAPTURE_BUDGET_S=12.   # no further one-shot camera attempt starts after this long
# The joints that capture.json records, by motor index; the same as capture_observation.py.
PICTURE_JOINTS={12:'waist_roll_joint',13:'waist_yaw_joint',29:'head_pitch_joint',30:'head_yaw_joint',
    **{i:'%s_%s_joint'%(side,part) for side,first in (('left',15),('right',22))
       for i,part in enumerate(('shoulder_pitch','shoulder_roll','shoulder_yaw','elbow','wrist_roll'),first)}}


# Waist twist of the search scan. The controller slews, clamps to +/-95 deg and returns to zero by itself after 0.3 s of silence.
WAIST_PORT=5574;WAIST=struct.Struct('<IIfI');WAIST_MAGIC=0x31545357   # magic, sequence, absolute yaw rad, enable
WAIST_MAX_DEG=95.;WAIST_ENVELOPE_DEG=10.   # without a commanded turn the waist stays inside the envelope
WAIST_POINT_START_DEG=5.   # a pointing may start this far outside: after a walk the waist rested near 10 deg and swayed to 10.46 (simulation, 2026-12-24)
# The owner starts only once the gait is quiet, so the waist may move late. The measured waist may stop a few degrees short under the policy; a picture is planned from the measured angle anyway.
WAIST_TOLERANCE_DEG=8.;WAIST_DRIFT_DEG=5.;WAIST_TURN_S=8.;WAIST_STUCK_S=3.

# "Quay một vòng": the body turn of the search with a goal 360 deg away. The measured heading ends it, never the time.
CIRCLE_STOP_DEG=2.       # the yaw is taken back this far before the end; with 4.5 the circles to the right ended 7 to 11 deg short
CIRCLE_TOLERANCE_DEG=10. # a full circle ends within this of 360 deg, measured at rest
CIRCLE_S=30.             # longest circle; at 45 deg/s it takes 8 s
CIRCLE_STUCK_S=3.        # and this long without 5 deg of progress
CIRCLE_DRIFT_M=.25       # farther than this from its place, measured by the legs: stop
CIRCLE_REST_S=1.         # from the end of the yaw to the measurement
LEG_IDL=tuple(range(12)) # left then right: hip pitch, roll, yaw, knee, ankle pitch, roll
LEG_JOINTS=[['%s_%s_joint'%(side,part) for part in ('hip_pitch','hip_roll','hip_yaw','knee','ankle_pitch','ankle_roll')] for side in ('left','right')]


class Feet:
    """Where the pelvis is on the floor, by the legs alone: the lower foot stands still and the body moves over it. LowState has no position.
    A foot that slips is not seen."""
    def __init__(self,urdf):
        self.chains=[load_chain(urdf,names) for names in LEG_JOINTS];self.x=self.y=0.;self.old=None;self.farthest=0.
    def add(self,q,quaternion):
        w,x,y,z=quaternion;n=math.sqrt(w*w+x*x+y*y+z*z);w,x,y,z=w/n,x/n,y/n,z/n
        rows=((1-2*(y*y+z*z),2*(x*y-w*z),2*(x*z+w*y)),(2*(x*y+w*z),1-2*(x*x+z*z),2*(y*z-w*x)),(2*(x*z-w*y),2*(y*z+w*x),1-2*(x*x+y*y)))
        feet=[]
        for chain,joints in zip(self.chains,(q[:6],q[6:])):
            p=chain_fk(chain,joints)[:3,3];feet.append([sum(r*v for r,v in zip(row,p)) for row in rows])
        if self.old:
            stands=min((0,1),key=lambda i:feet[i][2]+self.old[i][2])
            self.x-=feet[stands][0]-self.old[stands][0];self.y-=feet[stands][1]-self.old[stands][1]
        self.old=feet;self.farthest=max(self.farthest,math.hypot(self.x,self.y))


def quaternion_yaw(q):
    if len(q)!=4 or not all(math.isfinite(v) for v in q):raise ValueError('invalid quaternion')
    norm=math.sqrt(sum(v*v for v in q))
    if norm<.5 or norm>1.5:raise ValueError('invalid quaternion norm')
    w,x,y,z=[v/norm for v in q]
    return math.degrees(math.atan2(2*(w*z+x*y),1-2*(y*y+z*z)))


def stick_moved(remote):
    """Walking sticks of the 40-byte R3 packet, with the deadzone of run_r1 (GamepadR3.hpp): lx, rx, ly."""
    lx,rx,_,_,ly=struct.unpack_from('<5f',bytes(remote),4)
    return not all(abs(v)<=.05 for v in (lx,rx,ly))


class Motion:
    """Whether the operator or the body moved since a past moment: the last stick use, and 15 s of heading every 0.05 s."""
    def __init__(self):
        self.stick_s=-math.inf;self.headings=deque(maxlen=300)
    def add(self,now,heading,stick):
        if stick:self.stick_s=now
        if not self.headings or now-self.headings[-1][0]>=.05:self.headings.append((now,heading))
    def since(self,stamp):
        def mean(end):
            rows=[h for t,h in list(self.headings) if end-.5<=t<=end]
            return statistics.mean(rows) if rows else None
        then,now=mean(stamp),mean(time.monotonic())
        return {'stick':self.stick_s>=stamp,'turned_deg':None if then is None or now is None else now-then}


class Superseded(InterruptedError):
    """Another command owns the arm now: the old one ends without touching it."""


def take_picture(client,out):
    """One new picture into the new folder `out`, or into the answer when out is None. The times are CLOCK_MONOTONIC, the same clock as in the agent."""
    start=time.monotonic();utc=datetime.now(timezone.utc).isoformat()
    code,data=client.GetImageSample();end=time.monotonic()
    payload=bytes(data) if data is not None else b''
    if code!=0 or not payload.startswith(b'\xff\xd8') or not payload.rstrip(b'\0').endswith(b'\xff\xd9'):
        raise RuntimeError('camera did not return a complete JPEG')
    if out is None:kept={'jpeg':base64.b64encode(payload).decode()}
    else:
        out.mkdir(parents=True,exist_ok=False);(out/'frame.jpg').write_bytes(payload);kept={'directory':str(out)}
    return {'capture':'done',**kept,'start':start,'end':end,'utc':utc,'sha256':hashlib.sha256(payload).hexdigest()}


def camera_worker(interface):
    """`robot_agent.py camera`: the always-open camera. Pictures only, no LowState, nothing is taken while idle.

    A line with a folder takes one picture, "-" answers with the picture itself, an empty line only asks whether the worker is alive."""
    requests=queue.Queue()
    def listen():
        for line in iter(sys.stdin.buffer.raw.readline,b''):requests.put(line.strip())
        os._exit(0)   # the agent is gone, also when it was killed, and even while an SDK call hangs
    threading.Thread(target=listen,daemon=True).start()
    try:
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize
        from unitree_sdk2py.go2.video.video_client import VideoClient
        ChannelFactoryInitialize(0,interface);client=VideoClient();client.SetTimeout(.5);client.Init()
    except Exception as exc:   # stderr goes nowhere: the agent logs this once
        print(json.dumps({'capture':'failed','error':repr(exc)}),flush=True);return
    print(json.dumps({'capture':'ready'}),flush=True)
    while True:
        line=requests.get()
        if not line:answer={'capture':'alive'}
        else:
            try:answer=take_picture(client,None if line==b'-' else Path(line.decode()))
            except Exception as exc:answer={'capture':'failed','error':str(exc)}
        print(json.dumps(answer),flush=True)


class Camera:
    """Keeps camera_worker open for the whole life of the service: opening it for every picture took 4 to 8 s."""
    READY_S=10.;TAKE_S=6.;GLANCE_S=2.;RETRY_PAUSE_S=.1;PING_S=5.;PAUSE_MIN_S=1.;PAUSE_MAX_S=30.
    def __init__(self,interface):
        self.argv=[sys.executable,str(Path(__file__).resolve()),'camera','--interface',interface]
        self.process=None;self.lock=threading.Lock();self.closed=threading.Event();self.wake=threading.Event()
        self.up=None   # None: not opened yet, True: open, False: the last opening failed
    def keep_open(self):
        """Open in the background, and open again after a death or a hang. Returns at once."""
        threading.Thread(target=self._keep,daemon=True).start()
    def _keep(self):
        pause=self.PAUSE_MIN_S
        while not self.closed.is_set():
            self.wake.clear()
            try:
                with self.lock:
                    try:
                        self._ensure();self.process.stdin.write(b'\n');self._reply(time.monotonic()+self.TAKE_S)
                    except Exception:
                        self._drop();raise
            except Exception as exc:
                self._note(False,exc);self.closed.wait(pause);pause=min(2*pause,self.PAUSE_MAX_S)
            else:
                self._note(True);pause=self.PAUSE_MIN_S
                if self.wake.wait(self.PING_S):self.closed.wait(self.PAUSE_MIN_S)   # the worker ended
    def _note(self,up,error=None):
        """One log line per change, not one per attempt."""
        if up!=self.up and not self.closed.is_set():
            print('camera open' if up else 'camera down, trying again: %s'%error,file=sys.stderr,flush=True)
        self.up=up
    def _ensure(self):   # the lock is held
        if self.closed.is_set():raise RuntimeError('camera closed')
        if self.process is not None and self.process.poll() is None:return
        self._drop()
        self.process=subprocess.Popen(self.argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,bufsize=0)
        self.buffer=b''
        threading.Thread(target=self._reap,args=(self.process,),daemon=True).start()
        answer=self._reply(time.monotonic()+self.READY_S)
        if answer['capture']!='ready':
            self._drop();raise RuntimeError(answer.get('error'))
    def _reap(self,process):
        process.wait();self.wake.set()   # no zombie, and a death while idle is seen at once
    def _drop(self):
        process,self.process=self.process,None
        if process:
            process.kill();process.wait();process.stdin.close();process.stdout.close()
    def _reply(self,deadline):
        while True:
            line,newline,rest=self.buffer.partition(b'\n')
            if newline:
                self.buffer=rest;at=line.find(b'{"capture"')   # the SDK may print, too, even without ending its line
                if at>=0:return json.JSONDecoder().raw_decode(line[at:].decode(errors='replace'))[0]
                continue
            # select only says that some bytes are there, so never readline: half a line would block past the deadline.
            left=deadline-time.monotonic()
            if left<=0 or not select.select([self.process.stdout],[],[],left)[0]:raise TimeoutError('the open camera does not answer')
            data=os.read(self.process.stdout.fileno(),65536)
            if not data:raise RuntimeError('the open camera ended')
            self.buffer+=data
    def take(self,attempts=5):
        """One new picture: its folder, and when the camera was asked and answered."""
        with self.lock:
            # The camera is known to be down: do not wait for it, the caller has the one-shot path.
            if self.up is False:raise RuntimeError('the camera is not open')
            try:
                self._ensure()
                deadline=time.monotonic()+self.TAKE_S
                for _ in range(attempts):
                    directory='/tmp/r1_p4_capture_'+uuid.uuid4().hex
                    self.process.stdin.write((directory+'\n').encode());answer=self._reply(deadline)
                    if answer['capture']=='done' and answer['directory']==directory:return directory,answer
                    time.sleep(self.RETRY_PAUSE_S)
                raise RuntimeError(answer.get('error'))
            except Exception:
                self._drop()   # our own child; the keeper opens a new one
                raise
    def glance(self):
        """The newest picture in the answer, no file. Waits only for another glance, not for a search that uses the camera, and never opens it."""
        if self.up is not True or not self.lock.acquire(timeout=.05):raise RuntimeError('the camera is not free')
        try:
            if self.process is None or self.process.poll() is not None:raise RuntimeError('the camera is not open')
            try:self.process.stdin.write(b'-\n');answer=self._reply(time.monotonic()+self.GLANCE_S)
            except Exception:
                self._drop();raise   # a late answer must not be taken for the next one
        finally:self.lock.release()
        if answer['capture']!='done':raise RuntimeError(answer.get('error'))
        return answer
    def close(self):
        self.closed.set();self.wake.set();process=self.process
        if process:process.kill()   # ends a picture that is being taken
        with self.lock:self._drop()


def check_runtime_processes(runtime_root,proc_root=Path('/proc')):
    """Preflight only: inspect process metadata; never stop another controller."""
    expected=(Path(runtime_root)/'controller/build/run_r1').resolve()
    owners=[];senders=[]
    # Quest teleop (vendor IK stream/targets) only sends UDP to run_r1 and acts
    # only while START is on; require_walk_search_mode gates that via status.env
    # high_teleop. These experimental senders have no START gate, so keep them out.
    conflicts={'run_r1_policy_rollout.py','run_r1_upstream_ik_stream.py'}
    for proc in proc_root.iterdir():
        if not proc.name.isdigit():continue
        try:
            args=proc.joinpath('cmdline').read_bytes().split(bytes([0]))
            args=[a.decode(errors='replace') for a in args if a]
            if not args:continue
            if Path(args[0]).name=='run_r1':owners.append((proc.name,(proc/'exe').resolve()))
            if any(Path(a).name in conflicts for a in args):senders.append(proc.name)
        except (OSError,ValueError):continue
    if len(owners)!=1 or owners[0][1]!=expected:
        raise RuntimeError('P4 owner required as sole run_r1; observed '+str([(pid,str(path)) for pid,path in owners]))
    if senders:raise RuntimeError('competing Quest/policy sender detected, PID '+','.join(senders)+'; stop its service before P4')
    return {'owner_pid':owners[0][0],'owner':str(expected)}


def require_walk_search_mode(path=Path('/run/hb/status.env'), now_s=None):
    """R2+A or R2+X with Quest START off. In R2+X the owner also needs assist_teleop_mode_enabled."""
    try:
        values=dict(line.split('=',1) for line in path.read_text().splitlines() if '=' in line)
        stamp=int(values['updated_monotonic_ms'])
    except (OSError,ValueError,KeyError) as exc:
        raise RuntimeError('HB owner status unavailable for search') from exc
    now_ms=int(1000*(time.monotonic() if now_s is None else now_s))
    if stamp>now_ms+100 or now_ms-stamp>2000:
        raise RuntimeError('HB owner status stale for search')
    if (values.get('high_alive')!='1' or values.get('high_armed')!='1' or
        values.get('remote_alive')!='1' or values.get('high_state')!='LOCOMOTION' or
        values.get('high_mode') not in ('walk','teleop')):
        raise RuntimeError('object search requires armed R2+A or R2+X locomotion')
    # START on = Quest owns arms/head/base. Missing or unknown (older owner) blocks too.
    if values.get('high_teleop')!='0':
        raise RuntimeError('Quest teleop START is on (high_teleop='+values.get('high_teleop','missing')+'); press START to turn teleop off')
    return values


class Lowered(Exception):
    """The order was cancelled while the arm points over a desk: it goes back the way it came."""


class Stuck(Exception):
    """The arm does not follow because something holds it: it goes back the way it came."""


def bend(start,via,end,cfg):
    """(duration, at): one smooth way from start to end that bends towards via and never stops there; at(t) gives the joints.

    Two quintic ramps overlap, so speed and acceleration have no steps. The time is stretched until both stay within the limits."""
    first,second=ramp_duration(start,via,cfg),ramp_duration(via,end,cfg);begin=LIFT_OVERLAP*first
    total=max(first,begin+second)
    def way(t):
        return [a+b-c for a,b,c in zip(interpolate(start,via,t,first),interpolate(via,end,t-begin,second),via)]
    scale=max(stretch(way,total,cfg),cfg['ramp_min_s']/total)
    return total*scale,lambda t:way(t/scale)


def stretch(way,total,cfg,steps=150):
    """How many times longer the way must take to stay within the speed and acceleration limits (below 1: it could be faster)."""
    h=total/steps;rows=[way(i*h) for i in range(steps+1)];scale=0.
    for i,values in enumerate(zip(*rows)):
        kind='arm_max' if i<len(ARM_JOINTS) else 'max'
        speed=max(abs(b-a) for a,b in zip(values,values[1:]))/h
        change=max(abs(a-2*b+c) for a,b,c in zip(values,values[1:],values[2:]))/h/h
        scale=max(scale,speed/cfg[kind+'_velocity_rad_s'],math.sqrt(change/cfg[kind+'_acceleration_rad_s2']))
    return scale


def turn_back(way,reached,cfg):
    """(duration, at): from the running way(t) at t=reached smoothly back to its start on the same path. The arm goes on a little first."""
    turn=1.;pace=min(1.,cfg['arm_return_max_velocity_rad_s']/cfg['arm_max_velocity_rad_s'])   # of the way back, 1 on the way out
    while True:
        def at(t,turn=turn):
            u=min(1.,t/turn)   # the pace falls from +1 to -pace as a quintic; this is its integral
            return way(max(0.,reached+turn*(u-(1+pace)*u**4*(2.5+u*(u-3)))-pace*max(0.,t-turn)))
        total=turn+(reached+turn*(1-pace)/2)/pace
        if turn>=4. or stretch(at,total,cfg)<=1.02:return total,at
        turn+=.25


class RobotState:
    def __init__(self,interface):
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize,ChannelSubscriber
        from unitree_sdk2py.idl.unitree_hg.msg.dds_ import LowState_
        self.lock=threading.Lock();self.item=None;self.motion=Motion()
        self.idle=lambda:False;self.picture_s=-math.inf   # whether the owner needs no fast states now; the last picture request
        self.samples=deque(maxlen=500)   # for pictures: at least 2 s, at most one sample per 4 ms
        def update(msg):
            try:
                now=time.monotonic();q=[float(msg.motor_state[i].q) for i in IDL]
                dq=[float(msg.motor_state[i].dq) for i in IDL]
                if not all(math.isfinite(v) for v in q+dq):return
                wrapped=quaternion_yaw(list(msg.imu_state.quaternion))
                with self.lock:
                    old=self.item
                    if old and old['tick']==int(msg.tick):return
                    heading=unwrap(old['body_heading_deg'] if old else None,wrapped)
                    dt=now-old['time_s'] if old else 0
                    speed=(heading-old['body_heading_deg'])/dt if dt>1e-4 else 0
                    self.motion.add(now,heading,stick_moved(msg.wireless_remote))
                    self.item={'time_s':now,'tick':int(msg.tick),'q':q,'dq':dq,
                        'legs':[float(msg.motor_state[i].q) for i in LEG_IDL],'quaternion':[float(v) for v in msg.imu_state.quaternion],
                        'head_yaw_deg':math.degrees(q[10]),'head_speed_deg_s':math.degrees(dq[10]),
                        'head_pitch_deg':math.degrees(q[11]),'head_pitch_speed_deg_s':math.degrees(dq[11]),
                        'body_heading_deg':heading,'body_speed_deg_s':speed,
                        'waist_roll_rad':float(msg.motor_state[12].q),
                        'waist_yaw_rad':float(msg.motor_state[13].q),
                        'waist_yaw_deg':math.degrees(float(msg.motor_state[13].q)),
                        'waist_speed_deg_s':math.degrees(float(msg.motor_state[13].dq))}
                    if not self.samples or now-self.samples[-1][0]>=.004:
                        motors=[msg.motor_state[i] for i in PICTURE_JOINTS];imu=msg.imu_state
                        self.samples.append((now,int(msg.tick),[m.q for m in motors],[m.dq for m in motors],
                            list(imu.quaternion),list(imu.gyroscope)))
            except (ValueError,IndexError,AttributeError,struct.error):return
        ChannelFactoryInitialize(0,interface)
        # A handler would decode every message in Python, 500 to 1000 per second: most of a CPU core. Only the newest one counts.
        self.sub=ChannelSubscriber('rt/lowstate',LowState_);self.sub.Init()
        def read():
            while True:
                msg=self.sub.Read(5.)
                if msg is not None:update(msg)
                time.sleep(IDLE_LOWSTATE_PERIOD_S if time.monotonic()-self.picture_s>1. and self.idle() else LOWSTATE_PERIOD_S)
        threading.Thread(target=read,daemon=True).start()
    def latest(self):
        with self.lock:s=dict(self.item) if self.item else None
        if not s or time.monotonic()-s['time_s']>.2:raise TimeoutError('no fresh LowState')
        if not all(math.isfinite(s[k]) for k in ('waist_yaw_rad','waist_yaw_deg','waist_speed_deg_s')):
            raise ValueError('nonfinite waist yaw state')
        return s
    def write_observation(self,shot,interface,wait_s=.5):
        """capture.json next to the picture."""
        (Path(shot['directory'])/'capture.json').write_text(json.dumps(self.observation(shot,interface,wait_s),indent=2)+'\n')
    def observation(self,shot,interface,wait_s=.5):
        """The schema of capture_observation.py with the state of the time of the request."""
        start,end=shot['start'],shot['end'];self.picture_s=time.monotonic();deadline=self.picture_s+wait_s
        while True:
            with self.lock:rows=list(self.samples)
            if (rows and rows[-1][0]>=end) or time.monotonic()>=deadline:break
            time.sleep(.005)
        midpoint=(start+end)/2
        nearest=min(rows,key=lambda r:abs(r[0]-midpoint),default=None)
        if nearest is None or abs(nearest[0]-midpoint)>.2:raise RuntimeError('no LowState near the picture')
        def state(r):
            if r is None:return None
            now,tick,q,dq,quaternion,gyroscope=r;names=PICTURE_JOINTS.values()
            return {'received_monotonic_s':now,'robot_tick':tick,'q_rad':{n:float(v) for n,v in zip(names,q)},
                'dq_rad_s':{n:float(v) for n,v in zip(names,dq)},
                'imu_quaternion_wxyz':quaternion,'imu_gyroscope_rad_s':gyroscope}
        return {'schema':'happy_baby_r1.image_state_observation','schema_version':1,'read_only':True,
            'motor_commands_sent':False,'joint_mapping':'develop RobotSpec: waist roll12/yaw13, head pitch29/yaw30','image':'frame.jpg','image_sha256':shot['sha256'],
            'host_utc_at_rpc_request':shot['utc'],'rpc_start_monotonic_s':start,'rpc_end_monotonic_s':end,
            'rpc_midpoint_proxy_monotonic_s':midpoint,'exposure_timestamp':None,
            'state_near_rpc_midpoint_proxy':state(nearest),
            'state_before_rpc':state(next((r for r in reversed(rows) if r[0]<=start),None)),
            'state_after_rpc':state(next((r for r in rows if r[0]>=end),None)),
            'state_rpc_proxy_gap_s':abs(nearest[0]-midpoint),'state_sample_count':len(rows),'interface':interface,
            'limit':'Receiver timestamps only, not synchronized exposure; camera buffering unknown. Waist roll slot availability depends on model.'}
    def require_safe_waist(self,s,band=(-WAIST_ENVELOPE_DEG,WAIST_ENVELOPE_DEG)):
        """band: degrees, wider only around a commanded waist turn."""
        waist=s['waist_yaw_rad']
        if not math.radians(band[0])<=waist<=math.radians(band[1]):
            raise ValueError('waist yaw outside %+.0f..%+.0fdeg search assumption: measured=%.3fdeg' % (*band,math.degrees(waist)))
        return s


def head_scan_limits(cfg):
    """Ramp limits of a head-only search turn. Arm motion and pointing keep the shared limits."""
    return dict(cfg,max_velocity_rad_s=cfg.get('head_scan_max_velocity_rad_s',cfg['max_velocity_rad_s']),
                max_acceleration_rad_s2=cfg.get('head_scan_max_acceleration_rad_s2',cfg['max_acceleration_rad_s2']))


class Agent:
    def __init__(self,a):
        self.a=a;self.cfg=json.loads((HERE/'target_control/config.json').read_text())
        self.info=runtime_info(Path(a.runtime_root),self.cfg);self.bounds=limits(self.info['urdf'],self.cfg)
        self.lockfile=open('/tmp/r1_target_control.sender.lock','w');fcntl.flock(self.lockfile,fcntl.LOCK_EX|fcntl.LOCK_NB)
        self.reader=RobotState(a.interface);self.camera=Camera(a.interface);self.lock=threading.RLock();self.cancel=threading.Event()
        self.sock=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);self.seq=0
        self.goal=None;self.body_goal=None;self.last_rpc=time.monotonic();self.last_error=None;self.stops=0
        self.enabled_at=None;self.pointing=self.point_band=self.guard=None
        self.waist_goal=None;self.waist_band=None   # (target rad, commanded at); allowed deg while the waist may be off centre
        self.reader.idle=self.idle
        self.thread=threading.Thread(target=self.loop,daemon=True);self.thread.start()
    def idle(self):
        """Nothing moves on behalf of this agent and nobody has asked it anything for a second."""
        return not (self.goal or self.body_goal or self.waist_goal or self.pointing) and time.monotonic()-self.last_rpc>1.
    def arms_at_rest(self,s):
        """Whether the measured arm joints are near default_arm_rad and still."""
        default=self.cfg['default_arm_rad']
        q_err=max(abs(a-b) for a,b in zip(s['q'][:len(ARM_JOINTS)],default))
        dq=s.get('dq')
        dq_max=max((abs(v) for v in dq[:len(ARM_JOINTS)]),default=0.) if dq else 0.
        return q_err<=ARM_REST_TOL_RAD and dq_max<=ARM_REST_SPEED_RAD_S
    def set_joints(self,joints,head_scan=False,follow=None,via=None,back=False):
        """Returns the new goal. via: arm joints to bend by; back: the arm returns, over via the same way backwards. follow: go on from the end of that goal (no step back to the sagged arm), only while it is still the current one."""
        require_walk_search_mode()
        validate_target(joints,self.bounds);s=self.safe_waist()
        arms=any(n in ARM_JOINTS for n in joints)
        with self.lock:
            if follow:self.require(follow)
            if arms:
                start=follow[1] if follow else s['q'];validate_target(dict(zip(JOINTS,start)),self.bounds)
                end=[joints.get(n,q) for n,q in zip(JOINTS,start)]
            else:
                # Head-only commands never lock or claim the 10 arm joints (packet arms=False).
                head_start=(follow[1] if follow else s['q'])[len(ARM_JOINTS):]
                default_arm=list(self.cfg['default_arm_rad'])
                start=default_arm+list(head_start)
                end=default_arm+[joints.get(n,q) for n,q in zip(HEAD_JOINTS,head_start)]
            validate_target(dict(zip(JOINTS,end)),self.bounds)
            now=time.monotonic()
            if self.enabled_at is None:self.enabled_at=now+.4
            # A head search turn starts at once, but never before this sender has upper-body authority.
            begin=max(now,self.enabled_at) if head_scan else now+.4
            limits=dict(self.cfg,arm_max_velocity_rad_s=self.cfg['arm_return_max_velocity_rad_s']) if back else self.cfg
            own=head_scan_limits(limits) if head_scan else dict(limits,ramp_min_s=limits['arm_ramp_min_s']) if arms and (back or not follow) else limits   # a correction stays slow
            duration,way=ramp_duration(start,end,own),None
            if via:
                a,b=(end,start) if back else (start,end)
                duration,way=bend(a,[via.get(n,q) for n,q in zip(JOINTS,b)],b,limits)
                if back:way=lambda t,forth=way:forth(duration-t)
            self.goal=goal=(start,end,begin,duration,arms,way)
            self.last_error=None
        return goal
    def safe_waist(self):
        """The latest state, with the waist inside the envelope or on the way to or from a commanded angle."""
        band=getattr(self,'point_band',None) or getattr(self,'waist_band',None);s=self.reader.latest()
        return self.reader.require_safe_waist(s) if band is None else self.reader.require_safe_waist(s,band)
    def drop_waist(self):
        """Give the waist back; the controller ramps it to zero. waist_band stays until the centre is measured."""
        with self.lock:
            if getattr(self,'waist_goal',None) is None:return
            self.waist_goal=None
            try:
                for _ in range(3):
                    self.sock.sendto(WAIST.pack(WAIST_MAGIC,self.seq&0xffffffff,0.,0),('127.0.0.1',WAIST_PORT));self.seq+=1
            except OSError:pass   # silence does the same
    def center_waist(self,timeout_s=4.):
        """Back to centre, confirmed by measurement. Does nothing when the waist was never turned."""
        if getattr(self,'waist_band',None) is None:return
        self.drop_waist();end=time.monotonic()+timeout_s;good=0;seen=None
        while True:
            s=self.reader.latest()
            if s['time_s']!=seen:
                seen=s['time_s']
                good=good+1 if abs(s['waist_yaw_deg'])<=WAIST_ENVELOPE_DEG and abs(s['waist_speed_deg_s'])<=2 else 0
            with self.lock:
                if self.waist_goal is not None:raise Superseded('another command turned the waist')
                if good>=3:self.waist_band=None;return
            if time.monotonic()>end:raise RuntimeError('waist did not return to centre: measured=%.1fdeg' % s['waist_yaw_deg'])
            time.sleep(.02)
    def move_waist(self,waist_deg,head_deg):
        """Turn waist and head together; returns when both are on their angles and still. No step is ever taken."""
        require_walk_search_mode()
        if not (math.isfinite(waist_deg) and abs(waist_deg)<=WAIST_MAX_DEG):raise ValueError('waist target outside +/-95deg')
        with self.lock:
            self.body_goal=None;self.yaw(0);first=self.safe_waist()['waist_yaw_deg']
            low,high=self.waist_band or (-WAIST_ENVELOPE_DEG,WAIST_ENVELOPE_DEG)
            self.waist_band=(min(low,waist_deg-WAIST_ENVELOPE_DEG),max(high,waist_deg+WAIST_ENVELOPE_DEG))
            began=time.monotonic();self.waist_goal=(math.radians(waist_deg),began)
        goal=self.set_joints({'head_yaw_joint':math.radians(head_deg)},head_scan=True)
        good=0;seen=None
        while True:
            self.require(goal);self.last_rpc=time.monotonic();s=self.safe_waist()
            if s['time_s']!=seen:
                seen=s['time_s']
                # A short turn starts inside the tolerance and at rest: it is over only after the waist has moved, or never will.
                begun=abs(waist_deg-first)<3 or abs(s['waist_yaw_deg']-first)>=3 or time.monotonic()-began>WAIST_STUCK_S
                on=(begun and abs(s['waist_yaw_deg']-waist_deg)<=WAIST_TOLERANCE_DEG and abs(s['head_yaw_deg']-head_deg)<=2 and
                    max(abs(s['waist_speed_deg_s']),abs(s['head_speed_deg_s']))<=2)
                good=good+1 if on else 0
                if good>=3:break
            elapsed=time.monotonic()-began
            if elapsed>WAIST_STUCK_S and abs(waist_deg-first)>2*WAIST_TOLERANCE_DEG and abs(s['waist_yaw_deg']-first)<3:
                self.drop_waist()
                reason='waist did not move: no waist support on port %d in the running controller, or the robot never stood quietly' % WAIST_PORT
                print(reason,file=sys.stderr,flush=True);raise RuntimeError(reason)
            if elapsed>WAIST_TURN_S:
                raise TimeoutError('waist turn did not settle: waist=%.1f/%.1f head=%.1f/%.1f' %
                                   (s['waist_yaw_deg'],waist_deg,s['head_yaw_deg'],head_deg))
            time.sleep(.03)
        with self.lock:
            self.require(goal);self.waist_band=(waist_deg-WAIST_ENVELOPE_DEG,waist_deg+WAIST_ENVELOPE_DEG)
        return {'waist_yaw_deg':s['waist_yaw_deg'],'head_yaw_deg':s['head_yaw_deg']}
    def require(self,goal):
        with self.lock:
            if self.goal is goal:return
            if self.goal is not None:raise Superseded('another command took the arm')
            raise RuntimeError(self.last_error) if self.last_error else InterruptedError('target cancelled')
    def yaw(self,rate):
        p=struct.pack('<IIfI',0x31593450,self.seq&0xffffffff,math.radians(rate),1)
        self.sock.sendto(p,('127.0.0.1',self.a.yaw_port));self.seq+=1
    circle=None   # the full circle that runs or ran last
    def start_circle(self,side):
        """All the way round to `side`. Returns at once; circle_state() has to be asked at least every 0.75 s, or the turn ends."""
        if side not in ('left','right'):raise ValueError('a circle goes left or right')
        require_walk_search_mode();self.center_waist();state=self.reader.latest();feet=Feet(self.info['urdf']);feet.add(state['legs'],state['quaternion'])
        now=time.monotonic();self.last_error=None
        with self.lock:
            if self.goal is not None:raise RuntimeError('the arms are still commanded')
            target=state['body_heading_deg']+(360. if side=='left' else -360.)
            self.circle={'phase':'turning','from':state['body_heading_deg'],'heading':state['body_heading_deg'],'target':target,'began':now,'progress':(now,0.),'feet':feet,'ended':None,'reason':None}
            self.last_rpc=now;self.body_goal=(target,now)
        return self.circle_state()
    def end_circle(self,reason=None):
        """Under the lock. No more yaw; how far it came is measured once it stands. reason: why it is no full circle."""
        circle=self.circle
        if circle and circle['phase']=='turning':circle.update(phase='resting',reason=reason,ended=time.monotonic())
        self.body_goal=None
    def watch_circle(self,state,now):
        """Under the lock, with every new state while a circle runs."""
        circle=self.circle
        if not circle or circle['phase'] not in ('turning','resting'):return
        circle['heading']=state['body_heading_deg'];circle['feet'].add(state['legs'],state['quaternion'])
        if circle['phase']=='resting':
            if now-circle['ended']>=CIRCLE_REST_S:circle['phase']='ended'
            return
        if self.reader.motion.stick_s>=circle['began']:raise RuntimeError('the operator moved the stick')
        if circle['feet'].farthest>CIRCLE_DRIFT_M:raise RuntimeError('the robot left its place by %.2fm'%circle['feet'].farthest)
        if now-circle['began']>CIRCLE_S:raise TimeoutError('circle timeout')
        turned=abs(circle['heading']-circle['from']);since,before=circle['progress']
        if turned-before>=5:circle['progress']=(now,turned)
        elif now-since>CIRCLE_STUCK_S:raise TimeoutError('the body does not turn')
        if abs(circle['target']-circle['heading'])<=CIRCLE_STOP_DEG:
            self.yaw(0);self.end_circle()
    def circle_state(self):
        with self.lock:
            circle=self.circle
            if circle is None:raise ValueError('no circle')
            if circle['phase']=='resting' and time.monotonic()-circle['ended']>2*CIRCLE_REST_S:circle.update(phase='ended',reason=circle['reason'] or 'no state after the turn')
            way=1 if circle['target']>circle['from'] else -1;turned=way*(circle['heading']-circle['from']);feet=circle['feet']
            return {'phase':circle['phase'],'reason':circle['reason'],'turned_deg':round(turned,1),'drift_m':round(math.hypot(feet.x,feet.y),3),
                    'farthest_m':round(feet.farthest,3),'seconds':round((circle['ended'] or time.monotonic())-circle['began'],2),
                    'complete':circle['phase']=='ended' and circle['reason'] is None and abs(turned-360.)<=CIRCLE_TOLERANCE_DEG}
    def stop(self):
        with self.lock:self.end_circle('stopped');self.yaw(0)
    def release(self):
        with self.lock:  # held for the 50 ms, so that no new goal can start in between and be lost
            self.end_circle('stopped');self.goal=None;self.enabled_at=None;self.yaw(0);self.drop_waist()
            for _ in range(5):
                self.sock.sendto(packet(self.seq,[0.]*12,False),('127.0.0.1',self.cfg['udp_port']));self.seq+=1;time.sleep(.01)
    def loop(self):
        while not self.cancel.wait(1/self.cfg['stream_hz']):
            try:
                with self.lock:
                    now=time.monotonic();state=self.reader.latest()
                    waist=getattr(self,'waist_goal',None)
                    if self.body_goal is not None or self.goal is not None or waist:
                        require_walk_search_mode(now_s=now)
                    if waist and self.reader.motion.stick_s>=waist[1]:
                        raise RuntimeError('the operator moved the stick')
                    if self.pointing and self.reader.motion.stick_s>=self.pointing['since_s']:
                        raise RuntimeError('the operator moved the stick')
                    self.watch_circle(state,now)
                    if self.body_goal is not None:
                        target,began=self.body_goal
                        if now-self.last_rpc>.75 or now-began>45:raise TimeoutError('body turn lease/timeout')
                        self.yaw(yaw_rate(target,state['body_heading_deg'],2.,45.,1.))
                    if now-self.last_rpc>35:raise TimeoutError('search RPC lease expired')
                    if waist:
                        self.sock.sendto(WAIST.pack(WAIST_MAGIC,self.seq&0xffffffff,waist[0],1),('127.0.0.1',WAIST_PORT));self.seq+=1
                    if self.goal:
                        start,end,begin,duration,arms,way=self.goal
                        t=min(max(0.,now-begin),duration)
                        values=way(t) if way else interpolate(start,end,t,duration)
                        if arms and getattr(self,'guard',None):values=self.hold_back(values,state['q'],now)
                        self.sock.sendto(packet(self.seq,values,now>=self.enabled_at,arms=arms,head=True),('127.0.0.1',self.cfg['udp_port']));self.seq+=1
            except Exception as exc:
                with self.lock:
                    self.last_error=str(exc);self.end_circle(str(exc));self.drop_waist()
                    try:
                        self.yaw(0)
                        self.sock.sendto(packet(self.seq,[0.]*12,False),('127.0.0.1',self.cfg['udp_port']));self.seq+=1
                    except OSError:pass
                    self.goal=None;self.enabled_at=None
    def hold_back(self,values,q,now):
        """Under the lock. The raised arm's command stays within STUCK_RAD of the measured joints; a pointing that stays there and gets no farther is stuck."""
        guard,values=self.guard,list(values)
        outward=self.pointing and self.pointing['phase']!='returning' and max(abs(q[i]-guard['from'][i]) for i in guard['joints'])>STUCK_MOVED_RAD
        for i in guard['joints']:
            ahead=values[i]-q[i]
            if abs(ahead)<=STUCK_RAD or not outward:guard['behind'].pop(i,None)
            else:
                past=guard['behind'].setdefault(i,[]);past.append((now,q[i]))   # where the joint was since it fell behind
                while len(past)>1 and now-past[1][0]>=STUCK_S:past.pop(0)
                if now-past[0][0]>=STUCK_S and math.copysign(1.,ahead)*(q[i]-past[0][1])<STUCK_PROGRESS_RAD:self.pointing['stuck']=True
            if abs(ahead)>STUCK_RAD:values[i]=q[i]+math.copysign(STUCK_RAD,ahead)
        guard['sent']=values
        return values
    def back_out(self,goal,first):
        """A stuck arm goes back along the way it was sent, starting from where it got to and not from where it was told to be."""
        start,end,_,duration,arms,way=first
        way=way or (lambda t:interpolate(start,end,t,duration))
        q=self.reader.latest()['q'];joints,sent=self.guard['joints'],self.guard['sent']
        reached=min((duration*i/60 for i in range(61)),key=lambda s:max(abs(way(s)[i]-q[i]) for i in joints))
        turn=max(1.875*reached,self.cfg['ramp_min_s'])
        def at(t):   # it begins with the last command that was sent, so that nothing steps
            left=1.-interpolate([0.],[1.],t,turn)[0]
            return [a+(s-c)*left for a,s,c in zip(way(reached*left),sent,way(reached))]
        scale=max(stretch(at,turn,dict(self.cfg,**BACK_OUT_SPEED)),self.cfg['ramp_min_s']/turn)
        with self.lock:
            self.require(goal);self.goal=goal=(at(0.),start,time.monotonic(),turn*scale,arms,lambda t:at(t/scale))
        self.wait_motion_window(goal,goal[3]+.4)
        return goal
    def wait_motion_window(self,goal,duration_s):
        """Watch this goal for duration_s; returns the measured joints of the window."""
        began=time.monotonic();rows=[]
        while time.monotonic()-began<duration_s:
            self.require(goal)
            if self.pointing and self.pointing.get('lower') and self.pointing['phase']!='returning':raise Lowered()
            if self.pointing and self.pointing.get('stuck') and self.pointing['phase']!='returning':raise Stuck()
            self.last_rpc=time.monotonic()
            rows.append(dict(zip(JOINTS,self.safe_waist()['q'])))
            time.sleep(.03)
        self.safe_waist();self.require(goal)
        return rows
    def reaim(self,t,before,now):
        """The arm joints for the same object after waist and body gave way under the raised arm; None when that is not known.

        before, now: states when the target was taken and in the hold. One degree of the waist is one degree of the finger."""
        from vision_geometry import body_to_waist,point_arm,waist_to_body
        point,side=t.get('approximate_target_waist_xyz_m'),t['selected_arm']
        if point is None:return None
        names=[n for n in ARM_JOINTS if n.startswith(side)];urdf=self.info['urdf']
        waist=lambda s:{'waist_roll_joint':s['waist_roll_rad'],'waist_yaw_joint':s['waist_yaw_rad']}
        x,y,z=waist_to_body(point,waist(before),urdf)
        a=-math.radians(now['body_heading_deg']-before['body_heading_deg'])
        point=body_to_waist([x*math.cos(a)-y*math.sin(a),x*math.sin(a)+y*math.cos(a),z],waist(now),urdf)
        arm=point_arm(urdf,side,point,self.cfg,[t['joints_rad'][n] for n in names])
        if not arm['solved'] or max(abs(arm['joints_rad'][n]-t['joints_rad'][n]) for n in names)>REAIM_MAX_RAD:return None
        return {**t['joints_rad'],**arm['joints_rad']}
    def lift(self,t,s):
        """The joints to bend by when the straight way would sweep into what carries the object, else None."""
        from vision_geometry import waist_to_body
        point,side=t.get('approximate_target_waist_xyz_m'),t['selected_arm'];raised=False
        if point is not None:
            x,y,z=waist_to_body(point,{'waist_roll_joint':s['waist_roll_rad'],'waist_yaw_joint':s['waist_yaw_rad']},self.info['urdf'])
            raised=z>RAISED_M and math.hypot(x,y)<POINT_FAR_M
        if not (raised or t.get('at_desk')):return None
        return dict(zip([n for n in ARM_JOINTS if n.startswith(side)],LIFT_RAD[side]))
    def lower(self,goal,via):
        """After a cancel: the arm goes back over the desk edge, from the middle of the way or from the object. Returns when it is down."""
        start,_,begin,duration,arms,way=goal;turning=time.monotonic()+TURN_PLAN_S;reached=turning-begin
        if way and reached<duration:
            if reached<=TURN_PLAN_S:return goal   # it has not moved yet
            back,at=turn_back(way,reached,self.cfg)   # the arm goes on meanwhile
            self.wait_motion_window(goal,max(0.,turning-time.monotonic()))
            with self.lock:
                self.require(goal);self.goal=goal=(at(0.),start,turning,back,arms,at)
            self.wait_motion_window(goal,turning+back-time.monotonic())
            return goal
        self.wait_motion_window(goal,begin+duration-time.monotonic())   # a correction that still runs ends first
        return self.retract(goal,via)
    def retract(self,goal,via):
        goal=self.set_joints(dict(zip(ARM_JOINTS,self.cfg['default_arm_rad'])),follow=goal,via=via,back=True)
        self.wait_motion_window(goal,goal[3]+.55)   # .4s begin delay + .15s settle margin so final neutral packet lands before release
        return goal
    def point(self,t,since_s):
        """Ramp to the target in one go with the droop of the arm already in the command, hold, back to neutral. Every way out releases the arm.

        Only when the finger is still more than AIM_OK_DEG off, because the body leaned or the arm hangs otherwise, it is corrected once.

        While the arm is on the target (phase 'holding') a 'hold' request keeps it there longer or lowers it, up to HOLD_LIMIT_S.
        Near something raised the arm goes and returns over the lift; there a 'lower' request ends the pointing the same way back."""
        from vision_geometry import compensate_point
        vision=dict(json.loads((POINTING/'vision_config.json').read_text()),point_compensation_gain=SAG_GAIN);side=t['selected_arm']
        names=[n for n in ARM_JOINTS if n.startswith(side)];before=self.reader.latest()
        # The raised arm pulls at the waist. The target is in the waist frame and reaim() takes the change out, so the limit follows the pose
        # at the start; the joint itself reaches far beyond it.
        low,high=getattr(self,'waist_band',None) or (-WAIST_ENVELOPE_DEG,WAIST_ENVELOPE_DEG);waist=math.degrees(before['waist_yaw_rad'])
        self.reader.require_safe_waist(before,(low-WAIST_POINT_START_DEG,high+WAIST_POINT_START_DEG))
        if t['policy_sha256']!=self.info['policy_sha256']:raise ValueError('policy mismatch')
        def off_target(rows):
            return max(abs(statistics.median(r[n] for r in rows)-t['joints_rad'][n]) for n in names)
        via=self.lift(t,before)
        state={'phase':'moving','since_s':since_s,'until_s':0.,'max_joint_error_deg':None,'lifted':via is not None};goal=None
        try:
            self.pointing=state;self.point_band=min(low,waist-WAIST_ENVELOPE_DEG),max(high,waist+WAIST_ENVELOPE_DEG)
            self.guard={'joints':[JOINTS.index(n) for n in names],'from':before['q'],'behind':{}}
            hangs=dict(zip(names,droop(self.info['urdf'],side,[t['joints_rad'][n] for n in names])))
            def command(joints):   # what is sent so that the arm ends at these joints
                return {**joints,**{n:min(max(joints[n]+hangs[n],self.bounds[n][0]),self.bounds[n][1]) for n in names}}
            goal=first=self.set_joints(command(t['joints_rad']),via=via)
            rows=self.wait_motion_window(goal,.4+goal[3]+ARRIVE_S)
            # An arm that is still far behind either catches up or is stuck, and then goes back the way it came. Reported as holding it would
            # be released on the spot, over the desk.
            while self.guard['behind']:rows=self.wait_motion_window(goal,.15)
            arrived=time.monotonic()
            state.update(phase='holding',max_joint_error_deg=math.degrees(off_target(rows[-5:])))
            # Where the arm ended, from the encoders, as soon as it hangs still.
            while True:
                rows=self.wait_motion_window(goal,.5);fix=compensate_point(t['joints_rad'],rows,side,self.bounds,vision)
                if fix['reason']!='unstable_feedback' or time.monotonic()-arrived>self.cfg['hold_s']:break
            if fix['reason']=='unstable_feedback' and max(max(r[n] for r in rows)-min(r[n] for r in rows) for n in names)<SWAY_MAX_RAD:
                # It keeps swaying a little: its middle is still a better aim than an arm that hangs 8 deg low.
                rows=[{n:statistics.median(r[n] for r in rows) for n in names}]*10;fix=compensate_point(t['joints_rad'],rows,side,self.bounds,vision)
            if fix['reason'] in (None,'error_small'):
                aimed=self.reaim(t,before,self.safe_waist())
                if aimed:
                    # The arm hangs as far below the new aim as it hangs below the old one.
                    moved=[{n:r[n]+aimed[n]-t['joints_rad'][n] for n in names} for r in rows]
                    again=compensate_point(aimed,moved,side,self.bounds,vision)
                    if again['applied'] or again['reason']=='error_small' and max(abs(aimed[n]-t['joints_rad'][n]) for n in names)>math.radians(1):
                        t=dict(t,joints_rad=aimed);fix=again if again['applied'] else {**again,'applied':True,'joints_rad':aimed}
            if fix['applied']:
                measured=[statistics.median(r[n] for r in rows) for n in names]
                off=finger_angle_deg(self.info['urdf'],side,measured,[t['joints_rad'][n] for n in names])
                if off<=AIM_OK_DEG:fix={'applied':False,'reason':'finger_on_target','joints_rad':None}
                fix['finger_off_deg']=round(off,2)
            if fix['applied']:
                goal=self.set_joints(command(fix['joints_rad']),follow=goal)
                self.wait_motion_window(goal,goal[3]+.9);rows=self.wait_motion_window(goal,.5)
            error=off_target(rows)
            while time.monotonic()<max(arrived+self.cfg['hold_s']-ARRIVE_S,min(state['until_s'],arrived+HOLD_LIMIT_S)):self.wait_motion_window(goal,.05)
            state['phase']='returning';held=time.monotonic()-arrived
            goal=self.retract(goal,via)
        except Lowered:
            state['phase']='returning';goal=self.lower(goal,via)
            raise InterruptedError('target cancelled') from None
        except Stuck:
            state['phase']='returning';goal=self.back_out(goal,first)
            return {'status':'arm_stuck','encoder_tracking_verified':False,'owner_policy_ack_available':False}
        finally:
            with self.lock:
                if self.pointing is state:self.pointing=self.point_band=self.guard=None
                if self.goal is goal or self.goal is None:self.release()
        return {'status':'command_completed','encoder_tracking_verified':False,'held_s':round(held,2),
                'compensation':{k:v for k,v in fix.items() if k!='joints_rad'},'max_joint_error_deg':math.degrees(error),
                'owner_policy_ack_available':False}
    def request(self,method,params):
        # These three only watch and time a pointing: they do not renew the lease of the process that commands the motion.
        if method=='glance':   # an error is part of the result: a failed request would release the arm
            try:
                shot=self.camera.glance();record=self.reader.observation(shot,self.a.interface,.1)
                heading=quaternion_yaw(record['state_near_rpc_midpoint_proxy']['imu_quaternion_wxyz'])
                return {'jpeg':shot['jpeg'],'record':record,'body_heading_deg':unwrap(self.reader.latest()['body_heading_deg'],heading),
                        'stick_s':max(self.reader.motion.stick_s,-1.)}
            except Exception as exc:return {'unavailable':str(exc)}
        if method=='pointing':return dict(self.pointing or {'phase':None})
        if method=='head_state':
            try:
                s=self.reader.latest()
                return {'pitch_rad':s['q'][11],'yaw_rad':s['q'][10],'dpitch_rad_s':s['dq'][11],'dyaw_rad_s':s['dq'][10],'age_s':time.monotonic()-s['time_s']}
            except Exception as exc:return {'unavailable':str(exc)}
        if method=='hold':
            state=self.pointing
            if state:state['until_s']=time.monotonic()+float(params['seconds'])
            return {'status':state['phase'] if state else None}
        if method=='lower':   # a cancelled order: the arm returns over the desk edge when it went over it, else like 'release'
            with self.lock:
                state=self.pointing
                if state and state['lifted'] and self.goal is not None:
                    state['lower']=True
                    return {'status':'lowering'}
            method='release'
        self.last_rpc=time.monotonic()
        if method in ('stop','release'):self.stops+=1
        if method=='clock':return {'time_s':time.monotonic()}
        if method=='stop':self.release();self.center_waist();return {'status':'released'}
        if method=='stop_body':self.stop();return {'status':'body_stopped'}   # the head and arm goal stay
        if method=='release':
            self.release();self.last_error=None   # a fault seen while nothing was commanded (an expired lease during a walk) must not block the next motion
            self.center_waist(1.9)   # inside the 2 s that the assistant waits for this answer
            return {'status':'released'}
        if self.last_error and method not in ['rest_arms','state','circle','circle_state']:raise RuntimeError(self.last_error)
        if method=='circle_state':return self.circle_state()   # also after a fault: it tells how far the robot came
        if method=='state':
            # A previous motion/lease/state fault must not hide fresh telemetry.
            # latest() still enforces freshness and the waist envelope. Motion
            # faults remain latched until rest_arms/set_joints establishes a goal.
            state=self.reader.latest()
            return dict(state,moved_since=self.reader.motion.since(params['since_s'])) if 'since_s' in params else state
        if method=='rest_arms':
            check_runtime_processes(self.a.runtime_root)
            require_walk_search_mode();self.center_waist()
            self.stop()
            # Head-only packet (arms=False): triggers run_r1 H4 authorization so any active
            # gesture/manner retracts cleanly via RetractSafety() without locking arm encoders.
            # When the arms are already at rest, keep the short command window; when raised or
            # moving, wait (bounded) past enabled_at until they return near default_arm_rad.
            goal=self.set_joints({'head_yaw_joint':0.,'head_pitch_joint':0.})
            began=time.monotonic();min_wait=self.cfg.get('rest_command_s',.1)
            max_wait=max(min_wait,self.cfg.get('rest_wait_s',ARM_REST_WAIT_S))
            good=0;seen=None;already_rested=self.arms_at_rest(self.reader.latest())
            while True:
                self.require(goal)
                now=time.monotonic();self.last_rpc=now
                s=self.reader.latest()
                if s['time_s']!=seen:
                    seen=s['time_s']
                    good=good+1 if self.arms_at_rest(s) else 0
                elapsed=now-began
                if already_rested and good>=1 and elapsed>=min_wait:break
                if now>=(self.enabled_at or 0.) and good>=3 and elapsed>=min_wait:break
                if elapsed>=max_wait:break
                time.sleep(.03)
            return {'status':'rest_commanded_without_tracking_gate'}
        if method=='move_waist':return self.move_waist(float(params['waist_deg']),float(params['head_yaw_deg']))
        if method=='move_head':
            self.set_joints({'head_yaw_joint':math.radians(params['yaw_deg'])},head_scan=True);return None
        if method=='circle':return self.start_circle(params['side'])
        if method=='move_body':
            require_walk_search_mode();self.center_waist()   # never a step with a turned waist
            target=float(params['heading_deg']);s=self.reader.latest()
            delta=target-s['body_heading_deg']
            if not math.isfinite(target) or abs(delta)>181:
                raise ValueError('single turn exceeds 180deg plus 1deg telemetry drift')
            # Search uses an earlier IMU sample. Clamp transport-time drift so
            # the command actually sent to the owner never exceeds 180deg.
            bounded=s['body_heading_deg']+max(-180.,min(180.,delta))
            with self.lock:self.body_goal=(bounded,time.monotonic())
            return None
        if method=='capture':
            require_walk_search_mode()
            self.safe_waist()
            # Each retry records a new RPC/image/state pair; never re-use the
            # timestamp or encoder sample of an unsuccessful JPEG request.
            started=time.monotonic();stops=self.stops
            try:
                directory,shot=self.camera.take();self.reader.write_observation(shot,self.a.interface);attempts=0
            except Exception as exc:print('open camera: %s; one picture at a time'%exc,file=sys.stderr,flush=True);attempts=3
            for attempt in range(attempts):
                # A cancelled search or the end of the agent does not wait for more slow attempts.
                if self.stops!=stops or self.camera.closed.is_set():raise Superseded('capture cancelled')
                if attempt and time.monotonic()-started>CAPTURE_BUDGET_S:attempt-=1;break
                directory='/tmp/r1_p4_capture_'+uuid.uuid4().hex
                process=subprocess.run([sys.executable,str(HERE/'capture_observation.py'),'--interface',self.a.interface,'--output-dir',directory],capture_output=True,text=True,timeout=10)
                if not process.returncode:break
                if 'camera did not return a complete JPEG' not in process.stderr:break
            if attempts and process.returncode:raise RuntimeError('capture failed after %d attempt(s): ' % (attempt+1)+process.stderr[-1000:])
            record=json.loads((Path(directory)/'capture.json').read_text());s=record['state_near_rpc_midpoint_proxy']
            waist=s['q_rad'].get('waist_yaw_joint')
            low,high=getattr(self,'waist_band',None) or (-WAIST_ENVELOPE_DEG,WAIST_ENVELOPE_DEG)
            if waist is None or not math.isfinite(waist) or not math.radians(low)<=waist<=math.radians(high):
                measured=math.degrees(waist) if waist is not None and math.isfinite(waist) else float('nan')
                raise ValueError('capture waist yaw outside %+.0f..%+.0fdeg search assumption: measured=%.3fdeg' % (low,high,measured))
            heading=quaternion_yaw(s['imu_quaternion_wxyz'])
            heading=unwrap(self.reader.latest()['body_heading_deg'],heading)
            return {'capture_dir':directory,'captured_at_s':record['rpc_midpoint_proxy_monotonic_s'],
                'pose':{'time_s':s['received_monotonic_s'],'head_yaw_deg':math.degrees(s['q_rad']['head_yaw_joint']),
                        'body_heading_deg':heading,'waist_yaw_deg':math.degrees(waist)}}
        if method=='execute_target':
            # A target is in the waist frame: of the turned waist it was planned for, or of the centred one.
            planned=params['target'].get('waist_yaw_deg')
            if planned is None:self.center_waist()
            elif getattr(self,'waist_goal',None) is None or abs(self.reader.latest()['waist_yaw_deg']-planned)>WAIST_DRIFT_DEG:
                raise ValueError('the waist is not where the target was planned')
            self.stop();return self.point(params['target'],float(params.get('since_s',time.monotonic())))
        raise ValueError('unknown method')


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('mode',choices=['serve','rpc','camera'])
    p.add_argument('--port',type=int,default=5572);p.add_argument('--yaw-port',type=int,default=5571)
    p.add_argument('--interface',default='eth10');p.add_argument('--runtime-root',default='/home/unitree/HB')
    a=p.parse_args()
    if a.mode=='camera':return camera_worker(a.interface)
    if a.mode=='rpc':
        request=json.load(sys.stdin)
        with socket.create_connection(('127.0.0.1',a.port),3) as sock:
            sock.settimeout(55);sock.sendall((json.dumps(request)+'\n').encode())
            response=sock.makefile('r').readline(2000000)
            if not response:raise RuntimeError('agent disconnected')
            sys.stdout.write(response)
        return
    agent=Agent(a);agent.camera.keep_open()
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            try:
                request=json.loads(self.rfile.readline(2000000));result=agent.request(request['method'],request.get('params',{}))
                response={'result':result}
            except Superseded as exc:response={'error':str(exc)}
            except Exception as exc:
                agent.release();response={'error':str(exc)}
            self.wfile.write((json.dumps(response)+'\n').encode())
    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address=True
        daemon_threads=True
    server=Server(('127.0.0.1',a.port),Handler)
    print('P4 agent listening on loopback; arm owner manually with R2+A or R2+X; Quest START must be off.',flush=True)
    def shutdown(*_):raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,shutdown)
    try:server.serve_forever(poll_interval=.1)
    except KeyboardInterrupt:pass
    finally:
        agent.cancel.set();agent.thread.join(2);agent.release();agent.camera.close();agent.sock.close();server.server_close()


if __name__=='__main__':main()
