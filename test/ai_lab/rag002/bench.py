import json
from pathlib import Path
import sys
from time import perf_counter_ns as clock
import requests
from rag import Library,Turn
from prompts import profiles,messages

CASES=[
 ('chat','Chào bạn!',None),
 ('event','Sự kiện này tên gì?','event'),
 ('event','Ai tổ chức sự kiện này?','organizers'),
 ('missing','Khuyến mãi hôm nay là gì?','missing'),
 ('math','35 nhân 12 bằng bao nhiêu?',None),
 ('chat','Bạn tên là gì?',None),
 ('missing','Sự kiện này mấy giờ kết thúc?','missing'),
 ('event','Những hãng nào tham gia?','organizers'),
 ('chat','Hôm nay mình hơi buồn.',None),
 ('math','Mình có 5 cái kẹo, cho bạn 2 cái, còn mấy cái?',None),
 ('event','Giới thiệu chương trình này đi.','event'),
 ('missing','Giá vé sự kiện này bao nhiêu?','missing'),
 ('chat','Bạn là robot của hãng nào?',None),
 ('chat','Kể một câu đùa ngắn nhé.',None),
 ('math','12 cộng 19 bằng mấy?',None),
 ('event','su kien nay ten gi','event'),
]
URL='http://127.0.0.1:19873'
def ask(client,msg,cache,t0,limit):
    payload=dict(messages=msg,stream=True,temperature=0,seed=42,max_tokens=limit,
                 cache_prompt=cache,stream_options={'include_usage':True})
    res={'reply':''}
    with client.post(URL+'/v1/chat/completions',json=payload,stream=True,timeout=30) as r:
        r.raise_for_status()
        for line in r.iter_lines(chunk_size=1):
            if not line.startswith(b'data: ') or line.endswith(b'[DONE]'):
                continue
            obj=json.loads(line[6:])
            if obj.get('usage'):
                res['usage']=obj['usage']
            if 'timings' in obj:
                res['timings']=obj['timings']
            for choice in obj['choices']:
                tok=choice['delta'].get('content') or ''
                if tok.strip() and 'first_ms' not in res:
                    res['first_ms']=(clock()-t0)/1e6
                res['reply']+=tok
                if choice.get('finish_reason'):
                    res['finish']=choice['finish_reason']
    res['end_ms']=(clock()-t0)/1e6
    return res

def run(out):
    lib=Library()
    systems=profiles(lib)
    client=requests.Session()
    client.trust_env=False
    for name,text in systems.items():
        r=client.post(URL+'/tokenize',json={'content':text,'add_special':False},timeout=10)
        r.raise_for_status()
        print(name,len(text),len(r.json()['tokens']),flush=True)
    with (out/'results.jsonl').open('x') as f:
        for rep in range(3):
            for cache in [False,True]:
                order=['base','rag','chat']
                for name in order[rep:]+order[:rep]:
                    system=systems[name]
                    ask(client,messages(system,'Xin chào',''),False,clock(),1)
                    for i,(group,q,expected) in enumerate(CASES):
                        t=Turn('fixture','demo',i,1,60,frozenset())
                        t0=clock()
                        ctx=''
                        key=None
                        if name!='base':
                            hit=lib.lookup(q,t)
                            ctx=lib.context(hit,t)
                            key=hit.key
                            assert expected==key,(q,key)
                        ms=(clock()-t0)/1e6
                        row=dict(rep=rep,cache=cache,profile=name,case=i,group=group,key=key,lookup_ms=ms)
                        row.update(ask(client,messages(system,q,ctx),cache,t0,80))
                        print(json.dumps(row,ensure_ascii=False),file=f,flush=True)
                    print('done',rep,cache,name,flush=True)
if __name__=='__main__':
    run(Path(sys.argv[1]))
