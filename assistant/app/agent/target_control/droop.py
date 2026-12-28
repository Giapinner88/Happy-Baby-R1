"""The arm hangs below its command by its own weight. How far, and what that does to the finger."""
import functools
import math
import os
import xml.etree.ElementTree as ET

import numpy as np

from control import ARM_NAMES,chain_fk,load_chain

# How far each arm joint hangs below its command per Nm that the arm weighs on it (teleop_arm_kp 40). Fitted to 18 pointings of the robot on
# 2026-12-23 and 24: predicted this way, the finger is 0.7 deg off on average and 1.3 deg at most, instead of 7.3 and 9.3 deg.
DROOP_RAD_PER_NM=(.0222,.0241,.0642,.0355,0.)
DROOP_MAX_RAD=.15


@functools.lru_cache(maxsize=4)
def _arm_weights(urdf,stamp,side):
    """For each arm joint the (mass, centre) pairs of what moves with it, up to the next joint, in the frame of its link."""
    tree=ET.parse(urdf);xyz=lambda e:np.array([float(v) for v in e.find('origin').get('xyz','0 0 0').split()])
    fixed=[(j.find('parent').get('link'),j.find('child').get('link'),xyz(j)) for j in tree.iter('joint') if j.get('type')=='fixed']
    def of(link,at):
        inertial=tree.find(f".//link[@name='{link}']/inertial");found=[]
        if inertial is not None:found.append((float(inertial.find('mass').get('value')),at+xyz(inertial)))
        for parent,child,offset in fixed:
            if parent==link:found+=of(child,at+offset)
        return found
    return [of(tree.find(f".//joint[@name='{side}_{part}_joint']/child").get('link'),np.zeros(3)) for part in ARM_NAMES]


def droop(urdf,side,q):
    """What to add to the command so that the arm, which hangs below it by its own weight, ends at q."""
    chain=load_chain(urdf,[f'{side}_{part}_joint' for part in ARM_NAMES]);axes=[];weights=[]
    for i,pairs in enumerate(_arm_weights(str(urdf),os.stat(urdf).st_mtime_ns,side)):
        T=chain_fk(chain[:i+1],q[:i+1]);axes.append((T[:3,3],T[:3,:3]@chain[i][2]))
        weights.append([(mass,T[:3,:3]@centre+T[:3,3]) for mass,centre in pairs])
    result=[]
    for i,(origin,axis) in enumerate(axes):
        torque=sum(axis@np.cross(centre-origin,[0.,0.,-9.81*mass]) for pairs in weights[i:] for mass,centre in pairs)
        result.append(float(np.clip(-DROOP_RAD_PER_NM[i]*torque,-DROOP_MAX_RAD,DROOP_MAX_RAD)))
    return result


def finger_angle_deg(urdf,side,a,b):
    """Between the directions of the finger in two poses of the arm."""
    chain=load_chain(urdf,[f'{side}_{part}_joint' for part in ARM_NAMES])
    return math.degrees(math.acos(max(-1.,min(1.,float(chain_fk(chain,a)[:3,0]@chain_fk(chain,b)[:3,0])))))
