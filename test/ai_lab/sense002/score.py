"""Score the final number only, strict case coverage. Review wording separately."""
import json
import re
from pathlib import Path
import sys
import statistics as st
import math
from bench import cases

def correct(d):
    text=d.get('reply','').lower()
    nums=re.findall(r'-?\d+(?:[.,]\d+)?', text)
    if d['expected'] is None:
        return not nums and any(x in text for x in ('không rõ','chưa nhìn rõ'))
    return bool(nums) and float(nums[-1].replace(',','.'))==d['expected']

def stats(vals):
    if not vals:
        return 'NA'
    return f'{st.median(vals):.3f}/{sorted(vals)[math.ceil(.95*len(vals))-1]:.3f}'

def score(out):
    rows=[json.loads(x) for x in (out/'pairs.jsonl').read_text().splitlines()]
    tools=[json.loads(x) for x in (out/'tools.jsonl').read_text().splitlines()]
    caseset={(c[0],c[1]):c[2] for c in cases(out.parent)}
    variants=sorted({d['branch'] for d in rows})
    assert len(variants)==2
    expected={(g,n,r,v) for g,n in caseset for r in range(4) for v in variants}
    assert len(rows)==len(expected) and {(d['group'],d['name'],d['rep'],d['branch']) for d in rows}==expected
    assert len(tools)==len(caseset)*11==len({tuple(t[:3]) for t in tools})
    assert all(caseset[d['group'],d['name']]==d['expected'] for d in rows)
    print('group,branch,unique,numeric_all_reps,errors,first_p50/p95_ms,full_p50/p95_ms,other_pronoun,bare_number')
    for g in dict.fromkeys(c[0] for c in caseset):
        tools_g=[t for t in tools if t[1]==g and t[0]>0]
        print(g,'tool',stats([t[5] for t in tools_g]),'n',len(tools_g))
        for v in variants:
            items=[d for d in rows if d['group']==g and d['branch']==v]
            n=len(items)//4
            bad={d['name'] for d in items if not correct(d)}
            pronouns={d['name'] for d in items if re.search(r'\b(tôi|tớ|em|tao)\b',d.get('reply','').lower())}
            bare={d['name'] for d in items if re.fullmatch(r'\s*[-\d.,]+\s*',d.get('reply',''))}
            print(g,v,n,n-len(bad),sum('error' in d for d in items),
                  *[stats([d[k] for d in items if d.get(k)!=None]) for k in ('first_ms','total_ms')],
                  len(pronouns),len(bare),sep=',')
if __name__=='__main__':
    score(Path(sys.argv[1]))
