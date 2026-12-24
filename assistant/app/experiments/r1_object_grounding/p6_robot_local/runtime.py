"""Robot-local single-task voice/vision/approach service. Shadow by default."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import fcntl
import collections
import gc
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import signal
import struct
import subprocess
import sys
import threading
import time
import types
import uuid
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer

ROOT=Path(__file__).resolve().parents[3];sys.path.insert(0,str(ROOT))
from ai_modules.navigation import obstacle_stop
from ai_modules.navigation.latest_slot import LatestSlot
from ai_modules.vision.camera_shadow_source import read_packet


def pack(header,jpeg):
    data=json.dumps(header).encode();return struct.pack('!I',len(data))+data+jpeg


def unpack(value):
    size=struct.unpack('!I',value[:4])[0]
    return json.loads(value[4:4+size]),value[4+size:]


def attach_pose(header,history):
    # Never borrow another image's pose or change its original capture time.
    match=next((h for h in history if h.get('sequence')==header.get('sequence')
                and h.get('remote_requested_monotonic_s')==header.get('remote_requested_monotonic_s')),None)
    result=dict(header)
    if match:
        for key in ('pose_sync','odom_sync','metadata_wait_s'):
            if key in match:result[key]=match[key]
    return result


def stale_input(stamp,now,max_age_s):
    """Drop old work before decode/tracking/DAC, without changing its clock."""
    if not math.isfinite(stamp) or not math.isfinite(now) or now<stamp:
        raise ValueError('invalid input capture clock')
    return now-stamp>max_age_s


def atomic(path,value):
    temp=path.with_suffix('.tmp');temp.write_text(json.dumps(value,allow_nan=False)+'\n');temp.replace(path)


def handoff_zero(command,controller):
    """Owner Hello establishes a new slew clock; first command must be zero."""
    controller.vx=0.
    if hasattr(controller,'wz'):controller.wz=0.
    return dict(command,vx_mps=0.,wz_radps=0.)


PRIORITY_CAPTURE_PERIOD_S = .02   # a standing look asks for the next picture as soon as the last one is processed; only a floor, so that no loop spins
WALK_CAPTURE_PERIOD_S = 1 / 6     # while walking, and for the rest of a round in which the camera could not keep up


def capture_period(standing,slow=False):
    return PRIORITY_CAPTURE_PERIOD_S if standing and not slow else WALK_CAPTURE_PERIOD_S


def look_record(stamps,slow,decided=None):
    """What the camera achieved in one standing look, for the log: nobody has measured it on the robot before."""
    span=stamps[-1]-stamps[0]
    return {'pictures':len(stamps),'span_s':round(span,3),'pictures_per_s':round((len(stamps)-1)/span,1) if span>0 else None,
            'fallback':slow,'planned':decided is not None}


def wait_capture(cancel, capture_now, background_at, priority_at):
    while not cancel.is_set():
        now = time.monotonic()
        pending = capture_now.is_set()
        if pending and now >= priority_at:
            capture_now.clear()
            return True
        if now >= background_at:
            return False
        remaining = min(background_at, priority_at) - now if pending else background_at - now
        if pending:
            cancel.wait(min(.01, remaining))
        else:
            capture_now.wait(min(.01, remaining))
    return False


def after_capture_fence(stamp, fence):
    return fence is None or stamp >= fence


def sensor_command(config):
    return ['/usr/bin/python3','-u',str(ROOT/config['sensor_worker']),'--interface',config['interface'],'--rpc-timeout-s',str(config['capture_rpc_timeout_s']),'--split-pose','--state-enabled']


def open_worker(command,log,timeout_s=5.):
    child=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=log)
    try:
        ready,_=read_packet(child.stdout.fileno(),timeout_s)
        if ready.get('event')!='ready':raise ValueError('sensor handshake')
    except BaseException:end_worker(child);raise
    return child


def end_worker(child):
    if child.poll() is None:child.terminate()
    try:child.wait(timeout=1)
    except subprocess.TimeoutExpired:child.kill();child.wait()
    try:child.stdin.close()
    except OSError:pass   # it was dead with a request still in the pipe
    child.stdout.close()


class SpareCamera:
    """One camera worker kept open for the next Sensor: opening one takes 1.1 s on the robot, just before the first step.

    It is the same worker with the same pose record and time stamps; idle, it takes no picture and reads no LowState.
    A spare is handed out only after a new picture with a pose; in any doubt it is thrown away and the Sensor opens its own."""
    STATE_S=.8;PICTURE_S=.5
    def __init__(self):self.lock=threading.Lock();self.child=self.command=None;self.closed=True

    def keep(self,command):
        """From now on one spare stays ready for this command. Returns at once."""
        with self.lock:self.command=list(command);self.closed=False
        self.refill()

    def refill(self):
        if not self.closed:threading.Thread(target=self._open,daemon=True).start()

    def _open(self):
        with self.lock:
            if self.closed or (self.child is not None and self.child.poll() is None):return
            if self.child is not None:end_worker(self.child);self.child=None
            try:self.child=open_worker(self.command+['--state-on-request'],subprocess.DEVNULL,10.)
            except Exception as exc:print('spare camera: %r'%exc,file=sys.stderr,flush=True)   # the next Sensor opens its own

    def take(self,command):
        """An open worker that just delivered a picture with a pose, or None."""
        if self.closed or command!=self.command or not self.lock.acquire(blocking=False):return None   # still opening: do not wait for it
        try:child,self.child=self.child,None
        finally:self.lock.release()
        if child is None:self.refill();return None
        try:
            child.stdin.write(b'state\n');child.stdin.flush()
            ready,_=read_packet(child.stdout.fileno(),self.STATE_S)
            if ready.get('event')!='ready' or ready.get('state_enabled') is not True:raise ValueError('no LowState')
            for _ in range(2):   # the first request after a long idle may time out
                child.stdin.write(b'capture\n');child.stdin.flush()
                image,_=read_packet(child.stdout.fileno(),self.PICTURE_S);pose,_=read_packet(child.stdout.fileno(),self.PICTURE_S)
                if image.get('ok'):break
            if not image.get('ok') or not (pose.get('pose_sync') or {}).get('state_near_rpc_midpoint_proxy'):raise ValueError('no picture with a pose')
            return child
        except Exception as exc:
            print('spare camera not used: %r'%exc,file=sys.stderr,flush=True);end_worker(child);self.refill();return None

    def look(self,command):
        """A new picture of the open worker, which stays open and idle for the walk; None: no worker, or no picture. The caller holds the camera lock."""
        if self.closed or command!=self.command or not self.lock.acquire(blocking=False):return None
        try:
            child=self.child
            if child is None:return None
            try:
                for _ in range(2):   # the first request after a long idle may time out
                    child.stdin.write(b'capture\n');child.stdin.flush()
                    image,jpeg=read_packet(child.stdout.fileno(),self.PICTURE_S);read_packet(child.stdout.fileno(),self.PICTURE_S)
                    if image.get('ok'):return jpeg
                raise ValueError('no picture')
            except Exception as exc:
                print('spare camera gives no picture: %r'%exc,file=sys.stderr,flush=True);self.child=None;end_worker(child)
        finally:self.lock.release()
        self.refill();return None

    def close(self):
        with self.lock:
            self.closed=True;child,self.child=self.child,None
        if child is not None:end_worker(child)


SPARE=SpareCamera()


class Sensor:
    def __init__(self,config,slot,poses,cancel,log,target_ready=None,capture_now=None):
        self.capture_now=capture_now;self.log=log
        self.target_ready=target_ready
        self.config=config;self.slot=slot;self.poses=poses;self.cancel=cancel;self.error=None;self.history=[]
        self.camera_capture_s=None;self.camera_timeouts=0   # newest valid image and RPC timeout streak, read by the rolling planner
        cmd=sensor_command(config)
        if 'rolling' not in config:
            cmd+=['--odom-enabled','--odom-topic','rt/lf/odommodestate']
        self.child=SPARE.take(cmd) or open_worker(cmd,log)
        self.thread=threading.Thread(target=self.loop,daemon=True);self.thread.start()

    def loop(self):
        timeout_streak=0;timeouts_total=0;previous_image_received=None;slow=False;previous_started=-math.inf
        rolling=getattr(self,'capture_now',None) is not None   # the walk asks for frames; without it the camera runs on its own clock
        background_at=priority_at=0.;rpc_count=0;first_rpc=None
        try:
            while not self.cancel.is_set():
                priority=False
                if rolling:
                    priority=wait_capture(self.cancel,self.capture_now,background_at,priority_at)
                    if self.cancel.is_set():break
                odom_only=bool(self.config.get('approach_mode')=='initial_target_then_odom' and self.target_ready is not None and self.target_ready.is_set())
                standing=rolling and getattr(self,'standing',None) is not None and self.standing.is_set()
                started=time.monotonic();self.child.stdin.write(b'odom\n' if odom_only else b'capture\n');self.child.stdin.flush()
                quick=standing and not slow and started-previous_started<WALK_CAPTURE_PERIOD_S-.01;previous_started=started
                header,jpeg=read_packet(self.child.stdout.fileno(),1.)
                received=time.monotonic()
                if rolling:
                    if first_rpc is None:first_rpc=started
                    rpc_count+=1
                    self.log.write(json.dumps(dict(camera_rpc_count=rpc_count, camera_first_request_s=first_rpc,
                                                   camera_requested_s=started, camera_received_s=received, priority=priority))+'\n')
                    self.log.flush()
                header['local_requested_monotonic_s']=started
                header['transition_priority_capture']=priority
                timeout=not odom_only and header.get('ok') is False and header.get('code')==3104
                too_fast=timeout and quick   # asked sooner than the camera was ever proven to answer: once a round this is no sign of a dead camera
                slow=slow or too_fast
                if not too_fast:timeout_streak=timeout_streak+1 if timeout else 0
                if rolling and (priority or too_fast):priority_at=started+capture_period(standing,slow)
                timeouts_total+=int(timeout)
                header.update(capture_too_fast=too_fast,camera_timeout_streak=timeout_streak,camera_timeouts_total=timeouts_total,
                              local_received_monotonic_s=received,request_to_receive_s=received-started)
                self.camera_timeouts=timeout_streak
                if header.get('event')=='image' and header.get('ok'):
                    self.camera_capture_s=started
                    header['image_receive_gap_s']=None if previous_image_received is None else received-previous_image_received
                    previous_image_received=received
                self.slot.publish(pack(header,jpeg))
                if header.get("event")=="image":
                    metadata,_=read_packet(self.child.stdout.fileno(),1.)
                    if metadata.get("event")!="pose" or metadata.get("sequence")!=header.get("sequence"):
                        raise ValueError("sensor metadata sequence mismatch")
                    metadata['metadata_wait_s']=time.monotonic()-received
                    self.history=(self.history+[metadata])[-4:]
                    self.poses.publish(json.dumps(self.history).encode())
                hz=self.config.get('odom_hz',20.) if odom_only else capture_hz(self.config,self.target_ready is not None and self.target_ready.is_set())
                # Only the first timeout in an outage gets an immediate retry.
                # Requests remain serial; persistent failure returns to normal cadence.
                retry=timeout_streak==1 and not too_fast and self.config.get('capture_retry_on_timeout',True)
                delay=0 if retry else max(0,1/hz-(time.monotonic()-started))
                if rolling:background_at=started if retry else started+1/hz
                else:self.cancel.wait(delay)
        except Exception as exc:self.error=repr(exc)

    def close(self):
        self.cancel.set();self.thread.join(timeout=1.2)
        end_worker(self.child);SPARE.refill()


def run_branches(track,depth,pool=None,*,skip_depth=False):
    """Join one frame before admitting the next; no pending-frame FIFO."""
    def timed(call):
        start=time.perf_counter();result=call()
        return result,time.perf_counter()-start
    start=time.perf_counter()
    future=pool.submit(timed,track) if pool and not skip_depth else None
    if future is None:tracked,tracking_s=timed(track)
    result=None;depth_s=None
    if not skip_depth and (future is not None or tracked[1] is not None):result,depth_s=timed(depth)
    if future is not None:tracked,tracking_s=future.result()
    return tracked,result,{'tracking_s':tracking_s,'dac_pipeline_s':depth_s,'branches_wall_s':time.perf_counter()-start}


def capture_hz(config,pinned):
    return config.get('tracking_camera_hz',config['camera_hz']) if pinned else config['camera_hz']


def wait_seed_frame(frames,cancel,timeout_s=2.,max_age_s=.2):
    """Allow transient SDK timeouts during startup, without accepting stale images."""
    deadline=time.monotonic()+timeout_s;previous=0
    while not cancel.is_set():
        remaining=deadline-time.monotonic()
        if remaining<=0:raise TimeoutError('no valid camera seed before deadline')
        sample=frames.read(previous,min(.1,remaining))
        if sample is None:continue
        previous,payload=sample;header,jpeg=unpack(payload)
        if header.get('ok'):
            if stale_input(header['local_requested_monotonic_s'],time.monotonic(),max_age_s):continue
            return header,jpeg
        if header.get('code')!=3104:raise ValueError('camera capture failed: '+str(header.get('error',header.get('code'))))
    raise ValueError('cancelled during camera startup')


def matched_pose(header,poses,cancel,timeout_s=.12):
    deadline=time.monotonic()+timeout_s;previous=0
    while not cancel.is_set():
        value=poses.read(previous,min(.005,max(0,deadline-time.monotonic())))
        if value:
            previous=value[0];result=attach_pose(header,json.loads(value[1]))
            if 'pose_sync' in result and 'odom_sync' in result:return result
        if time.monotonic()>=deadline:return header
    return header


OWNER_STATUS='/run/hb/status.env'


def read_owner_status(path=OWNER_STATUS):
    """Key=value snapshot of the owner's status file (diagnostic only; never gates motion)."""
    try:
        values={}
        for line in Path(path).read_text().splitlines():
            key,sep,value=line.partition('=')
            if sep:values[key.strip()]=value.strip()
        return values
    except Exception as exc:
        return {'error':type(exc).__name__}


def owner_permits():
    """The owner would take a walking command now: armed, walking, fresh status, no START teleop."""
    from bounded_trial import owner_ready
    owner_ready()
    if read_owner_status().get('high_teleop')=='1':raise ValueError('teleop active')


def spare_image_wh(config):
    """(width, height) of a new picture of the spare camera, or None without a spare. Closing the camera after the check and opening the next
    one took 1.1 s of a CPU that the search needs, and a short search ended before it was open."""
    from voice_tools import claim_camera
    lease=claim_camera(config['camera_lock'])
    try:jpeg=SPARE.look(sensor_command(config))
    finally:lease.close()
    if jpeg is None:return None
    import cv2
    import numpy as np
    image=cv2.imdecode(np.frombuffer(jpeg,dtype=np.uint8),cv2.IMREAD_COLOR)
    if image is None:raise ValueError('invalid camera JPEG')
    return image.shape[1],image.shape[0]


def check_calibration(config,image_wh):
    from ai_modules.vision import openai_grounding
    openai_grounding.optical_ray([image_wh[0]/2,image_wh[1]/2],tuple(image_wh),ROOT/config['grounding']['calibration'])


class InputProbe:
    """The camera for one read-only check; holds the camera lock, nothing that can move the robot."""
    def __init__(self,config,cancel):
        from voice_tools import claim_camera
        self.config=config;self.cancel=cancel;self.sensor=self.log=None
        ctx=mp.get_context('spawn');self.stop=ctx.Event();self.lease=claim_camera(config['camera_lock'])
        try:
            self.frames=LatestSlot(5*1024*1024,ctx)
            folder=ROOT/config['runs_dir'];folder.mkdir(parents=True,exist_ok=True);self.log=(folder/'input_check.log').open('w')
            self.sensor=Sensor(config,self.frames,LatestSlot(65536,ctx),self.stop,self.log)
        except BaseException:self.close();raise

    def is_set(self):return self.cancel.is_set() or self.stop.is_set()

    def image_wh(self):
        import cv2
        import numpy as np
        _,jpeg=wait_seed_frame(self.frames,self,max_age_s=self.config.get('max_input_age_s',self.config['tracker']['max_age_s']))
        image=cv2.imdecode(np.frombuffer(jpeg,dtype=np.uint8),cv2.IMREAD_COLOR)
        if image is None:raise ValueError('invalid camera JPEG')
        return image.shape[1],image.shape[0]

    def close(self):
        self.stop.set()
        try:
            if self.sensor is not None:self.sensor.close()
        finally:
            if self.log is not None:self.log.close()
            self.lease.close()


def check_inputs(config,cancel):
    """What can be known before looking for the object: model files, camera, calibration. Raises.

    The depth model is not run here: loading it cost 4 s before anything else began (2026-12-24). The perception process loads it.
    No walk is accepted without a fresh range, wherever that comes from: see Manager.accept."""
    for name in ('geometry.npz','dac.engine','reference_input.npy'):
        if not (ROOT/config['model_dir']/name).is_file():raise FileNotFoundError('model file missing: '+name)
    seen=spare_image_wh(config)
    if seen:check_calibration(config,seen)
    else:
        probe=InputProbe(config,cancel)
        try:check_calibration(config,probe.image_wh())
        finally:probe.close()
    if cancel.is_set():raise ValueError('cancelled during input check')


def floor_only(track,mask,pose,floor_range):
    """Whether this frame needs no depth model: the floor gives the range, or no range could be used at all without a pose."""
    if mask is None or (pose or {}).get('status')!='diagnostic_pose':return True
    return floor_range({'status':'floor_only','range_m':None},None,pose,track)[2].get('selected_source')=='ground_plane'


class DepthEngine:
    """The depth model, loaded behind the loop that tracks the object. The floor gives nearly every range, so nothing waits for the
    model; a frame that needs it before it is there, or after it failed to load, has no range, and no range never starts a motion."""
    def __init__(self,load):
        self.model=None;self.state='loading'
        def run():
            try:self.model=load();self.state='ready'
            except BaseException as exc:self.state='failed: '+repr(exc)[:200];print('depth model not loaded: %r'%exc,file=sys.stderr,flush=True)
        threading.Thread(target=run,daemon=True,name='depth-model').start()

    def close(self):
        if self.model is not None:self.model.close()


def perception(config,frames,poses,observations,cancel,seed_path,seed_box,ready,task_id,target_ready=None,heartbeat=None,reseed=None,capture_now=None):
    # Dedicated process: GPU work and Python image processing cannot block control.
    os.environ['OPENBLAS_NUM_THREADS']='1';os.environ['OMP_NUM_THREADS']='1'
    import cv2
    import numpy as np
    import dac_runtime
    from dac_runtime import Geometry,TensorRT
    from ai_modules.vision.feature_target import FeatureTarget
    from ai_modules.vision.color_target import masked_range
    from ai_modules.vision.range_window import RangeWindow
    from ai_modules.vision.camera_frames import CameraFrames
    from ai_modules.navigation.target_odom import TargetOdom
    from ai_modules.vision.range_calibration import validate_config as validate_range_cal, apply_range_calibration, aim_at_object_center
    range_cal=validate_range_cal(config.get('range_calibration'),ROOT)
    cal_matrix=cal_dist=None
    if range_cal and range_cal.get('ground_plane_enabled'):
        with np.load(ROOT/config['grounding']['calibration'],allow_pickle=False) as _cal:
            cal_matrix=_cal['camera_matrix'];cal_dist=_cal['dist_coeffs']
    floor=bool(range_cal and range_cal.get('ground_plane_enabled') and range_cal.get('object_on_floor') and reseed is not None)
    cv2.setNumThreads(1);engine=None;tracking_pool=None
    try:
        geometry=Geometry(ROOT/config['model_dir']/'geometry.npz',config['preprocess_backend'])
        def load_depth():
            model=TensorRT(ROOT/config['model_dir']/'dac.engine')
            warm=np.load(ROOT/config['model_dir']/'reference_input.npy')
            for _ in range(config['gpu_warmup_runs']):
                if cancel.is_set():break
                model.infer(warm)
            return model
        if floor:
            # The import holds the interpreter lock; reading the engine and running it do not. So the import comes before the loop.
            try:dac_runtime.tensorrt()
            except Exception as exc:print('depth model not loaded: %r'%exc,file=sys.stderr,flush=True)   # load_depth reports it again
            engine=DepthEngine(load_depth)
        else:
            engine=types.SimpleNamespace(model=load_depth(),state='ready');engine.close=engine.model.close
            if cancel.is_set():return
        ready.set()
        seed=None
        while not cancel.is_set() and seed is None:seed=seed_box.read(timeout=.1)
        if seed is None:return
        box=json.loads(seed[1])
        seed_image=cv2.imread(str(seed_path));check_calibration(config,(seed_image.shape[1],seed_image.shape[0]))
        if heartbeat is None:tracker=FeatureTarget(config['tracker'],seed_image,box)
        else:
            from ai_modules.vision.rolling_tracker import RollingTracker
            tracker=RollingTracker(config['tracker'],seed_image,box,reseed.is_set if reseed is not None else None)
        if config['parallel_tracking']:tracking_pool=ThreadPoolExecutor(max_workers=1)
        window=RangeWindow(config['temporal']);body=CameraFrames(config['body'],ROOT);odom=TargetOdom(config['odom'])
        previous=last_reported=0;next_depth_at=next_request_at=0.;fence=range_source=shown=slow=None   # slow: why the pictures of this round come at the old rate again
        recent=collections.deque(maxlen=8);lost_dumped=False   # last JPEGs, saved once if the tracker is lost (diagnosis)
        while not cancel.is_set():
            if heartbeat is not None:heartbeat.value=time.monotonic()   # progress of this loop, not of the verdicts
            if time.monotonic()<next_depth_at:
                cancel.wait(min(.1,next_depth_at-time.monotonic()));continue
            if capture_now is not None and fence is None:
                now=time.monotonic()
                if now<next_request_at:
                    cancel.wait(next_request_at-now);continue
                fence=now;standing=reseed is not None and reseed.is_set();next_request_at=now+capture_period(standing,slow);capture_now.set()
            value=frames.read(previous,.1)
            if value is None:continue
            sequence,payload=value;header,jpeg=unpack(payload);stamp=header['local_requested_monotonic_s']
            if capture_now is not None:
                if cancel.is_set():break
                if not after_capture_fence(stamp,fence):
                    previous=sequence;continue
                same=bool(header.get('ok') and header.get('sha256')) and header['sha256']==shown
                if standing and not slow and (same or header.get('code')==3104):
                    slow='same_picture' if same else 'timeout';next_request_at=fence+WALK_CAPTURE_PERIOD_S
                if same:   # the camera has no newer picture yet: it is no second measurement
                    previous=sequence;fence=None;continue
                if header.get('ok'):shown=header.get('sha256') or shown
            event={'task_id':task_id,'sequence':sequence,'dropped_input_frames':max(0,sequence-last_reported-1),'local_requested_monotonic_s':stamp,'capture':header,'tracker':None,'depth':None,'body_frame_proposal':None}
            previous=last_reported=sequence
            if capture_now is not None:
                event.update(capture_fallback=slow,worker_requested_monotonic_s=fence,worker_admitted_monotonic_s=time.monotonic())
                fence=None
            if config.get('approach_mode')=='initial_target_then_odom' and odom.pinned is not None and header.get('event')!='odom':
                continue  # Discard a final image already in flight when pin completed.
            if header.get('event')=='odom':
                if config.get('approach_mode')!='initial_target_then_odom':raise ValueError('unexpected odometry-only packet')
                event=odometry_event(odom,header,task_id,sequence,time.monotonic())
                stamp=event['local_requested_monotonic_s'];temporal=event['temporal']
            elif not header.get('ok'):
                temporal=({'status':'capture_timeout','range_m':None,'samples':len(window.values),'navigation_ready':False}
                          if header.get('code')==3104 else window.clear('capture_failed'))
            elif stale_input(stamp,time.monotonic(),config.get('max_input_age_s',config['tracker']['max_age_s'])):
                # Keep the previous valid observation while a fresh image arrives.
                # Do not call the tracker: stale input would latch target loss.
                temporal={'status':'stale_input_skipped','navigation_ready':False}
            else:
                decode_started=time.perf_counter()
                event['input_age_s']=time.monotonic()-stamp
                image=cv2.imdecode(np.frombuffer(jpeg,dtype=np.uint8),cv2.IMREAD_COLOR)
                event['decode_s']=time.perf_counter()-decode_started
                if image is None:raise ValueError('invalid camera JPEG')
                stage=time.perf_counter();depth_cycle_started=time.monotonic()
                # Both branches read this same immutable decoded frame.
                def depth_frame():
                    x,_=geometry.prepare(image);prediction=engine.model.infer(x)
                    return geometry.restore(prediction)
                tracking_only=bool(config.get('tracking_only_after_pin',False) and odom.pinned is not None)
                def floor_range(estimate,point,pose,track):
                    return apply_range_calibration(estimate,point,pose,track,cal_matrix,cal_dist,range_cal,object_on_floor=True,image_size_hw=image.shape[:2])
                # The depth model keeps the GPU busy for 0.13 s of every frame and read about half the true range (2026-12-24):
                # it runs only for a frame in which the floor gives none.
                (track,mask),depth_result,timing=run_branches(
                    lambda:tracker.observe(image,stamp,time.monotonic()),depth_frame,tracking_pool,skip_depth=tracking_only or floor)
                if floor:
                    metadata=poses.read()
                    pose=body.pose_only(attach_pose(header,json.loads(metadata[1]) if metadata else []).get('pose_sync'))
                    needed=not floor_only(track,mask,pose,floor_range)
                    if needed:event['depth_model']=engine.state
                    if needed and engine.model is not None:
                        depth_started=time.perf_counter();depth_result=depth_frame()
                        timing['dac_pipeline_s']=time.perf_counter()-depth_started
                event.update(tracker=track,depth_computed=depth_result is not None,**timing)
                recent.append((sequence,stamp,jpeg))
                if track.get('status')=='lost' and not lost_dumped:
                    lost_dumped=True
                    try:
                        folder=Path(seed_path).parent/'tracker_lost';folder.mkdir(exist_ok=True)
                        for number,time_s,data in recent:(folder/('seq%05d_%.3f.jpg'%(number,time_s))).write_bytes(data)
                        (folder/'tracker.json').write_text(json.dumps({'sequence':sequence,'tracker':track,'frames':[n for n,_,_ in recent]},default=str))
                    except Exception:pass   # diagnostics must never affect control
                if depth_result is not None:ranges,valid=depth_result
                if mask is None:temporal=window.clear(track.get('reason',track['status']))
                elif tracking_only:
                    header=matched_pose(header,poses,cancel);event['capture']=header
                    event['body_frame_proposal']=body.pose_only(header.get('pose_sync'))
                    temporal={'status':'tracked_pinned_target','measurement_mode':'tracking_only','has_pinned_target':True,
                              'depth_measured':False,'navigation_ready':False}
                    event.update(depth_computed=False,inference_total_s=time.perf_counter()-stage)
                    next_depth_at=0.
                else:
                    t=time.monotonic()
                    metadata=poses.read()
                    header=attach_pose(header,json.loads(metadata[1]) if metadata else [])
                    event['capture']=header
                    estimate={'status':'floor_only','range_m':None}
                    if depth_result is not None:
                        estimate=masked_range(ranges,valid,mask,config['tracker']['min_depth_valid_fraction'])
                        support=mask & valid & np.isfinite(ranges)
                    next_depth_at=0. if floor and depth_result is None else depth_cycle_started+config['min_depth_interval_s']   # it spaces the runs of the depth model
                    raw_point=None;point=None;body_proposal=None
                    if estimate['status']=='estimated':
                        raw_point=np.median(geometry.rays[support]*ranges[support,None],axis=0).tolist()
                        point=raw_point;body_proposal=body.project(point,header.get('pose_sync'))
                    if range_cal is not None:
                        gp_proposal=body_proposal
                        if gp_proposal is None and range_cal.get('ground_plane_enabled') and range_cal.get('object_on_floor'):
                            gp_proposal=body.pose_only(header.get('pose_sync'))
                        estimate,point,cal_meta=apply_range_calibration(
                            estimate,point,gp_proposal,track,cal_matrix,cal_dist,range_cal,
                            object_on_floor=range_cal.get('object_on_floor',False),
                            image_size_hw=image.shape[:2])
                        event['range_calibration']=cal_meta
                        if point is not None and cal_meta.get('applied'):
                            body_proposal=body.project(point,header.get('pose_sync'))
                            if cal_meta.get('selected_source')=='ground_plane':   # walk to the floor contact, point at the middle
                                body_proposal=aim_at_object_center(body_proposal,track.get('bbox_xyxy_pixels'),cal_matrix,cal_dist)
                    event['depth']=estimate
                    if estimate['range_m'] is not None:
                        # The floor and the depth model differ by 0.3 m. While the robot walks a change of source is no jump of the object;
                        # the planner still compares every range with its own prediction. A standing look keeps the check.
                        source=(event.get('range_calibration') or {}).get('selected_source')
                        if source!=range_source and reseed is not None and not reseed.is_set():window.values.clear()
                        range_source=source
                    temporal=window.update(stamp,time.monotonic(),estimate['range_m'])
                    if raw_point is not None:
                        event['raw_point_camera_optical_m']=raw_point
                    if point is not None:
                        event['point_camera_optical_m']=point
                        event['body_frame_proposal']=body_proposal
                    event['postprocess_s']=time.monotonic()-t
                    event['inference_total_s']=time.perf_counter()-stage
            finished=time.monotonic();event.update(temporal=temporal,request_to_publish_s=finished-stamp,local_finished_monotonic_s=finished)
            if finished-stamp>config['temporal']['max_age_s']:event['temporal']=window.clear('processing_deadline')
            if header.get('event')!='odom' and 'rolling' not in config:
                event['target_odom_proposal']=odom.register(event,(header.get('odom_sync') or {}).get('poses',[]))
            if target_ready is not None and odom.pinned is not None:target_ready.set()
            event.update(local_finished_monotonic_s=time.monotonic(),request_to_publish_s=time.monotonic()-stamp)
            observations.publish(json.dumps(event,allow_nan=False).encode())
            if heartbeat is not None:heartbeat.value=time.monotonic()
    except BaseException as exc:
        observations.publish(json.dumps({'task_id':task_id,'error':repr(exc)}).encode())
    finally:
        if tracking_pool is not None:tracking_pool.shutdown(wait=False)
        if engine is not None:engine.close()


def odometry_event(odom,header,task_id,sequence,now):
    sample=header.get('odom_sample') or {}
    registration=odom.follow_pin(sample,now) if header.get('ok') is True else {'status':'unavailable','reason':'odometry source unavailable'}
    ok=registration['status']=='diagnostic_registered'
    return {'task_id':task_id,'sequence':sequence,'capture':header,'tracker':None,'depth':None,
            'body_frame_proposal':None,'local_requested_monotonic_s':sample.get('stamp',now),
            'temporal':{'status':'pinned_target_odometry' if ok else 'invalid_odometry',
                        'measurement_mode':'odometry_only','has_pinned_target':odom.pinned is not None,
                        'visual_revalidation':False},'target_odom_proposal':registration,
            'position_source':'initial_pin_and_fresh_odom','initial_target_visual_stamp_s':odom.initial[-1]['stamp'] if odom.initial else None}


def wait_model_ready(worker,ready,cancel,timeout_s,observations):
    deadline=time.monotonic()+timeout_s
    while not ready.wait(.05):
        if cancel.is_set():raise ValueError('cancelled during model startup')
        value=observations.read()
        if value:
            event=json.loads(value[1])
            if event.get('error'):raise ValueError(event['error'])
        if not worker.is_alive():raise ValueError('GPU worker stopped before ready')
        if time.monotonic()>=deadline:raise TimeoutError('GPU ready deadline')
    if cancel.is_set():raise ValueError('cancelled during model startup')
    if not worker.is_alive():raise ValueError('GPU worker stopped at ready')


def lost_lease(status,stamp,sent,until):
    """Why the controller no longer holds this session: 'ran_out' (no command came in time), 'taken' (stick, mode or emergency stop, before the
    lease was over) or None when the reply does not tell. Times in us on the clock both sides share; until: end of the last accepted lease."""
    if status==11:return 'taken'   # the gate is closed right now
    if status!=12 or until is None or not sent<=stamp<=time.monotonic_ns()//1000:return None
    return 'ran_out' if stamp>=until else 'taken'


class APV:
    """Robot-local APV1, no SSH or external-clock renewal."""
    lease_until=None
    def __init__(self,release_after_stop=False):
        import socket,secrets
        self.release_after_stop=release_after_stop
        from bounded_trial import owner_ready
        self.ready=owner_ready;self.socket=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
        self.socket.connect(('127.0.0.1',5573));self.socket.settimeout(.025);self.nonce=secrets.randbits(63)+1;self.sequence=0;self.nonzero_sent_count=0;self.forward_sent_count=0;self.yaw_sent_count=0
        try:self.send(4);self.send(1)
        except BaseException as exc:
            exc.apv_cleanup=self.close();raise

    def send(self,kind,vx=0.,wz=0.):
        if kind not in (3,5):self.ready()
        wire=struct.Struct('<IHHQQQff');self.sequence+=1;now=time.monotonic_ns()//1000
        self.socket.send(wire.pack(0x31565041,1,kind,self.nonce,self.sequence,now+100000,vx,wz))
        if kind==2:
            self.nonzero_sent_count=getattr(self,'nonzero_sent_count',0)+int(vx>0 or wz!=0)
            self.forward_sent_count=getattr(self,'forward_sent_count',0)+int(vx>0)
            self.yaw_sent_count=getattr(self,'yaw_sent_count',0)+int(wz!=0)
        data=self.socket.recv(128)
        if len(data)!=40:raise ValueError('owner ACK size')
        magic,version,status,nonce,sequence,stamp,rv,rw=wire.unpack(data)
        if (magic,version,status,nonce,sequence)!=(0x31565041,1,{1:1,2:2,3:3,4:4,5:5}[kind],self.nonce,self.sequence) or not math.isfinite(rv) or not math.isfinite(rw) or abs(rv-vx)>1e-6 or abs(rw-wz)>1e-6:
            lease=lost_lease(status,stamp,now,self.lease_until) if (magic,version,nonce,sequence)==(0x31565041,1,self.nonce,self.sequence) else None
            raise ValueError('owner ACK rejected: status=%s requested=(%.6f,%.6f) echoed=(%.6f,%.6f)'%(status,vx,wz,rv,rw)+(' lease=%s'%lease if lease else ''))
        if kind in (1,2):self.lease_until=now+100000
        return {'kind':kind,'vx_mps':vx,'wz_radps':wz,'status':status,'received_monotonic_s':time.monotonic()}

    def close(self):
        result={'stop_acknowledged':False}
        try:result['ack']=self.send(3);result['stop_acknowledged']=True
        except Exception as exc:result['error']=repr(exc)
        if getattr(self,'release_after_stop',False):
            result['release_acknowledged']=False
            if result['stop_acknowledged']:
                try:result['release_ack']=self.send(5);result['release_acknowledged']=True
                except Exception as exc:result['release_error']=repr(exc)
        self.socket.close();return result


def available_mb(path='/proc/meminfo'):
    try:return next(int(line.split()[1])//1024 for line in open(path) if line.startswith('MemAvailable'))
    except (OSError,StopIteration,ValueError):return 0


class Perception:
    """The perception process of one approach round, with its shared slots. The depth model loads from here on (2.9 s on the robot), and nothing waits for it."""
    def __init__(self,config,root,task_id=None,cancel=None):
        ctx=mp.get_context('spawn');self.config=config;self.task_id=task_id or uuid.uuid4().hex;self.root=Path(root)
        self.cancel=cancel or ctx.Event();self.frames=LatestSlot(5*1024*1024,ctx);self.poses=LatestSlot(65536,ctx);self.observations=LatestSlot(65536,ctx)
        self.seed_box=LatestSlot(4096,ctx);self.ready=ctx.Event();self.target_ready=ctx.Event();self.heartbeat=self.reseed=self.capture_now=None
        rolling='rolling' in config
        if rolling:self.heartbeat=ctx.Value('d',0.,lock=False);self.reseed=ctx.Event();self.capture_now=ctx.Event()
        self.worker=ctx.Process(target=perception,args=(config,self.frames,self.poses,self.observations,self.cancel,str(self.root/self.task_id/'seed.jpg'),self.seed_box,self.ready,self.task_id,self.target_ready)
                                +((self.heartbeat,self.reseed,self.capture_now) if rolling else ()),daemon=True)
        self.worker.start()
        self.guard=obstacle_stop.Guard(ctx,config,self.frames,self.poses,self.cancel) if rolling else None   # something in the way

    def fits(self,config):
        """Alive, unused, and loaded for the same settings; the budgets that differ from round to round are the planner's alone."""
        def settings(c):
            c=dict(c);c.pop('rolling_legs_used',None);c.pop('rolling_used_m',None)
            if 'rolling' in c:c['rolling']={k:v for k,v in c['rolling'].items() if k not in ('max_total_commanded_m','max_duration_s')}
            return c
        return self.worker.is_alive() and not self.cancel.is_set() and settings(config)==settings(self.config)

    def close(self):
        self.cancel.set();self.worker.join(timeout=1)
        if self.worker.is_alive():self.worker.terminate();self.worker.join(timeout=1)
        if self.worker.is_alive():self.worker.kill();self.worker.join()
        if self.guard is not None:self.guard.close()


PRELOAD_MIN_MB=1500   # below this the model loads after the search, as before


def preload(config):
    """A Perception that loads while the search still runs, or None: then the round loads its own."""
    free=available_mb()
    if free<PRELOAD_MIN_MB:print('depth model not preloaded: %d MB free'%free,file=sys.stderr,flush=True);return None
    return Perception(config,ROOT/config['runs_dir'])


class Manager:
    def __init__(self,config,admit=None):
        # admit: the caller's last word (cancel, teleop) right before the task is accepted; may be asked again.
        self.config=config;self.lock=threading.Lock();self.active=False;self.cancel=None;self.admit=admit;self.accepted=False
        self.status={'state':'IDLE','mode':'execute' if config['execute'] else 'shadow','answer':'Chưa có tác vụ.'}
        self.root=ROOT/config['runs_dir'];self.root.mkdir(parents=True,exist_ok=True)
        self.marker=Path(config['active_marker']);self.marker.parent.mkdir(parents=True,exist_ok=True)
        self.marker.unlink(missing_ok=True) if sys.version_info>=(3,8) else None

    loaded=None   # a Perception for this round, set before submit; the manager owns it, also when it refuses the task

    def submit(self,payload):
        loaded,self.loaded=self.loaded,None
        query=payload.get('query','')
        if loaded is not None and not loaded.fits(self.config):loaded.close();loaded=None
        code,value=self._submit(payload,query,loaded)
        if code!=202 and loaded is not None:loaded.close()
        return code,value

    def _submit(self,payload,query,loaded):
        if not isinstance(query,str) or not 1<=len(query.strip())<=200:return 400,{'status':'invalid_query'}
        with self.lock:
            if self.active:return 409,{'status':'busy','answer':'Robot đang xử lý một tác vụ, không xếp hàng yêu cầu mới.'}
            from voice_tools import claim_camera
            try:self.camera_lease=claim_camera(self.config['camera_lock'])
            except BlockingIOError:return 409,{'status':'busy','answer':'Camera đang được tác vụ khác sử dụng.'}
            self.active=True;self.accepted=False;self.cancel=loaded.cancel if loaded else mp.get_context('spawn').Event();task_id=loaded.task_id if loaded else uuid.uuid4().hex
            self.status={'state':'CHECKING','task_id':task_id,'mode':'execute' if self.config['execute'] else 'shadow','query':query}
            self.marker.write_text(task_id+'\n')
        self.task_thread=threading.Thread(target=self.run,args=(task_id,query,payload,loaded),daemon=True)
        self.task_thread.start()
        return 202,{'status':'checking','task_id':task_id,'mode':'execute' if self.config['execute'] else 'shadow','answer':'Để mình xem thử đã nhé.' if self.config['execute'] else 'Đang quan sát mục tiêu ở chế độ shadow, robot chưa đi.'}

    def snapshot(self):
        with self.lock:return dict(self.status,active=self.active,accepted=self.accepted)

    def accept(self,stamp,point,now,max_age_s):
        """The only way a task becomes accepted: a fresh finite target point in the body frame, and nobody objects."""
        if self.cancel.is_set():raise ValueError('cancelled')
        if point is None or not all(math.isfinite(v) for v in [stamp,*point]) or not 0<=now-stamp<=max_age_s:raise ValueError('target measurement unusable')
        if self.config['execute']:owner_permits()
        if self.admit is not None and not self.admit():raise ValueError('admission refused')
        with self.lock:self.accepted=True

    def run(self,task_id,query,payload,loaded=None):
        from ai_modules.navigation.approach_shadow import ApproachShadow
        from ai_modules.navigation.execution_gate import ExecutionGate
        from ai_modules.navigation.turn_approach import TurnThenApproach
        from ai_modules.vision.openai_grounding import build_request,query_openai,extract_proposal,pixel_box
        rolling=build_visual_navigation(self.config);last_ack=None
        if rolling:
            from ai_modules.navigation.rolling_approach import DISPATCH_SLACK_S,MEASUREMENT_MAX_AGE_S,WATCH_AGE_S,wake_time
        out=self.root/task_id;sensor=None;worker=loaded.worker if loaded else None;apv=None;commands=0;reason='task_timeout';stop_result=None;log=None;result_state='STOPPED';answer=None;collecting=gc.isenabled();looks=[]
        try:
            out.mkdir();atomic(out/'resolved_config.json',self.config);atomic(out/'request.json',{'task_id':task_id,'query':query})
            log=(out/'sensor.log').open('w')
            seed=out/'seed.jpg';startup=time.monotonic()
            loaded=loaded or Perception(self.config,self.root,task_id,self.cancel);worker=loaded.worker
            frames,poses,observations,seed_box,ready,target_ready=loaded.frames,loaded.poses,loaded.observations,loaded.seed_box,loaded.ready,loaded.target_ready
            heartbeat,reseed,capture_now,guard=loaded.heartbeat,loaded.reseed,loaded.capture_now,loaded.guard
            # The camera opens while the model loads. The perception loop alone reports its progress, from its first pass on:
            # a stamp set here would be old before the object is matched, and the planner would call the worker stalled.
            sensor=Sensor(self.config,frames,poses,self.cancel,log,target_ready,capture_now);sensor.standing=reseed
            wait_model_ready(worker,ready,self.cancel,self.config['gpu_ready_timeout_s'],observations)
            atomic(out/'gpu_ready.json',{'ready':True,'warmup_runs':self.config['gpu_warmup_runs'],'startup_s':time.monotonic()-startup,'ready_monotonic_s':time.monotonic()})
            header,jpeg=wait_seed_frame(frames,self.cancel,max_age_s=self.config.get('max_input_age_s',self.config['tracker']['max_age_s']))
            import cv2
            import numpy as np
            seed=out/'seed.jpg';seed.write_bytes(jpeg)
            image=cv2.imdecode(np.frombuffer(jpeg,dtype=np.uint8),cv2.IMREAD_COLOR)
            if image is None:raise ValueError('invalid seed')
            # Explicit test seed is CLI-only, unavailable through voice HTTP.
            box=payload.get('_test_bbox')
            if box is None and 'target' in payload:
                # The search already chose the object: find that very one again, never choose from the words a second time.
                from ai_modules.vision.seed_match import match_seed
                matched=match_seed(payload['target'],image,time.monotonic());atomic(out/'grounding.json',matched)
                if matched['decision']!='selected':
                    result_state='NOT_FOUND';answer='Chưa tìm thấy mục tiêu rõ ràng trong ảnh hiện tại.'
                    raise ValueError('search target '+matched['reason'])
                box=matched['xyxy']
            if box is None:
                request=build_request(jpeg,query,(image.shape[1],image.shape[0]),self.config['grounding'])
                proposal=extract_proposal(query_openai(request,self.config['grounding_timeout_s']),query)
                atomic(out/'grounding.json',proposal)
                if (self.config['grounding'].get('verification') or {}).get('enabled'):
                    from ai_modules.vision.grounding_verify import verify_selection
                    proposal,verification=verify_selection(query,proposal,image,self.config['grounding'],cancel=self.cancel)
                    atomic(out/'verification.json',verification)
                if proposal.get('decision')!='selected':
                    result_state='NEEDS_CLARIFICATION' if proposal.get('decision')=='ask' else 'NOT_FOUND'
                    answer=proposal.get('clarification') or 'Chưa tìm thấy mục tiêu rõ ràng trong ảnh hiện tại.'
                    raise ValueError('grounding '+proposal.get('decision','unavailable'))
                box=pixel_box(proposal['bbox'],image.shape[1],image.shape[0])['xyxy']
            if self.cancel.is_set():raise ValueError('cancelled')
            seed_box.publish(json.dumps(box).encode())
            engine=ApproachShadow(self.config['planner']);gate=ExecutionGate(self.config['execution'])
            orient=None if rolling else build_navigation(self.config)
            from observation_policy import ObservationPolicy
            recovery=ObservationPolicy(self.config['observation_recovery'])
            previous=0;event=None;last_verdict_capture=None;began=time.monotonic();next_tick=began
            perception_fault_sent=False;worker_fault=False   # the rolling planner ends the task on a perception fault, so that it is reported once
            owner_trace=collections.deque(maxlen=60);trace_tick=0;last_window=fallback=None
            def accept_once(status,now):
                if self.accepted:return
                if rolling:
                    measured=rolling.measurement or {};stamp,point,limit=measured.get('stamp'),measured.get('point'),MEASUREMENT_MAX_AGE_S
                else:
                    stamp,limit=(event or {}).get('local_requested_monotonic_s'),self.config['temporal']['max_age_s']
                    point=status.get('target_xy_m') or ((event or {}).get('body_frame_proposal') or {}).get('estimated_point_body_m')
                try:self.accept(stamp,point,now,limit)
                except (TypeError,ValueError):
                    if self.config['execute']:raise   # shadow keeps observing
            gc.disable()   # one full collection held this loop for 14 to 40 ms and more on a busy machine: the walk then lost its 0.1 s lease
            with (out/'control.jsonl').open('w') as trace, (out/'observations.jsonl').open('w') as diagnostic:
                while time.monotonic()-began<self.config['task_duration_s']:
                    now=time.monotonic();value=observations.read(previous);incoming=None
                    if value is not None:
                        previous,data=value;incoming=json.loads(data)
                        if rolling:
                            incoming['planner_consumed_monotonic_s']=now
                            if ('local_finished_monotonic_s' in incoming
                                    and (incoming.get('tracker') or {}).get('status')=='tracked'):
                                if last_verdict_capture is not None:
                                    incoming['capture_to_next_verdict_age_s']=incoming['local_finished_monotonic_s']-last_verdict_capture
                                last_verdict_capture=incoming['local_requested_monotonic_s']
                        diagnostic.write(json.dumps(incoming)+'\n')
                        if incoming.get('task_id')!=task_id:raise ValueError('old task result')
                        if incoming.get('error') and not rolling:raise ValueError(incoming['error'])
                    if sensor.error:
                        if not rolling:raise ValueError(sensor.error)
                        if not perception_fault_sent:incoming={'error':'sensor: '+str(sensor.error)};perception_fault_sent=True
                    if worker_fault and not perception_fault_sent:incoming={'error':'inference worker stopped'};perception_fault_sent=True
                    event=None if (incoming or {}).get('error') else recovery.update(incoming,now)   # a fault report has no frame to age; the controller alone reads it
                    computed=time.perf_counter()
                    if rolling:
                        computed_at=time.monotonic()   # the planner's clock is the dispatch clock: nothing slow runs between this update and the send
                        rolling.blocked=guard.check(rolling,computed_at);rolling.watched=guard.looking(computed_at,WATCH_AGE_S)
                        status=rolling.update(incoming,computed_at,self.cancel.is_set(),camera_capture_s=getattr(sensor,'camera_capture_s',None),camera_timeouts=getattr(sensor,'camera_timeouts',0),
                                             worker_progress_s=heartbeat.value or None,ack=last_ack)
                        fallback=(incoming or {}).get('capture_fallback') or fallback
                        if rolling.accepted_window is not last_window:
                            last_window=rolling.accepted_window;looks.append(look_record(last_window['capture_s'],fallback,last_window['decision_s']))
                        reseed.set() if status['quick_pictures'] else reseed.clear()   # standing: pictures as fast as they come, and a latched tracker may reseed
                    else:status=recovery.limit(engine.update(event,now,self.cancel.is_set()))
                    status.update(task_id=task_id,mode='execute' if self.config['execute'] else 'shadow',ack=None,
                                  control_compute_s=time.perf_counter()-computed,
                                  measurement_stamp_monotonic_s=status.get('measurement_stamp_monotonic_s',(event or {}).get('local_requested_monotonic_s')),
                                  perception_sequence=(event or {}).get('sequence'),
                                  inference_total_s=(event or {}).get('inference_total_s'),
                                  request_to_publish_s=(event or {}).get('request_to_publish_s'),
                                  camera_rpc_s=((event or {}).get('capture') or {}).get('rpc_latency_s'),
                                  dropped_input_frames=(event or {}).get('dropped_input_frames'),
                                  observation_recovery=(event or {}).get('observation_recovery'),
                                  observation_status=((event or {}).get('temporal') or {}).get('status'))
                    command=None
                    if rolling:
                        command=dict(status['proposal'],phase=status['phase'])
                        status.update(navigation_strategy='rolling_approach',orientation=command,obstacle_watch=guard.status())
                    if orient is not None and status['state'] in ('APPROACH','ALIGN'):
                        command=orient.command(status,time.monotonic())
                        status['orientation']=command
                        status['navigation_strategy']=self.config.get('navigation_strategy','turn_then_approach')
                        if command['phase']=='ALIGNED':
                            reason='orientation_only_complete';result_state='ORIENTATION_COMPLETE'
                            trace.write(json.dumps(status)+'\n');break
                    if self.config['execute'] and (status['state'] in ('APPROACH','ALIGN') or (rolling and apv is not None and status['state']=='WAITING')):
                        if not self.config['clear_corridor_confirmed']:raise ValueError('operator corridor confirmation missing')
                        if rolling and self.config['planner']['corridor']['operator_confirmed'] is not True:raise ValueError('rolling approach corridor not confirmed')
                        if command is None:command=gate.command(status,time.monotonic())
                        permission=self.config['gait_approach'] if self.config.get('navigation_strategy')=='gait_aware_arc' else self.config['orientation']
                        if rolling and not self.config['gait_approach']['execute_enabled']:raise ValueError('rolling approach execution disabled')
                        if orient is not None and not permission['execute_enabled']:raise ValueError('navigation execution disabled pending hardware validation')
                        accept_once(status,now)
                        if apv is None:
                            apv=APV(release_after_stop=True) if self.config.get('release_owner_after_stop',False) else APV()
                            command=handoff_zero(command,rolling or orient or gate)
                            status['owner_handoff_zero']=True
                        # One command outstanding. The planner holds a walking or turning command until it is due (ACK + 25 ms, 50 ms after the last send);
                        # a stop goes out at once. A walking command whose safety inputs are older than the dispatch slack is not sent either.
                        late=rolling and (command['vx_mps']>0 or command['wz_radps']!=0) and time.monotonic()-computed_at>DISPATCH_SLACK_S
                        if status.get('send',True) and not late:
                            status['ack']=apv.send(2,command['vx_mps'],command['wz_radps']);commands+=command['vx_mps']>0 or command['wz_radps']!=0
                            status.update(hardware_authority=True,hardware_command={'vx_mps':command['vx_mps'],'wz_radps':command['wz_radps']})
                        else:status['send']=False
                    if rolling:
                        if status['ack'] is not None:last_ack=status['ack']
                        elif not self.config['execute'] and status.get('send',True):last_ack={'vx_mps':command['vx_mps'],'wz_radps':command['wz_radps'],'received_monotonic_s':time.monotonic()}   # shadow: nothing is sent, the proposal stands in for the acknowledgement
                    if status['state'] in ('APPROACH','ALIGN','DONE'):accept_once(status,now)   # shadow, or already there
                    status['accepted']=self.accepted
                    trace_tick+=1
                    if apv is not None and trace_tick%2==0:owner_trace.append((round(time.monotonic(),3),status.get('phase'),read_owner_status()))
                    with self.lock:self.status=status
                    trace.write(json.dumps(status)+'\n')
                    if status['state'] in ('ABORTED','DONE'):reason=status['reason'];break
                    if not worker.is_alive():
                        if not rolling:raise ValueError('inference worker stopped')
                        worker_fault=True
                    if rolling:
                        # The 20 Hz grid never runs ahead of the clock and a slow send is not made up in a burst; while the robot walks or turns the loop
                        # also wakes when the next walking command is due, which can fall between two grid ticks.
                        after=time.monotonic()
                        if after>=next_tick:next_tick=max(next_tick+.05,after)
                        self.cancel.wait(max(0,wake_time(status['phase'],status.get('last_send_s'),(last_ack or {}).get('received_monotonic_s'),next_tick,after)-time.monotonic()))
                    else:
                        next_tick+=.05;self.cancel.wait(max(0,next_tick-time.monotonic()))
        except BaseException as exc:
            reason=repr(exc)
            if 'owner ACK rejected' in reason:
                try:
                    atomic(out/'owner_status_trace.json',{'reason':reason,'at_reject':read_owner_status(),'at_reject_monotonic_s':round(time.monotonic(),3),
                                                           'samples':list(owner_trace) if 'owner_trace' in locals() else [],
                                                           'note':'owner_status = /run/hb/status.env snapshots (high_alive/armed/state/mode/busy, remote_alive...), newest last'})
                except Exception:pass
            if apv is None:stop_result=getattr(exc,'apv_cleanup',None)
            if 'status' in locals():atomic(out/'last_status.json',status)
        finally:
            if apv is not None:stop_result=apv.close()
            if reason=='estimated_visual_goal' and status.get('arrival_look'):
                # STOP and RELEASE are answered: the pointing may start while the camera and the depth worker close (0.45 s on the robot). The task stays active until they have.
                with self.lock:self.status=dict(status,arrived=True,task_id=task_id,stop=stop_result,motion_requests_sent=apv.nonzero_sent_count if apv else 0)
            if collecting:gc.enable()
            self.cancel.set()
            if sensor is not None:sensor.close()
            if worker is not None:
                worker.join(timeout=1)
                if worker.is_alive():worker.terminate();worker.join(timeout=1)
                if worker.is_alive():worker.kill();worker.join()
            if loaded is not None and loaded.guard is not None:loaded.guard.close()
            if log is not None:log.close()
            if answer is None and not self.accepted:answer='Mình dừng rồi.' if 'cancelled' in reason else 'Mình chưa nhìn rõ chỗ đó nên chưa đi được, bạn thử lại giúp mình nhé.'
            result={'state':result_state,'accepted':self.accepted,'task_id':task_id,'reason':reason,'mode':'execute' if self.config['execute'] else 'shadow','motion_requests_sent':apv.nonzero_sent_count if apv else 0,'motion_requests_acknowledged':commands,'forward_requests_sent':apv.forward_sent_count if apv else 0,'yaw_requests_sent':apv.yaw_sent_count if apv else 0,'stop':stop_result,'physical_arrival_verified':False,'answer':answer or 'Tác vụ đã kết thúc; chưa xác nhận đã tới vật.'}
            if reason=='estimated_visual_goal' and status.get('arrival_look'):result['arrival_look']=status['arrival_look']   # body point of the final standing look, for pointing
            elif rolling and rolling.measurement:result['last_look']=dict(rolling.measurement)   # where a lost target was, for the next search
            if rolling and rolling.obstacle:result['obstacle']=rolling.obstacle
            if rolling and len(rolling.samples)>1:looks.append(look_record([s[0] for s in rolling.samples],fallback))   # a look that never got its five pictures
            if looks:result['looks']=looks;print('r1_assistant: standing looks: '+json.dumps(looks),file=sys.stderr,flush=True)
            try:atomic(out/'result.json',result)
            except OSError as exc:result['persistence_error']=repr(exc)
            with self.lock:
                self.status=result;self.active=False;self.marker.unlink(missing_ok=True);self.camera_lease.close()


def build_visual_navigation(config):
    """The planner of the visual approach, None for a configuration without a 'rolling' block (odometry presets).
    rolling_legs_used (set by the caller from earlier rounds) is shared with the leg limit, rolling_used_m with the distance that needs no obstacle watch."""
    if 'visual_segments' in config:raise ValueError('visual_segments was replaced by rolling: start from assistant/config/approach.json')   # never fall back to odometry
    if 'rolling' not in config:return None
    from ai_modules.navigation.rolling_approach import RollingApproach
    return RollingApproach(config['rolling'],config['planner']['controller'],config.get('rolling_legs_used',0),config.get('rolling_used_m',0.))


def build_navigation(config):
    strategy=config.get('navigation_strategy','turn_then_approach')
    if strategy=='gait_aware_arc':
        from ai_modules.navigation.gait_approach import GaitAwareApproach
        if type(config['gait_approach']['execute_enabled']) is not bool:raise ValueError('invalid navigation permission')
        if not config['planner']['controller'].get('cruise_until_goal',False):raise ValueError('gait strategy requires explicit cruise preset')
        for planner_key,gate_key in [('max_v_mps','max_v_mps'),('max_age_s','max_source_age_s'),('turn_threshold_rad','arc_heading_rad')]:
            if config['planner']['controller'][planner_key]!=config['gait_approach'][gate_key]:raise ValueError('inconsistent gait strategy '+gate_key)
        return GaitAwareApproach(config['gait_approach'],preview=not config['execute'])
    if strategy!='turn_then_approach':raise ValueError('unknown navigation strategy')
    from ai_modules.navigation.turn_approach import TurnThenApproach
    return TurnThenApproach(config['execution'],config['orientation'],preview=not config['execute']) if config['orientation']['enabled'] else None


def validate_config(config):
    # Shadow is deployment default; execute requires both configuration and owner opt-in.
    if type(config['execute']) is not bool or config['camera_hz']>20 or not 1<=config['camera_hz']:raise ValueError('invalid runtime config')
    if type(config.get('tracking_only_after_pin',False)) is not bool:raise ValueError('invalid tracking-only flag')
    if type(config.get('release_owner_after_stop',False)) is not bool:raise ValueError('invalid ownership release flag')
    if type(config.get('capture_retry_on_timeout',True)) is not bool:raise ValueError('invalid camera retry flag')
    if build_visual_navigation(config):
        if config.get('approach_mode','visual_tracking')!='visual_tracking' or config.get('tracking_only_after_pin',False) or config['odom'].get('depth_usage')!='continuous_validation':
            raise ValueError('rolling approach requires continuous visual measurements')
        if config['tracker'].get('backend')!='features' or config.get('release_owner_after_stop') is not True:
            raise ValueError('rolling approach requires the feature tracker and release after stop')
    if not 1<=config.get('tracking_camera_hz',config['camera_hz'])<=config['camera_hz']:raise ValueError('invalid tracking camera cadence')
    if config.get('tracking_only_after_pin') and config['odom'].get('depth_usage')!='initial_median_then_diagnostic':raise ValueError('tracking-only requires initial median mode')
    if config.get('approach_mode','visual_tracking') not in ('visual_tracking','initial_target_then_odom'):raise ValueError('invalid approach mode')
    if config.get('approach_mode')=='initial_target_then_odom':
        if config['odom'].get('depth_usage')!='initial_median_then_diagnostic' or not 10<=config.get('odom_hz',0)<=20:raise ValueError('invalid initial-target odometry mode')
    if type(config.get('gpu_warmup_runs')) is not int or not 1<=config['gpu_warmup_runs']<=10:raise ValueError('invalid GPU warmup runs')
    if not 1<=config.get('gpu_ready_timeout_s',0)<=60:raise ValueError('invalid GPU ready timeout')
    if not .05<=config['capture_rpc_timeout_s']<=.2 or not .1<=config['min_depth_interval_s']<=.3:raise ValueError('invalid capture/depth timing')
    if not 0<config.get('max_input_age_s',config['tracker']['max_age_s'])<=config['tracker']['max_age_s']:raise ValueError('invalid fresh input budget')
    from observation_policy import ObservationPolicy
    ObservationPolicy(config['observation_recovery'])
    if any(config['observation_recovery']['max_age_s']!=v for v in [config['planner']['controller']['max_age_s'],config['execution']['max_source_age_s'],config['temporal']['max_age_s'],config['odom']['max_observation_age_s']]):raise ValueError('inconsistent freshness limits')
    from ai_modules.navigation.turn_approach import TurnThenApproach
    if any(type(config['orientation'][key]) is not bool for key in ['enabled','execute_enabled','orientation_only']):raise ValueError('invalid orientation flags')
    TurnThenApproach(config['execution'],config['orientation'],preview=True)
    build_navigation(config)
    from ai_modules.vision.grounding_verify import validate_config as validate_verification
    validate_verification(config.get('grounding',{}).get('verification'))
    from ai_modules.vision.range_calibration import validate_config as validate_range_cal
    _rc=validate_range_cal(config.get('range_calibration'),ROOT)
    if _rc and _rc.get('ground_plane_enabled'):
        import numpy as _np
        _cp=ROOT/config['grounding']['calibration']
        if not _cp.is_file():raise FileNotFoundError('grounding calibration missing: '+str(_cp))
        with _np.load(_cp,allow_pickle=False) as _cal:
            if 'camera_matrix' not in _cal.files or 'dist_coeffs' not in _cal.files:
                raise ValueError('grounding calibration missing camera_matrix/dist_coeffs')


def main():
    p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);p.add_argument('--test-query');p.add_argument('--test-bbox',type=int,nargs=4);a=p.parse_args()
    config=json.loads(a.config.read_text())
    validate_config(config)
    instance=open(config['instance_lock'],'a')
    fcntl.flock(instance,fcntl.LOCK_EX|fcntl.LOCK_NB)
    manager=Manager(config)
    if a.test_query:
        manager.submit({'query':a.test_query,'_test_bbox':a.test_bbox})
        while manager.active:time.sleep(.1)
        print(json.dumps(manager.snapshot(),ensure_ascii=False));return
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*_):pass
        def do_POST(self):
            try:
                self.connection.settimeout(2.)
                if self.headers.get('Content-Type')!='application/json':raise ValueError('JSON required')
                size=int(self.headers.get('Content-Length','0'))
                if not 0<size<=4096:raise ValueError('invalid payload')
                payload=json.loads(self.rfile.read(size))
                if self.path=='/approach':code,value=manager.submit({'query':payload.get('query','')})
                elif self.path=='/cancel':
                    if manager.cancel and payload.get('task_id') in (None,manager.snapshot().get('task_id')):manager.cancel.set()
                    code,value=200,{'status':'cancel_requested','answer':'Đã yêu cầu dừng; chờ xác nhận từ robot.'}
                elif self.path=='/status':code,value=200,manager.snapshot()
                else:code,value=404,{'status':'unknown_endpoint'}
            except Exception as exc:code,value=400,{'status':'invalid_request','reason':type(exc).__name__}
            body=json.dumps(value,ensure_ascii=False).encode();self.send_response(code);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
    server=ThreadingHTTPServer(('127.0.0.1',5594),Handler)
    def shutdown(*_):
        if manager.cancel:manager.cancel.set()
        threading.Thread(target=server.shutdown,daemon=True).start()
    for sig in (signal.SIGTERM,signal.SIGINT):signal.signal(sig,shutdown)
    try:server.serve_forever(poll_interval=.1)
    finally:
        if manager.cancel:manager.cancel.set()
        if getattr(manager,'task_thread',None):manager.task_thread.join(timeout=3.)
        server.server_close()


if __name__=='__main__':main()
