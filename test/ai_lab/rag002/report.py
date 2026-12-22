import csv
import json
from pathlib import Path
from statistics import median
import sys
from bench import CASES
from rag import Library
from session import Session
from time import perf_counter_ns as clock

def p95(values):
    return sorted(values)[(len(values)*95-1)//100]

def summarize(folder):
    rows=[json.loads(x) for x in (folder/'results.jsonl').read_text().splitlines()]
    keys={(x['profile'],x['cache'],x['rep'],x['case']) for x in rows}
    assert len(rows)==len(keys)==288
    assert all(x['first_ms']>0 and x['reply'].strip() for x in rows)
    lib=Library()
    local=Session('lab',lib)
    local.configure(demo_seconds=60)
    with (folder/'audit.csv').open('w',encoding='utf-8-sig',newline='') as fp:
        w=csv.writer(fp)
        w.writerow(['profile','prefix_cache','round','question','fact','cached','input','first_ms','full_ms','stop','raw','with_faq_guard'])
        for x in rows:
            q=CASES[x['case']][1]
            result=x['reply']
            if x['profile']!='base':
                local.cancel()
                req=local.begin(q,chat_only=x['profile']=='chat')
                assert req.hit.key==x['key']
                result=local.local_faq(req) or local.finish(req,result)
            w.writerow([x['profile'],x['cache'],x['rep'],q,x['key'],x['timings']['cache_n'],
                        x['usage']['prompt_tokens'],round(x['first_ms'],2),round(x['end_ms'],2),
                        x['finish'],x['reply'],result])
    for cache in [False,True]:
        for profile in ['base','rag','chat']:
            batch=[x for x in rows if x['profile']==profile and x['cache']==cache]
            assert len(batch)==48 and all(bool(x['timings']['cache_n'])==cache for x in batch)
            print(profile,cache,*(round(median([x['timings'][k] for x in batch]),2)
                                  for k in ('cache_n','prompt_n','prompt_ms')),
                  *[round(f([x[k] for x in batch]),3) for k in ['lookup_ms','first_ms','end_ms']
                    for f in (median,p95)],'truncated',sum(x['finish']=='length' for x in batch))
    times=[]
    for _ in range(100):
        for _,q,_ in CASES:
            local.cancel()
            t=clock()
            result=local.local_faq(local.begin(q))
            if result:
                times.append((clock()-t)/1e6)
    print('local_faq',len(times),median(times),p95(times))
if __name__=='__main__':
    summarize(Path(sys.argv[1]))
