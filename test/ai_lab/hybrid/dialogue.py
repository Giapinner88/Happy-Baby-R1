"""What R1 says when the evidence alone settles the answer (T060). Short, mình and bạn, no talk about machines.

Zero, "not seen clearly" and "nobody was counted" are three different sentences. A supposition always repeats its condition, so a
listener hears which number was real. `turn` only rotates the wording: the same question twice does not sound recorded.
"""
from .evidence import spoken

_LOOK_AGAIN = {"người": "Bạn muốn mình nhìn lại rồi đếm không?", "ngón": "Bạn đưa tay lên để mình nhìn lại nhé?"}
_UNCLEAR = {
    "người": ("Mình chưa thấy rõ hết mọi người, bạn đứng thoáng ra một chút nhé.", "Mình nhìn chưa rõ nên chưa dám đếm, bạn chờ mình nhìn lại nhé?"),
    "ngón": ("Mình chưa nhìn rõ tay bạn, bạn đưa tay lên một chút nhé.", "Tay bạn đang bị khuất, bạn xoay lòng bàn tay về phía mình nhé."),
}
FAILED = "Mình chưa nhìn được lúc này, lát nữa bạn hỏi lại mình nhé."
DECLINED = "Ừ, vậy mình không nhìn nhé."
WHICH = "Bạn muốn mình đếm người hay đếm ngón tay?"
UNSURE = "Chuyện này mình chưa chắc, nên mình không dám nói bừa."
ASK_STAFF = (
    "Mình chưa có thông tin về việc này. Bạn hỏi ban tổ chức giúp mình nhé.",
    "Chuyện này mình chưa rõ. Bạn thử hỏi cô chú nhân viên nhé.",
    "Mình chưa biết câu trả lời. Bạn hỏi người phụ trách sự kiện nha.",
)
GESTURE_READY = "Mình làm được động tác đó. Nếu muốn xem, bạn cứ nhờ mình làm nhé."
NO_GESTURE = "Mình biết làm động tác, nhưng lúc này chưa làm được. Lát nữa bạn rủ mình lại nhé."
NO_RUN = "Mình không chạy ra ngoài được đâu, để an toàn mình chỉ ở quanh đây chơi cùng bạn thôi nhé."
NO_SCENE_VISION = "Lúc này mình chưa nhìn rõ vật hay màu sắc đó qua camera được, bạn kể cho mình nghe hoặc lát nữa có mạng mình xem giúp bạn nhé."
REPEAT = "Mình chưa nghe rõ, bạn nói lại giúp mình nhé."


def _pick(options, turn):
    return options[turn % len(options)]


def count(evidence, turn=0):
    """A look of this turn, whatever came out of it."""
    unit = evidence.value.unit if evidence.value else "ngón" if "hand" in evidence.link.source or "finger" in evidence.link.source else "người"
    if evidence.state == "failed":
        return FAILED
    if evidence.state != "ready":
        return _pick(_UNCLEAR[unit], turn)
    n = evidence.value.amount
    if unit == "người":
        return _pick(("Mình chưa thấy ai trong khung hình cả.", "Trước mặt mình chưa có ai cả."), turn) if n == 0 else \
            _pick(("Mình thấy %d người.", "Trước mặt mình có %d người."), turn) % n
    return "Bạn đang nắm tay lại mà." if n == 0 else _pick(("Bạn đang giơ %d ngón tay.", "Mình thấy %d ngón tay nè."), turn) % n


def suppose(evidence, words, base=None):
    """`words` is the change as the person said it, e.g. "thêm 3 người". `base` is where a chain of changes began."""
    base, v = (base or evidence.inputs[0]).value, evidence.value
    if v is None or v.unit in ("người", "ngón") and (type(v.amount) is not int or v.amount < 0):
        return "Có %s %s thôi, nên mình không tính vậy được." % (spoken(base.amount), base.unit)
    if v.amount == 0:
        return "Nếu từ %s %s mà %s thì không còn %s nào." % (spoken(base.amount), base.unit, words, "ai" if v.unit == "người" else v.unit)
    return "Nếu từ %s %s mà %s thì có %s %s." % (spoken(base.amount), base.unit, words, spoken(v.amount), v.unit)


def past(value, turn=0, unclear=False):
    if value is None and unclear:
        return "Lúc nãy mình nhìn chưa rõ nên không có số chắc chắn."
    if value is None:
        return "Lúc nãy mình chưa đếm nên không có số để nhắc lại."
    if value.amount == 0:
        return "Lúc nãy mình chưa thấy ai cả." if value.unit == "người" else "Lúc nãy bạn nắm tay lại."
    return _pick(("Lúc nãy mình thấy %s %s.", "Hồi nãy là %s %s nha."), turn) % (spoken(value.amount), value.unit)


def look_again(unit):
    return _LOOK_AGAIN[unit]
