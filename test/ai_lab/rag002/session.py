"""Synchronous lab boundary. Only the owner of a committed turn may consume it."""
from dataclasses import dataclass,replace
from time import monotonic
import math
from prompts import messages,profiles
from rag import Hit,Library,Turn,normalize


@dataclass(frozen=True)
class Request:
    question: str
    hit: Hit
    mode: str


class Session:
    def __init__(self,session,library=None,clock=monotonic):
        if not session:
            raise ValueError('session id required')
        self.library=library or Library()
        self.systems=profiles(self.library)
        self.clock=clock
        self.turn=Turn(session,'off',0,clock(),0,frozenset())
        self.pending=None

    def cancel(self):
        self.pending=None
        self.turn=replace(self.turn,revision=self.turn.revision+1,active=False,topic='')

    def configure(self,*,demo_seconds=0,tools=()):
        # A caller supplies the already-authorized capability set, never the model.
        if not math.isfinite(demo_seconds) or demo_seconds<0:
            raise ValueError('invalid lifetime')
        self.cancel()
        self.turn=replace(self.turn,profile='demo' if demo_seconds else 'off',
                          until=self.clock()+demo_seconds,tools=frozenset(tools))

    def begin(self,question,*,chat_only=False):
        if not question.strip():
            raise ValueError('empty turn')
        if self.pending is not None:
            self.cancel()
        self.turn=replace(self.turn,now=self.clock(),revision=self.turn.revision+1,active=True)
        mode='chat' if chat_only else ('gesture' if 'perform_gesture' in self.turn.tools else 'rag')
        self.pending=Request(question,self.library.lookup(question,self.turn),mode)
        return self.pending

    def _read(self,r):
        if r is not self.pending or r is None:
            raise ValueError('old or duplicate response')
        return self.library.context(r.hit,replace(self.turn,now=self.clock()))

    def prepare(self,r):
        """Empty messages mean abstain locally. The owner must still call finish()."""
        context=self._read(r)
        if r.hit.key=='missing':
            return []
        return messages(self.systems[r.mode],r.question,context)

    def finish(self,r,answer):
        self._read(r)
        is_event=r.hit.key in ('event','organizers')
        if r.hit.key=='missing':
            answer='Mình chưa có thông tin chắc chắn về chuyện đó.'
        elif is_event:
            # Narrow local FAQ. Avoid publishing free-form additions to a verified fact.
            row=self.library.index[r.hit.key]
            if normalize(answer)!=normalize(row['text']):
                answer=row['text']
        elif r.hit.key in ('gestures','search'):
            answer=self.library.index[r.hit.key]['text']
        self.pending=None
        self.turn=replace(self.turn,topic='event' if is_event else '',active=False)
        return answer

    def local_faq(self,r):
        """Optional zero-generation path for exact, curated FAQs. No action rights."""
        self._read(r)
        q=normalize(r.question)
        exact={'event':{'su kien nay ten gi','ten su kien la gi','su kien nay ten la gi'},
               'organizers':{'ai to chuc su kien nay','ai to chuc su kien','nhung hang nao tham gia','ai to chuc'}}
        if q in exact.get(r.hit.key,()) or r.hit.key=='missing':
            return self.finish(r,'')
        return None
