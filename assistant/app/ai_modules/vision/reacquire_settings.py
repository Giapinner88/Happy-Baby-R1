"""Tracker re-acquisition settings, validated without OpenCV (config checks run where cv2 is absent)."""


def reacquire_settings(config):
    """Validated (max_s, min_score, margin, search_px, scales); max_s 0 disables re-acquisition."""
    max_s=config.get('reacquire_max_s',0.);score=config.get('reacquire_min_score',.7)
    margin=config.get('reacquire_margin',.1);pad=config.get('reacquire_search_px',80.)
    scales=config.get('reacquire_scales',[.9,1.,1.1,1.25])
    if type(max_s) not in (int,float) or not 0<=max_s<=5:raise ValueError('invalid reacquire_max_s')
    if type(score) not in (int,float) or not .5<=score<=1:raise ValueError('invalid reacquire_min_score')
    if type(margin) not in (int,float) or not 0<=margin<=.5:raise ValueError('invalid reacquire_margin')
    if type(pad) not in (int,float) or not 10<=pad<=300:raise ValueError('invalid reacquire_search_px')
    if (not isinstance(scales,list) or not 1<=len(scales)<=8
            or not all(type(v) in (int,float) and .5<=v<=2 for v in scales)):raise ValueError('invalid reacquire_scales')
    return max_s,score,margin,pad,scales
