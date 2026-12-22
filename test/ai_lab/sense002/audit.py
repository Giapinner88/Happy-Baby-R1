"""Make a shareable per-case review table for synthetic prompts and public references."""
import csv
from pathlib import Path
import json
import sys
from statistics import median
from score import correct

def export(runs,filename):
    with filename.open('x',newline='',encoding="utf-8-sig") as fp:
        w=csv.writer(fp,lineterminator="\n")
        w.writerow(['run','group','case','branch','expected','fact','reply','repeats',
                    'distinct_replies','number_or_unknown_ok','first_ms_p50','full_ms_p50'])
        for folder in runs:
            rows=[json.loads(x) for x in (folder/'pairs.jsonl').read_text().splitlines()]
            keys=['group','name','branch']
            groups={}
            for row in rows:
                groups.setdefault(tuple(row[k] for k in keys),[]).append(row)
            assert len(groups)==74
            for key,items in groups.items():
                assert len(items)==4 and all(not x.get('error') for x in items)
                d=items[0]
                replies=set(x['reply'] for x in items)
                w.writerow([folder.name,*key,d['expected'],d.get('fact'), ' | '.join(sorted(replies)),
                            len(items),len(replies),int(all(map(correct,items))),
                            *[round(median(x[k] for x in items),2) for k in ['first_ms','total_ms']]])
if __name__=='__main__':
    export([Path(arg) for arg in sys.argv[2:]],Path(sys.argv[1]))
