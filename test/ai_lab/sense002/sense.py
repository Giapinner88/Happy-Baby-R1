"""Offline specialists. Inputs are public test fixtures, never a camera."""
import ast
from dataclasses import dataclass
from fractions import Fraction
import operator
import re

OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
       ast.Div: operator.truediv}

def calc(query):
    """Only an entire bounded numeric question. Ambiguity goes to the language layer."""
    if len(query) > 96:
        return None
    text = re.sub(r'^(?:tính giúp mình|tính|cho mình hỏi)\s+', '', query.lower().strip())
    text = re.sub(r'\s*(?:bằng bao nhiêu|là bao nhiêu|bằng mấy)?[?]?$', '', text)
    for word, op in [('cộng','+'),('trừ','-'),('nhân','*'),('chia','/')]:
        text = re.sub(r'\b'+word+r'\b',op,text)
    text = text.translate(str.maketrans('×x÷','**/')).strip()
    num = r'(?:0|[1-9][0-9]{0,5})'
    if not re.fullmatch(num+r'(?: *[+*/-] *'+num+r'){1,4}',text):
        return None
    def value(node):
        if isinstance(node,ast.Constant):
            return Fraction(node.value)
        return OPS[type(node.op)](value(node.left),value(node.right))
    try:
        result = value(ast.parse(text,mode='eval').body)
    except ZeroDivisionError:
        return None
    if abs(result)>10**9 or 1000 % result.denominator:
        return None
    return int(result) if result.denominator==1 else float(result)

@dataclass(frozen=True)
class Fact:
    kind: str
    count: int | None
    turn: str
    captured: float

def valid(f,turn,now,granted):
    return bool(granted and turn and f.turn==turn and 0<=now-f.captured<=1
                and f.kind in ('people','fingers') and
                (f.count is None or (type(f.count) is int and 0<=f.count<=100)))

def describe(f,turn,now,granted):
    if not valid(f,turn,now,granted):
        raise ValueError('expired or unauthorized')
    if f.count is None:
        return 'Kết quả không rõ, hãy hỏi lại.'
    label='người được phát hiện' if f.kind=='people' else 'ngón tay đang duỗi'
    return f'Trong khung hình có {f.count} {label}. Chỉ nói về phần nhìn thấy.'

class Vision:
    def __init__(self,weights,confirm=None):
        import cv2
        import mediapipe as mp
        import onnxruntime as ort
        cv2.setNumThreads(1)
        opt=ort.SessionOptions()
        opt.intra_op_num_threads=2
        self.detector=ort.InferenceSession(str(weights),opt,providers=['CPUExecutionProvider'])
        self.confirm=ort.InferenceSession(str(confirm),opt,providers=['CPUExecutionProvider']) if confirm else None
        self.hands=mp.solutions.hands.Hands(static_image_mode=True,max_num_hands=2,
                                            model_complexity=1,min_detection_confidence=.5)

    def read(self,frame,kind,permit,turn,captured,clock):
        import cv2
        import numpy as np
        if not valid(Fact(kind,None,turn,captured),turn,clock(),permit(turn,kind)):
            raise ValueError('invalid input')
        rgb=cv2.cvtColor(frame,cv2.COLOR_BGR2RGB)
        if kind=='people':
            x=cv2.resize(rgb,(640,640)).transpose(2,0,1)[None].astype('float32')/255
            logits,boxes=self.detector.run(None,{'pixel_values':x})
            probs=1/(1+np.exp(-np.clip(logits[0,:,0],-50,50)))
            keep=(logits[0].argmax(axis=1)==0)&(probs>=.35)
            count=int(keep.sum())
            if ((probs>=.2)&(probs<.35)&(logits[0].argmax(axis=1)==0)).any():
                count=None
            if self.confirm and count is not None:
                poses=self.confirm.run(None,{'pixel_values':x})[0][0]
                count=consensus(count,int((poses[:,4]>=.5).sum()))
        else:
            hands=self.hands.process(rgb).multi_hand_landmarks
            count=None
            if hands:
                count=0
                for hand in hands:
                    p=np.array([[m.x*rgb.shape[1],m.y*rgb.shape[0],m.z*rgb.shape[1]]
                                for m in hand.landmark])
                    def straight(a,b,c):
                        u,v=p[b]-p[a],p[c]-p[b]
                        return float(u@v)/max(1e-9,np.linalg.norm(u)*np.linalg.norm(v))>.72
                    for tip in (8,12,16,20):
                        count+=int(straight(tip-3,tip-2,tip) and
                                   np.linalg.norm(p[tip]-p[0])>np.linalg.norm(p[tip-2]-p[0]))
                    count+=int(straight(2,3,4) and
                               np.linalg.norm(p[4]-p[5])>.8*np.linalg.norm(p[5]-p[17]))
        f=Fact(kind,count,turn,captured)
        if not valid(f,turn,clock(),permit(turn,kind)):
            raise ValueError('revoked during inference')
        return f


def consensus(detected,pose):
    return detected if detected==pose else None
