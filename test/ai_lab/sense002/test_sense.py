import pytest
from sense import calc, valid, describe, Fact

@pytest.mark.parametrize('query,answer', [
    ('35 nhân 12 bằng bao nhiêu?',420), ('7 cộng 9',16),('7 chia 2',3.5),
    ('Tính giúp mình 3 + 2 × 5',13),('6 : 0',None), ('1 / 3',None),
    ('2**12',None),('1+2 rồi dừng',None), ('đừng tính 2+2',None),
    ('5+6=9',None), ('__import__("os")',None),('1+'*100+'1',None),
    ('2 cộng', None), ('00012 + 3',None), ('2 x 3',6), ('2+4+5+6+7+8',None)])
def test_calc(query,answer):
    assert calc(query)==answer

def test_grant():
    f=Fact('people',4,'turn1',1.0)
    assert valid(f,'turn1',1.2,True)
    for turn,now,ok in [('turn2',1.1,True),('turn1',1.1,False),('turn1',2.01,True),
                        ('turn1',0.9,True),('turn1',float('nan'),True)]:
        assert not valid(f,turn,now,ok)
        with pytest.raises(ValueError):
            describe(f,turn,now,ok)
    assert 'người' in describe(f,'turn1',1.2,True)
    assert 'không rõ' in describe(Fact('fingers',None,'turn1',1.0),'turn1',1.1,True)

def test_time_not_division():
    assert calc('12:30') is None

def test_revocation():
    from sense import Vision
    from types import SimpleNamespace
    import numpy as np
    obj=object.__new__(Vision)
    obj.hands=SimpleNamespace(process=lambda rgb: SimpleNamespace(multi_hand_landmarks=None))
    allowed=iter([True,False])
    with pytest.raises(ValueError,match='revoked'):
        obj.read(np.zeros((4,4,3),dtype='uint8'),'fingers',lambda *_: next(allowed),'1',0,lambda:0)
    with pytest.raises(ValueError,match='invalid input'):
        obj.read(None,'people',lambda *_:False,'1',0,lambda:0)

def test_disagreement():
    from sense import consensus
    assert consensus(0,0)==0
    assert consensus(4,4)==4
    assert consensus(1,0) is None
    assert consensus(None,1) is None

def test_numeric_screen():
    from score import correct
    assert correct(dict(reply='Mình chưa nhìn rõ, bạn thử lại nhé.',expected=None))
    assert not correct(dict(reply='Không rõ',expected=0))
    assert not correct(dict(reply='Mình tính được 14.',expected=4))
    assert correct(dict(reply='Kết quả là -61 nhé.',expected=-61))
    assert correct(dict(reply='Kết quả là 3,5 nhé.',expected=3.5))
