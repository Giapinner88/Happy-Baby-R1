"""Range of one selected box from where it meets the floor. No model, no camera, no network, no motion."""
import math

HIDDEN_FOOT_MIN_M=1.5   # an object whose foot is not seen is taken to be at least this far, unless the floor says nearer


def floor_range(bbox_xyxy,wh,capture,urdf,vision,calibration):
    """range_sample along the ray of the box centre, from where the box meets the floor; the geometry and the assumption of the walk.
    The object stands upright on the floor. If its foot is not seen (below the picture, behind something, on a table) or is far,
    the floor only says how far it is at most (never above point_range_max_m): source 'ground_plane_limit'. The aim error grows
    with the difference of 1/range, so the value is the middle of 1/range between HIDDEN_FOOT_MIN_M and that limit.
    No model, no GPU. None: the floor says nothing."""
    import numpy as np
    from ai_modules.vision.openai_grounding import optical_ray
    from ai_modules.vision.range_calibration import ground_plane_distance
    from vision_geometry import camera_pose,waist_transform
    try:
        state=capture['state_near_rpc_midpoint_proxy'];q=state['q_rad']
        body_camera=waist_transform(q,urdf)@camera_pose(urdf,[q['head_pitch_joint'],q['head_yaw_joint']],vision)
        x0,y0,x1,y1=map(float,bbox_xyxy);column=(x0+x1)/2;clipped=y1>=wh[1]-2
        with np.load(calibration,allow_pickle=False) as cal:matrix,dist=cal['camera_matrix'],cal['dist_coeffs']
        foot=ground_plane_distance((column,min(y1,wh[1]-1.)),matrix,dist,body_camera,imu_quaternion_wxyz=state['imu_quaternion_wxyz'])
        limit=vision['point_range_max_m']
        if foot['status']=='estimated':
            ray=body_camera[:3,:3]@np.asarray(optical_ray([column,(y0+y1)/2],wh,calibration)['unit_xyz'],dtype=float)
            away=math.hypot(*(np.asarray(foot['point_body_m'])[:2]-body_camera[:2,3]))
            value=away/max(math.hypot(ray[0],ray[1]),1e-6)
        elif foot['reason'] in ('ray_above_or_near_horizon','range_out_of_bounds','planar_range_out_of_bounds'):value=math.inf
        else:return None
    except (KeyError,TypeError,ValueError,OSError):return None
    unseen=clipped or value>limit
    if unseen:
        value=limit=min(value,limit)
        if limit>HIDDEN_FOOT_MIN_M:value=2/(1/HIDDEN_FOOT_MIN_M+1/limit)
    return {'source':'ground_plane_limit' if unseen else 'ground_plane','value_m':value,'kind':'ray_norm','limit_m':limit if unseen else None,
            'frame_sha256':capture.get('image_sha256'),'capture_monotonic_s':capture.get('rpc_midpoint_proxy_monotonic_s'),
            'valid_fraction':1.,'foot':foot}


def thing_range(bbox_xyxy,wh,capture,urdf,vision,calibration,word,furniture=()):
    """object_range() of a box in this capture, plus 'support' for the walk. None: the word or the pose is not known."""
    import numpy as np
    from ai_modules.vision.object_range import object_range,support_of
    from vision_geometry import camera_pose,waist_transform
    try:
        state=capture['state_near_rpc_midpoint_proxy'];q=state['q_rad']
        body_camera=waist_transform(q,urdf)@camera_pose(urdf,[q['head_pitch_joint'],q['head_yaw_joint']],vision)
        with np.load(calibration,allow_pickle=False) as cal:lens=cal['camera_matrix'],cal['dist_coeffs']
        found=object_range(word,bbox_xyxy,wh,*lens,body_camera,state['imu_quaternion_wxyz'],furniture)
        return found and {**found,'support':support_of(found,bbox_xyxy,*lens)}
    except (KeyError,TypeError,ValueError,OSError):return None


def range_of_thing(found,capture,vision,value_m=None):
    """range_sample for combined_target from thing_range(). 'ground_plane' while the floor under its foot is the measurement,
    else 'support_plane': the height of what carries it is an estimate."""
    from ai_modules.vision.object_range import ON_FLOOR
    sure=found['on']=='floor' and found['foot_seen'] and found['p_floor']>=ON_FLOOR
    value=found['range_m'] if value_m is None else value_m
    return {'source':'ground_plane' if sure and value<=vision['point_range_max_m'] else 'support_plane',
            'value_m':min(vision['point_range_max_m'],max(vision['point_range_min_m'],value)),'kind':'ray_norm',
            'frame_sha256':capture.get('image_sha256'),'capture_monotonic_s':capture.get('rpc_midpoint_proxy_monotonic_s'),'valid_fraction':1.,'thing':found}
