"""Diagnostic only. Compare box confidence, not keypoints, on development stills."""
import sys
from time import monotonic
from pathlib import Path
import cv2
import numpy as np
import onnxruntime as ort
from bench import cases

def run(b):
    opt=ort.SessionOptions()
    opt.intra_op_num_threads=2
    cv2.setNumThreads(1)
    model=ort.InferenceSession(str(b/'pose.onnx'),opt,providers=['CPUExecutionProvider'])
    samples=[]
    data=list(cases(b))
    for rep in range(11):
        for group,name,expected,_,_,frame in data:
            if group not in ('people','negative'):
                continue
            start=monotonic()
            x=cv2.resize(cv2.cvtColor(frame,cv2.COLOR_BGR2RGB),(640,640))
            preds=model.run(None,{'pixel_values':x.transpose(2,0,1)[None].astype('float32')/255})[0][0]
            nums=[int((preds[:,4]>=t).sum()) for t in (.35,.5)]
            if rep:
                samples.append(1000*(monotonic()-start))
            else:
                print(group,name,expected,*nums)
    print('ms p50/p95',np.percentile(samples,[50,95]))
if __name__=='__main__':
    run(Path(sys.argv[1]))
