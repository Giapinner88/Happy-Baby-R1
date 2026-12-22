"""Offline retrieval for R1. No camera, sockets, disk writes or model calls."""
from dataclasses import dataclass
import json
import math
from collections import Counter
from pathlib import Path
import re
import unicodedata


def normalize(text):
    text=unicodedata.normalize('NFD',text.casefold().replace('đ','d'))
    return ' '.join(re.findall('[a-z0-9]+',''.join(c for c in text if not unicodedata.combining(c))))


@dataclass(frozen=True)
class Turn:
    session: str
    profile: str
    revision: int
    now: float
    until: float
    tools: frozenset
    topic: str = ''
    active: bool = True


@dataclass(frozen=True)
class Hit:
    key: str | None
    turn: Turn


def matches(text,phrases):
    return any(' '+w+' ' in text for w in phrases)


class Library:
    def __init__(self,root=Path(__file__).parent):
        self.core=(root/'system.txt').read_text(encoding='utf8').strip()
        rows=json.loads((root/'facts.json').read_text(encoding='utf8'))
        self.index={x['key']:x for x in rows}
        scopes={'event':'demo','organizers':'demo','gestures':'perform_gesture','search':'find_and_point'}
        if not self.core or len(rows)!=len(self.index) or set(self.index)!=set(scopes):
            raise ValueError('invalid library')
        for k,row in self.index.items():
            if (row['scope']!=scopes[k] or not row['source'] or not row['text']
                    or len(row['text'])>240 or not row['phrases']):
                raise ValueError('invalid fact')

        # Tiny in-memory BM25 index. Only curated fields are searchable.
        self.tf={k:Counter(normalize(x['text']+' '+' '.join(x['phrases'])).split())
                 for k,x in self.index.items()}
        self.avg=sum(sum(c.values()) for c in self.tf.values())/len(self.tf)
        df=Counter(word for c in self.tf.values() for word in c)
        self.idf={w:math.log(1+(len(rows)-n+.5)/(n+.5)) for w,n in df.items()}

    def rank(self,key,q):
        counts=self.tf[key]
        norm=1.2*(.25+.75*sum(counts.values())/self.avg)
        return sum(self.idf[w]*counts[w]*2.2/(counts[w]+norm)
                   for w in sorted(set(q.split())) if w in counts)

    def allowed(self,key,t):
        scope=self.index[key]['scope']
        if scope=='demo':
            return t.profile=='demo' and math.isfinite(t.until) and t.now<t.until
        return scope in t.tools

    def lookup(self,query,t):
        if not t.active or not t.session or not math.isfinite(t.now):
            raise ValueError('inactive turn')
        if len(query)>512:
            return Hit(None,t)
        q=' '+normalize(query)+' '
        if matches(q,['dung ngay','dung lai','huy','dung nhac','khong nhac','bo qua',
                      'khong can','khong hoi','ngung','thoi dung','dung noi']):
            return Hit(None,t)
        if q.startswith((' tim ',' hay tim ',' chi cho ',' di toi ',' vay tay ',' chup ',' dem ')):
            return Hit(None,t)
        if matches(q,['chuong trinh may tinh','lap trinh','chuong trinh truyen hinh']):
            return Hit(None,t)
        event=matches(q,['su kien','chuong trinh','tuan le','ta sua','bibione','merries','meiji'])
        if matches(q,['gia bao nhieu','khuyen mai','giam gia','may gio','ngay nao','lich su kien',
                      'gia sua','gia ta','dia chi','thanh phan','cong dung','tai tro','gia ve',
                      'bao nhieu tien','ket thuc khi nao','bat dau khi nao']) and (event or t.topic=='event' or matches(q,['khuyen mai','gia ve','gia sua','gia ta','giam gia'])):
            return Hit('missing',t)
        follow=t.topic=='event' and matches(q,['ai to chuc','con ten','don vi nao','nhung ai','con ai'])
        if matches(q,['dong tac','cu chi','dieu bo','tim do','tim vat','chi vat','tim va chi']) and matches(
                q,['biet lam','lam duoc','co the lam','co nhung','kha nang','lam nhung','biet nhung','biet tim']):
            keys=('gestures','search')
        elif event or follow or matches(q,['hang nao tham gia','don vi nao tham gia','ai phoi hop']):
            keys=('organizers','event')
        else:
            return Hit(None,t)
        ranked=sorted(((self.rank(k,q),k) for k in keys
                       if matches(q,self.index[k]['phrases'])),reverse=True)
        if ranked:
            _,k=ranked[0]
            return Hit(k if self.allowed(k,t) else 'missing',t)
        return Hit('missing' if event or follow else None,t)

    def context(self,hit,t):
        old=hit.turn
        if (not t.active or not math.isfinite(t.now) or t.now<old.now or
            (t.session,t.revision,t.profile,t.tools,t.topic,t.until)!=
            (old.session,old.revision,old.profile,old.tools,old.topic,old.until)):
            raise ValueError('stale turn')
        if hit.key is None:
            return ''
        if hit.key=='missing':
            return 'Chưa có dữ kiện được xác nhận cho câu hỏi này.'
        if not self.allowed(hit.key,t):
            raise ValueError('expired')
        row=self.index[hit.key]
        return json.dumps({'source':row['source'],'fact':row['text']},ensure_ascii=False)
