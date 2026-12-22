"""Paired local smoke test. Public stills only. No runtime, cloud, audio or tools."""
import os
import base64
import json
from pathlib import Path
from time import monotonic as now
import sys
import resource
import cv2
import requests
from sense import Vision, calc, describe

PEOPLE = {'astronaut':1, 'bus':4, 'zidane':2, 'male_full_height_hands':1,
          'woman_hands':1, 'cats_and_dogs':0}
NEG = {n:0 for n in ['fist','left_hands','right_hands','pointing_up','thumb_up','victory','hand-woman-man']}
HANDS = {'fist':0,'thumb_up':1,'pointing_up':1,'victory':2,'left_hands':10,'right_hands':10,
         'crop5':5,'cats_and_dogs':None}
MATH = {'35 nhân 12 bằng bao nhiêu?':420,'358 cộng 767':1125,'92 trừ 153':-61,
        '7 chia 2':3.5,'Tính 3 + 2 × 5':13,'81 chia 9 cộng 12':21,
        '47 nhân 83':3901,'125 x 16':2000,'999 cộng 1':1000,'43 trừ 6 nhân 4':19,
        '9216 chia 32':288,'56 × 12 - 55':617}
FOLLOW = [('bus',4,'Nếu thêm 3 người nữa vào nhóm này thì có mấy người?',7),
          ('victory',2,'Nếu mình duỗi thêm 2 ngón nữa thì có mấy ngón duỗi?',4),
          ('zidane',2,'Nếu mỗi người có 3 quả bóng thì tổng cộng có bao nhiêu quả bóng?',6),
          ('pointing_up',1,'Nếu gấp đôi số ngón đang duỗi thì được mấy ngón?',2)]

def cases(b):
    for group,data in [('people',PEOPLE),('negative',NEG),('fingers',HANDS),('math',MATH),
                       ('follow',{name:ans for name,_,_,ans in FOLLOW})]:
        for name,answer in data.items():
            if group=='math':
                yield group,name,answer,name,None,None
                continue
            kind='fingers' if group=='fingers' or (group=='follow' and name in HANDS) else 'people'
            q=('Bạn thấy bao nhiêu người trong ảnh? Chỉ tính người thấy rõ đầu hoặc thân, kể cả một phần thân. Không tính bàn tay rời.'
               if kind=='people' else 'Có tổng cộng bao nhiêu ngón tay đang duỗi? Nếu không thấy bàn tay thì nói không rõ.')
            if group=='follow':
                q=next(x[2] for x in FOLLOW if x[0]==name)
            file='astronaut.png' if name=='astronaut' else ('left_hands' if name=='crop5' else name)+'.jpg'
            frame=cv2.imread(str(b/file))
            assert frame is not None, file
            if name=='crop5':
                frame=frame[:,:frame.shape[1]//2].copy()
            yield group,name,answer,q,kind,frame

def ask(client,question,frame,context,start,style=False,math_case=False):
    text=question+' Trả lời bằng tiếng Việt trong 1 câu ngắn, viết kết quả bằng chữ số, xưng mình gọi bạn. Nếu chưa đủ thông tin hãy nói không rõ.'
    if style=='guard':
        text=question+""" Trả lời tiếng Việt ngắn gọn bằng một câu trọn ý, đáp số bằng chữ số, chỉ xưng mình và gọi bạn. Khi chưa rõ hãy nói “Mình chưa nhìn rõ, bạn thử lại nhé.”"""
        if question.startswith('Nếu'):
            text+=' Đây là giả định. Bắt đầu câu bằng Nếu, nhắc điều kiện và kết quả. Không nói mình thấy hoặc đang thấy kết quả đó.'
        elif frame is None and (os.getenv('MATCHED')=='1' and math_case or context and context.startswith('Kết quả phép tính')):
            text+=' Chỉ nói đáp số, ví dụ “Kết quả là 18 nhé.” Không lặp phép tính.'
        else:
            text+=' Nếu có dữ kiện rõ, trả lời theo kiểu “Mình thấy ...” kèm số và đơn vị. Khi số là 0 hãy trả lời tự nhiên bằng lời phủ định.'
    elif style=='style':
        text=question+""" Bạn là R1. Nói với bạn mình bằng một câu tiếng Việt tự nhiên, ngắn, có chủ ngữ. Luôn tự xưng “mình”, gọi người nghe là “bạn”. Không dùng “tôi”, “tớ”, “em”. Trả lời đúng ý, viết đáp số bằng chữ số. Tránh chỉ nói một con số. Nếu tính toán chỉ nói kết quả, đừng chép lại phép tính. Nếu dữ kiện không rõ, nói “Mình chưa nhìn rõ, bạn thử lại nhé.” Nếu không phát hiện người, nói “Mình thấy 0 người trong khung hình.” Ví dụ cách nói: “Mình thấy bạn đang giơ 3 ngón tay.”, “Mình tính được 18 nhé.”"""
    if context:
        text+='\nDữ kiện đo được: '+context
    parts=[dict(type='text',text=text)]
    if frame is not None:
        jpg=cv2.imencode('.jpg',frame,[cv2.IMWRITE_JPEG_QUALITY,95])[1]
        url='data:image/jpeg;base64,'+base64.b64encode(jpg).decode()
        parts.insert(0,dict(type='image_url',image_url=dict(url=url)))
    payload=dict(model='local',messages=[dict(role='user',content=parts)],stream=True,
                 temperature=0,seed=42,cache_prompt=False,max_tokens=80)
    first=None
    reply=''
    with client.post('http://127.0.0.1:19872/v1/chat/completions',json=payload,
                     stream=True,timeout=30) as r:
        if not r.ok:
            raise RuntimeError(r.text[:250])
        for line in r.iter_lines(chunk_size=1):
            if not line.startswith(b'data: ') or line.endswith(b'[DONE]'):
                continue
            choice=json.loads(line[6:])['choices'][0]
            token=choice['delta'].get('content') or ''
            if token.strip() and first is None:
                first=round((now()-start)*1000,2)
            reply+=token
    return dict(first_ms=first,total_ms=round((now()-start)*1000,2),reply=reply)

def main(b,out):
    start=now()
    guard=os.getenv('GUARD')=='1'
    vision=Vision(b/'yolo.onnx',b/'pose.onnx' if guard else None)
    print('init_ms',round(1000*(now()-start)))
    client=requests.Session()
    client.trust_env=False
    data=list(cases(b))
    def measure(case,turn):
        group,name,answer,q,kind,frame=case
        t=now()
        if kind:
            f=vision.read(frame,kind,lambda tid,k:tid==turn and k==kind,turn,t,now)
            context=describe(f,turn,now(),True)
            return f.count,context
        n=calc(q)
        return n, f'Kết quả phép tính là {n}.' if n is not None else None
    with (out/'tools.jsonl').open('x') as fp:
        for rep in range(11):
            for i,c in enumerate(data):
                start=now()
                value,_=measure(c,str(i))
                ms=1000*(now()-start)
                print(json.dumps([rep,c[0],c[1],value,c[2],ms]),file=fp)
    print('peak_cpu_rss_kib',resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,flush=True)
    ask(client,'Chào bạn',None,None,now())
    ask(client,'Có gì đây?',data[0][-1],None,now())
    branches=['facts','style'] if os.environ.get('STYLE')=='1' else ['direct','facts']
    if guard:
        branches=['direct','guard']
    with (out/'pairs.jsonl').open('x') as fp:
        for rep in range(4):
            for i,c in enumerate(data):
                group,name,answer,q,kind,frame=c
                for branch in (branches if (i+rep)%2==0 else branches[::-1]):
                    row=dict(rep=rep,group=group,name=name,branch=branch,expected=answer)
                    start=now()
                    try:
                        context=None
                        if branch!='direct':
                            row['fact'],context=measure(c,f'{rep}-{i}')
                        row.update(ask(client,q,frame if branch=='direct' else None,context,start,
                                       'guard' if os.getenv('MATCHED')=='1' else branch,group=='math'))
                    except Exception as exc:
                        row['error']=str(exc)[:250]
                    print(json.dumps(row,ensure_ascii=False),file=fp,flush=True)
            print('round',rep,flush=True)
    vision.hands.close()

if __name__=='__main__':
    main(Path(sys.argv[1]),Path(sys.argv[2]))
