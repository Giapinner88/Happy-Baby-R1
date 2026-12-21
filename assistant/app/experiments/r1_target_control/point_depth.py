"""Range of one selected box from the captured image itself. No camera, no network, no motion."""
import hashlib
import importlib.util
import json
import math
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
LOCAL=ROOT/'experiments/r1_object_grounding/p6_robot_local'
EDGE_FRACTION=.25
MIN_PIXELS=25
MAX_RELATIVE_MAD=.15


class LocalDepth:
    """The approach DAC engine, loaded for one image and freed again."""

    def __init__(self):
        config=json.loads((LOCAL/'config.json').read_text());self.folder=ROOT/config['model_dir']
        self.preprocess=config['preprocess_backend'];self.kind=depth_convention(self.folder)

    def depth(self,image_bgr):
        if self.kind is None:raise ValueError('unknown_depth_convention')
        spec=importlib.util.spec_from_file_location('dac_runtime',LOCAL/'dac_runtime.py')
        dac=importlib.util.module_from_spec(spec);spec.loader.exec_module(dac)
        geometry=dac.Geometry(self.folder/'geometry.npz',self.preprocess)
        x,_=geometry.prepare(image_bgr)
        model=dac.TensorRT(self.folder/'dac.engine')
        try:return geometry.restore(model.infer(x))
        finally:model.close()


def depth_convention(folder):
    """'ray_norm' only when the export says so for this very geometry file, otherwise None."""
    try:
        signature=json.loads((folder/'signature.json').read_text())
        geometry=hashlib.sha256((folder/'geometry.npz').read_bytes()).hexdigest()
        output=signature['output']
        if signature['geometry_sha256']==geometry and output['name']=='range' and 'Euclidean range metres' in output['units']:
            return 'ray_norm'
    except (OSError,ValueError,KeyError,TypeError):pass
    return None


def measure_range(image_bgr,bbox_xyxy,capture,config,*,backend=None):
    """range_sample for combined_target. A failed measurement has value_m None and an 'error'; it never raises."""
    import numpy as np
    sample={'source':'local_depth','value_m':None,'kind':None,'frame_sha256':capture.get('image_sha256'),
            'capture_monotonic_s':capture.get('rpc_midpoint_proxy_monotonic_s'),'valid_fraction':0.}
    try:
        backend=backend or LocalDepth()
        sample['kind']=backend.kind
        if backend.kind not in ('ray_norm','optical_z'):return {**sample,'error':'unknown_depth_convention'}
        depth,valid=backend.depth(image_bgr)
        depth=np.asarray(depth,dtype=float);valid=np.asarray(valid,dtype=bool)
    except Exception as exc:
        return {**sample,'error':'depth_unavailable','message':repr(exc)[:300]}
    if depth.shape!=tuple(image_bgr.shape[:2]) or valid.shape!=depth.shape:return {**sample,'error':'depth_size_mismatch'}
    x0,y0,x1,y1=bbox_xyxy;dx,dy=EDGE_FRACTION*(x1-x0),EDGE_FRACTION*(y1-y0)
    box=(slice(max(0,math.ceil(y0+dy)),max(0,math.floor(y1-dy))),slice(max(0,math.ceil(x0+dx)),max(0,math.floor(x1-dx))))
    centre=depth[box];usable=valid[box]&np.isfinite(centre);usable[usable]&=centre[usable]>0
    values=centre[usable];sample['valid_pixels']=int(values.size)
    sample['valid_fraction']=float(values.size/centre.size) if centre.size else 0.
    if values.size<MIN_PIXELS:return {**sample,'error':'too_few_pixels'}
    if sample['valid_fraction']<config['point_range_min_valid_fraction']:return {**sample,'error':'low_valid_fraction'}
    median=float(np.median(values));sample['relative_mad']=float(np.median(np.abs(values-median))/median)
    if sample['relative_mad']>MAX_RELATIVE_MAD:return {**sample,'error':'depth_spread'}
    return {**sample,'value_m':median}
