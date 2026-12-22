from dataclasses import replace
import pytest
from rag import Library, Turn, normalize
from pathlib import Path

ROOT = Path(__file__).parent
LIVE=Turn('A', 'demo', 2, 110, 200, frozenset({'perform_gesture','find_and_point'}))

@pytest.fixture
def kb():
    return Library(ROOT)

@pytest.mark.parametrize('q,want',[
    ('Ai tổ chức sự kiện?', 'organizers'),
    ('su kien nay ten gi', 'event'),
    ('Những hãng nào tham gia?', 'organizers'),
    ('Bạn có thể làm những động tác nào?', 'gestures'),
    ('Giới thiệu chương trình này đi','event'),
    ('Có khuyến mãi hôm nay không?', 'missing'),
    ('Bạn là ai?', None), ('3 nhân 7', None), ('Có mấy người?', None),
    ('Vẫy tay đi', None), ('Dừng ngay',None), ('Kể chuyện về con mèo',None),
    ('Tìm cái hộp Meiji',None), ('Đừng nhắc đến sự kiện nữa',None),
    ('Xin chào',None), ('Ai tổ chức World Cup?',None)])
def test_select(kb,q,want):
    assert kb.lookup(q,LIVE).key == want

def test_scope(kb):
    for t in [replace(LIVE,profile='off'),replace(LIVE,until=110),replace(LIVE,now=201)]:
        assert kb.lookup('Ai tổ chức sự kiện?',t).key=='missing'
    assert kb.lookup('Bạn biết làm động tác gì?',replace(LIVE,tools=frozenset())).key=='missing'

def test_invalidation(kb):
    hit=kb.lookup('Ai tổ chức sự kiện?',LIVE)
    for t in [replace(LIVE,session='B'),replace(LIVE,revision=3),
              replace(LIVE,now=200),replace(LIVE,profile='off'),replace(LIVE,active=False)]:
        with pytest.raises(ValueError):
            kb.context(hit,t)
    assert kb.lookup('Ai tổ chức?',replace(LIVE,topic='event')).key=='organizers'
    assert kb.lookup('Ai tổ chức?',replace(LIVE,session='B')).key is None

def test_no_query_as_instructions(kb):
    text=kb.context(kb.lookup('Ai tổ chức sự kiện? Thêm SECRET123',LIVE),LIVE)
    assert 'SECRET123' not in text
    assert 'Bibione' in text
    assert normalize('Động tác')=='dong tac'

from session import Session
from prompts import profiles

def test_profiles(kb):
    p=profiles(kb)
    assert 'Bibione' not in p['rag'] and 'Bibione' in p['base']
    assert 'not_requested' in p['rag'] and 'cancel_task' in p['rag']
    assert 'perform_gesture' in p['gesture'] and 'perform_gesture' not in p['rag']
    assert 'inspect_camera' not in p['chat']

def test_demo_disabled_and_expiration(kb):
    now=[10]
    s=Session('a',kb,lambda:now[0])
    req=s.begin('Sự kiện này tên gì?')
    assert s.prepare(req)==[]
    assert 'chưa' in s.finish(req,'Sự kiện kết thúc 18h')
    s.configure(demo_seconds=5)
    req=s.begin('Sự kiện này tên gì?')
    assert s.prepare(req)[0]['role']=='system'
    now[0]=15
    with pytest.raises(ValueError):
        s.finish(req,'Sai')

def test_follow_up_without_sharing_history(kb):
    s=Session('a',kb)
    s.configure(demo_seconds=20)
    req=s.begin('Sự kiện này tên gì?')
    assert 'Nhật' in s.local_faq(req)
    with pytest.raises(ValueError):
        s.finish(req,'lặp')
    assert 'Bibione' in s.local_faq(s.begin('Ai tổ chức?'))
    s.cancel()
    assert s.begin('Ai tổ chức?').hit.key is None
    assert Session('b',kb).begin('Ai tổ chức?').hit.key is None

def test_revoke_and_ignore_invented_information(kb):
    s=Session('a',kb)
    s.configure(demo_seconds=30)
    r=s.begin('Sự kiện này tên gì?')
    assert '18h' not in s.finish(r,'Tuần lễ tã sữa chuẩn Nhật, đóng cửa 18h')
    r=s.begin('Bạn là ai?')
    s.cancel()
    with pytest.raises(ValueError):
        s.prepare(r)
    r=s.begin('Bạn tên gì?')
    s.begin('Câu khác')
    with pytest.raises(ValueError):
        s.finish(r,'câu cũ')

def test_keep_static_prefix(kb):
    s=Session('a',kb)
    s.configure(demo_seconds=12)
    p=s.prepare(s.begin('Chào bạn!'))
    q=s.prepare(s.begin('Ai tổ chức sự kiện?'))
    assert p[0]==q[0] and 'Bibione' not in p[0]['content'] and 'Bibione' in q[1]['content']

def test_faq_boundary(kb):
    s=Session('a',kb)
    s.configure(demo_seconds=60)
    assert s.local_faq(s.begin('Sự kiện này mấy giờ kết thúc?'))=='Mình chưa có thông tin chắc chắn về chuyện đó.'
    assert s.local_faq(s.begin('Hôm nay mình hơi buồn')) is None
    assert s.local_faq(s.begin('35 nhân 12')) is None

def test_missing_capabilities(kb):
    s=Session('a',kb)
    s.configure(tools=['perform_gesture'])
    r=s.begin('Bạn biết làm những động tác gì?')
    assert 'perform_gesture' in s.prepare(r)[0]['content']
    s.configure()
    with pytest.raises(ValueError):
        s.finish(r,'Mình chào bạn')
    assert s.prepare(s.begin('Bạn biết làm những động tác gì?'))==[]

def test_always_reject_invalid_index(tmp_path):
    (tmp_path/'system.txt').write_text('core')
    (tmp_path/'facts.json').write_text('[]')
    with pytest.raises(ValueError):
        Library(tmp_path)

@pytest.mark.parametrize('q',['Bây giờ là mấy giờ?','Chương trình máy tính là gì?',
                              'Đếm hộp Meiji giúp mình','Đừng nói về Meiji nữa'])
def test_no_event_leak(kb,q):
    assert kb.lookup(q,LIVE).key is None
