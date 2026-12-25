"""Coupled head+arm proposal from one optical ray and matching capture state."""
import math
import numpy as np
from control import (ARM_NAMES,HEAD_JOINTS,chain_fk,limits,load_chain,point_arm,validate_target)


POINT_LIMITS={'point_range_min_m':(.2,1.),'point_range_max_m':(2.,6.),'point_range_max_skew_s':(.01,.3),
              'point_range_min_valid_fraction':(.5,1.),'point_compensation_gain':(0.,1.),'point_compensation_cap_rad':(0.,.15)}


def finite_number(value):return type(value) in (int,float) and math.isfinite(value)


def validate_config(vision):
    for name in ['assumed_range_m','max_state_rpc_gap_s','head_solver_step_rad',
                 'head_jacobian_step_rad','head_damping','head_max_error_deg']:
        value=vision[name]
        if type(value) not in (int,float) or not math.isfinite(value) or value<=0:
            raise ValueError('invalid '+name)
    preferred_arm(0,vision['arm_side_deadband_deg'])
    if type(vision['head_solver_iterations']) is not int or vision['head_solver_iterations']<=0:
        raise ValueError('invalid head_solver_iterations')
    for name in ['head_command_pitch_rad','head_command_yaw_rad']:
        value=vision[name]
        if len(value)!=2 or not all(math.isfinite(v) for v in value) or not value[0]<value[1]:
            raise ValueError('invalid '+name)
    for name in ['camera_mount_verified','allow_other_arm_if_ik_fails','try_measured_arm_seed']:
        if type(vision[name]) is not bool:raise ValueError('invalid '+name)
    for name,(low,high) in POINT_LIMITS.items():
        if not finite_number(vision[name]) or not low<=vision[name]<=high:raise ValueError('invalid '+name)


def preferred_arm(yaw_rad,deadband_deg):
    if not math.isfinite(yaw_rad) or not math.isfinite(deadband_deg) or not 0<=deadband_deg<90:
        raise ValueError('invalid yaw or neutral deadband')
    if yaw_rad>math.radians(deadband_deg):return 'left','head_target_left'
    if yaw_rad<-math.radians(deadband_deg):return 'right','head_target_right'
    return 'right','head_target_neutral_use_right'


def camera_pose(urdf,pitch_yaw,vision):
    q=np.asarray(pitch_yaw,dtype=float)
    R=np.asarray(vision['optical_to_head_rotation'],dtype=float)
    t=np.asarray(vision['camera_translation_in_head_m'],dtype=float)
    if q.shape!=(2,) or not np.all(np.isfinite(q)):raise ValueError('finite pitch/yaw required')
    if R.shape!=(3,3) or not np.all(np.isfinite(R)) or not np.allclose(R.T@R,np.eye(3),atol=1e-6) or not np.isclose(np.linalg.det(R),1):
        raise ValueError('invalid camera mount rotation')
    if t.shape!=(3,) or not np.all(np.isfinite(t)):raise ValueError('invalid camera mount translation')
    chain=load_chain(urdf,['head_pitch_joint','head_yaw_joint'])
    T=chain_fk(chain,q);mount=np.eye(4);mount[:3,:3]=R;mount[:3,3]=t
    return T@mount


def solve_head_point(urdf,point,q0,control,vision):
    point=np.asarray(point,dtype=float);q=np.asarray(q0,dtype=float).copy()
    if point.shape!=(3,) or not np.all(np.isfinite(point)):raise ValueError('invalid target xyz')
    bounds=limits(urdf,control)
    lo=np.array([bounds['head_pitch_joint'][0],bounds['head_yaw_joint'][0]])
    hi=np.array([bounds['head_pitch_joint'][1],bounds['head_yaw_joint'][1]])
    if np.any(q<lo) or np.any(q>hi):raise ValueError('head at capture outside planning envelope')
    # The controller's final sender clips the head to these ranges (RobotSpec.hpp). Yaw is solved inside its range, so
    # a target too far to the side is unreachable and the search turns the body. Turning cannot help pitch: there the
    # head stops at its range and the arm still points.
    low,high=vision['head_command_yaw_rad'];lo[1]=max(lo[1],low);hi[1]=min(hi[1],high)
    def error(values):
        T=camera_pose(urdf,values,vision);direction=point-T[:3,3]
        if np.linalg.norm(direction)<1e-8:raise ValueError('target at camera origin')
        return T[:3,2]-direction/np.linalg.norm(direction)
    eps=vision['head_jacobian_step_rad']
    for _ in range(vision['head_solver_iterations']):
        J=np.column_stack([(error(q+np.eye(2)[i]*eps)-error(q-np.eye(2)[i]*eps))/(2*eps) for i in range(2)])
        delta=np.linalg.solve(J.T@J+vision['head_damping']*np.eye(2),-J.T@error(q))
        n=np.linalg.norm(delta)
        if n>vision['head_solver_step_rad']:delta*=vision['head_solver_step_rad']/n
        before,q=q,np.clip(q+delta,lo,hi)
        if np.abs(q-before).max()<1e-7:break
    residual=error(q)
    angle=math.degrees(2*math.asin(min(1.,float(np.linalg.norm(residual))/2)))
    pitch=float(np.clip(q[0],*vision['head_command_pitch_rad']))
    return {'frame':'waist_yaw_link','captured_pitch_yaw_rad':list(map(float,q0)),
            'candidate_pitch_yaw_rad':q.tolist(),'candidate_pitch_yaw_deg':np.degrees(q).tolist(),
            'residual_deg':angle,'solved':angle<=vision['head_max_error_deg'],
            'pitch_limited':pitch!=float(q[0]),
            'joints_rad':{'head_pitch_joint':pitch,'head_yaw_joint':float(q[1])}}


def resolve_point_range(ray,capture,vision,range_sample):
    """(range along the ray in metres, source, why the measurement was not used)."""
    def assumed(reason):return vision['assumed_range_m'],'assumed_not_measured',reason
    if not isinstance(range_sample,dict):return assumed('missing_sample')
    s=range_sample
    if s.get('error'):return assumed(s['error'])
    if s.get('source') not in ('local_depth','ground_plane','ground_plane_limit','support_plane'):return assumed('unknown_source')
    if s.get('kind') not in ('ray_norm','optical_z'):return assumed('unknown_depth_convention')
    if not s.get('frame_sha256') or s['frame_sha256']!=capture.get('image_sha256'):return assumed('frame_mismatch')
    stamp,taken=s.get('capture_monotonic_s'),capture['rpc_midpoint_proxy_monotonic_s']
    if not finite_number(stamp) or not finite_number(taken) or abs(stamp-taken)>vision['point_range_max_skew_s']:
        return assumed('timestamp_mismatch')
    if not finite_number(s.get('valid_fraction')) or not vision['point_range_min_valid_fraction']<=s['valid_fraction']<=1:
        return assumed('low_valid_fraction')
    if not finite_number(s.get('value_m')) or s['value_m']<=0:return assumed('invalid_value')
    unit=np.asarray(ray,dtype=float);unit=unit/np.linalg.norm(unit)
    distance=float(s['value_m'] if s['kind']=='ray_norm' else s['value_m']/unit[2])
    if not vision['point_range_min_m']<=distance<=vision['point_range_max_m']:return assumed('out_of_range')
    return distance,s['source'],{'ground_plane_limit':'foot_not_seen_or_far','support_plane':'height_estimated'}.get(s['source'])


def compensate_point(joints_rad,measured_rad,side,bounds,vision):
    """One static correction of the pointing arm from encoder samples of the steady hold; None joints = keep the command."""
    def skip(reason):return {'applied':False,'reason':reason,'joints_rad':None}
    names=[f'{side}_{part}_joint' for part in ARM_NAMES]
    try:samples=np.array([[row[name] for name in names] for row in measured_rad],dtype=float)
    except (KeyError,TypeError,ValueError):return skip('missing_feedback')
    if len(samples)<10 or not np.all(np.isfinite(samples)):return skip('missing_feedback')
    if np.degrees(np.ptp(samples,axis=0)).max()>.5:return skip('unstable_feedback')
    target=np.array([joints_rad[name] for name in names],dtype=float);error=target-np.median(samples,axis=0)
    if np.degrees(np.abs(error)).max()<=1:return skip('error_small')
    cap=vision['point_compensation_cap_rad'];wanted=vision['point_compensation_gain']*error;delta=np.clip(wanted,-cap,cap)
    low,high=np.array([bounds[name] for name in names]).T;command=np.clip(target+delta,low,high)
    result={**joints_rad,**dict(zip(names,command.tolist()))}
    try:validate_target(result,bounds)
    except ValueError:return skip('invalid_command')
    return {'applied':True,'reason':None,'joints_rad':result,'delta_rad':(command-target).tolist(),
            'capped_joints':int(np.count_nonzero(delta!=wanted)),'limited_joints':int(np.count_nonzero(command!=target+delta))}


def waist_transform(q,urdf):
    """waist_yaw_link in pelvis_link for the measured waist joints q."""
    waist=[q['waist_roll_joint'],q['waist_yaw_joint']]
    if not np.all(np.isfinite(waist)):raise ValueError('finite waist joints required')
    return chain_fk(load_chain(urdf,['waist_roll_joint','waist_yaw_joint']),waist)


def body_to_waist(point,q,urdf):
    """A pelvis_link point in waist_yaw_link, the frame of the arm and head planners, for the measured waist joints q."""
    point=np.asarray(point,dtype=float)
    if point.shape!=(3,) or not np.all(np.isfinite(point)):raise ValueError('finite body point required')
    T=waist_transform(q,urdf)
    return T[:3,:3].T@(point-T[:3,3])


def waist_to_body(point,q,urdf):
    """The inverse of body_to_waist: a waist_yaw_link point (camera geometry) in pelvis_link, whose yaw is the body heading."""
    point=np.asarray(point,dtype=float)
    if point.shape!=(3,) or not np.all(np.isfinite(point)):raise ValueError('finite waist point required')
    T=waist_transform(q,urdf)
    return T[:3,:3]@point+T[:3,3]


def combined_target(ray,capture,urdf,control,vision,*,range_sample=None):
    validate_config(vision)
    ray=np.asarray(ray,dtype=float)
    if ray.shape!=(3,) or not np.all(np.isfinite(ray)) or ray[2]<=0:raise ValueError('invalid forward optical ray')
    ray/=np.linalg.norm(ray)
    distance,range_source,fallback=resolve_point_range(ray,capture,vision,range_sample)
    measured=range_source in ('local_depth','ground_plane')
    state=capture['state_near_rpc_midpoint_proxy'];q=state['q_rad']
    gap=abs(state['received_monotonic_s']-capture['rpc_midpoint_proxy_monotonic_s'])
    if not math.isfinite(gap) or gap>vision['max_state_rpc_gap_s']:raise ValueError('state too far from RPC midpoint proxy')
    q0=[q['head_pitch_joint'],q['head_yaw_joint']]
    T=camera_pose(urdf,q0,vision)
    point=T[:3,3]+T[:3,:3]@(distance*ray)
    planned=plan_point(point,q,urdf,control,vision)
    details={'assumed_range_m':vision['assumed_range_m'],'range_source':range_source,
        'range_used_m':distance,'range_is_measured':measured,'range_fallback_reason':fallback,
        'camera_pose_at_capture':T.tolist(),'camera_mount_verified':vision['camera_mount_verified'],
        'exposure_timestamp_verified':False,'state_rpc_proxy_gap_s':gap,
        'limitations':['Nominal camera extrinsics and '+({'local_depth':'monocular depth','ground_plane':'floor range','ground_plane_limit':'floor range limit','support_plane':'estimated height of what carries it'}.get(range_source,'assumed range'))+': approximate direction only',
                      'No collision/balance validation; waist/body/scene assumed stationary after capture']}
    return {**planned,'details':{**details,**planned['details']}}


def plan_point(point,q,urdf,control,vision,*,head_required=True,tucked=False):
    """Head and arm joints that aim at a waist_yaw_link point, from the measured joints q.
    head_required=False: a point below the head range still gets the arm, with the head at its limit.
    tucked: the elbow stays at the side and only the forearm points, so that the arm does not sweep into a desk right in front:
    on its way it keeps 0.13 m from an edge that is 0.20 m before the body."""
    point=np.asarray(point,dtype=float)
    head=solve_head_point(urdf,point,[q['head_pitch_joint'],q['head_yaw_joint']],control,vision)
    details={'approximate_target_waist_xyz_m':point.tolist(),'head':head}
    if head_required and not head['solved']:return {'status':'unreachable_head','joints_rad':None,'details':details}
    side,reason=preferred_arm(head['joints_rad']['head_yaw_joint'],vision['arm_side_deadband_deg'])
    details.update(preferred_arm=side,arm_selection_reason=reason,arm_side_deadband_deg=vision['arm_side_deadband_deg'])
    attempts=[]
    fallback_allowed=vision['allow_other_arm_if_ik_fails'] and reason!='head_target_neutral_use_right'
    sides=[side]+(['right' if side=='left' else 'left'] if fallback_allowed else [])
    for candidate in sides:
        measured=[q.get(f'{candidate}_{part}_joint') for part in ARM_NAMES]
        seeds=[('configured',None)]
        if tucked:seeds=[('tucked',[.5,.35 if candidate=='left' else -.35,0.,-.9,0.])]
        elif vision['try_measured_arm_seed'] and all(v is not None for v in measured):seeds.insert(0,('measured_at_capture',measured))
        solved=[]
        for seed_name,seed in seeds:
            arm=point_arm(urdf,candidate,point,control,seed)
            attempts.append({'side':candidate,'seed':seed_name,'angular_error_deg':arm['angular_error_deg'],'solved':arm['solved']})
            if arm['solved']:solved.append(arm)
        if not solved:continue
        if all(v is not None for v in measured):
            arm=min(solved,key=lambda r:sum((r['joints_rad'][f'{candidate}_{part}_joint']-v)**2 for part,v in zip(ARM_NAMES,measured)))
        else:arm=min(solved,key=lambda r:r['angular_error_deg'])
        joints={**head['joints_rad'],**arm['joints_rad']};validate_target(joints,limits(urdf,control))
        details.update(selected_arm=candidate,arm_fallback_used=candidate!=side,arm=arm,ik_attempts=attempts,
                       untouched_arm_behavior='Held at fresh encoder at stream start by existing sender')
        return {'status':'planned','joints_rad':joints,'details':details}
    details['ik_attempts']=attempts
    return {'status':'unreachable_arm','joints_rad':None,'details':details}
