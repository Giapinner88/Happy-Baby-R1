"""What R1 says when the evidence alone settles the answer (T060). Natural, mình and bạn, no robotic readouts.

Zero, "not seen clearly" and "nobody was counted" are three different sentences. A supposition always repeats its condition, so a
listener hears which number was real. `turn` rotates the wording so consecutive answers sound like a real friend, not a recording.
"""
from .evidence import spoken

_LOOK_AGAIN = {
    "người": "Bạn muốn mình nhìn lại rồi đếm thử không?",
    "ngón": "Bạn đưa tay lên để mình đếm lại nha?",
}
_UNCLEAR = {
    "người": (
        "Mình nhìn chưa rõ hết mọi người, bạn đứng thoáng ra một chút để mình xem lại nhé.",
        "Chỗ này hơi khuất nên mình chưa thấy rõ để đếm vội, chờ mình nhìn lại nha.",
    ),
    "ngón": (
        "Mình chưa nhìn rõ tay bạn lắm, bạn đưa tay lên cao chút để mình xem nhé.",
        "Tay bạn đang bị khuất rồi, bạn xoay lòng bàn tay về phía mình một chút nha.",
    ),
}
FAILED = "Ôi, lúc này mình chưa nhìn được, lát nữa bạn rủ mình xem lại nhé."
DECLINED = "Ừ, vậy mình không nhìn nữa đâu."
WHICH = "Bạn muốn mình đếm người hay đếm ngón tay nè?"
UNSURE = "Chuyện này mình chưa chắc lắm nên chưa dám nói bừa đâu."
ASK_STAFF = (
    "Cái này mình chưa có thông tin rồi, bạn hỏi giúp mình anh chị ban tổ chức nhé.",
    "Ôi, phần này mình chưa rõ lắm. Bạn thử hỏi cô chú nhân viên gần đây xem sao nha.",
    "Tiếc quá, chuyện này mình chưa nắm được. Bạn hỏi người phụ trách sự kiện giúp mình nhé.",
    "Cái đó mình không biết chắc đâu, bạn hỏi cô chú ở quầy cho chuẩn nha.",
)
GESTURE_READY_SAY = (
    "Mình làm được động tác đó nè. Nếu muốn xem thì bạn cứ bảo mình làm nhé.",
    "Tất nhiên là được chứ! Lúc nào thích xem bạn cứ rủ mình làm nha.",
)
GESTURE_READY = GESTURE_READY_SAY[0]
NO_GESTURE_SAY = (
    "Mình biết làm động tác đó, mà lúc này chưa làm được thôi. Lát nữa bạn rủ mình lại nhé.",
    "Động tác đó mình làm được, nhưng giờ đang tạm nghỉ tay chút rồi. Chút nữa mình làm cho bạn xem nha.",
)
NO_GESTURE = NO_GESTURE_SAY[0]
NO_RUN_SAY = (
    "Mình không chạy ra ngoài được đâu, để an toàn mình chỉ ở quanh đây chơi cùng bạn thôi nhé.",
    "Ui, mình không ra ngoài cổng chạy được đâu. Mình đứng ở đây nói chuyện với bạn cho an toàn nha.",
)
NO_RUN = NO_RUN_SAY[0]
NO_SCENE_VISION_SAY = (
    "Lúc này mình chưa nhìn rõ vật hay màu sắc đó qua camera được, bạn kể cho mình nghe hoặc lát nữa có mạng mình xem giúp bạn nhé.",
    "Giờ mình chưa xem kỹ được món đó đang trông thế nào đâu, bạn mô tả sơ cho mình đoán thử đi.",
)
NO_SCENE_VISION = NO_SCENE_VISION_SAY[0]
RIDDLE_LAUGH = (
    "Haha, câu đố mẹo này làm khó mình rồi đó! Bạn bật mí đáp án cho mình nghe với nhé.",
    "Ui, câu này xoắn não quá, mình chịu thua luôn nè. Bạn nói đáp án cho mình học lỏm đi!",
    "Chà, mình nghĩ mãi mà vẫn chưa ra đâu. Bạn đoán hay bật mí luôn cho mình nghe với nha!",
)
REPEAT = "Mình chưa nghe rõ lắm, bạn nói lại giúp mình một chút nhé."


def _pick(options, turn):
    return options[turn % len(options)]


def pick_turn(options, turn):
    return options[(max(turn, 1) - 1) % len(options)]


def count(evidence, turn=0):
    """A look of this turn, whatever came out of it."""
    unit = evidence.value.unit if evidence.value else "ngón" if "hand" in evidence.link.source or "finger" in evidence.link.source else "người"
    if evidence.state == "failed":
        return FAILED
    if evidence.state != "ready":
        return _pick(_UNCLEAR[unit], turn)
    n = evidence.value.amount
    if unit == "người":
        if n == 0:
            return _pick((
                "Ôi, mình nhìn quanh chưa thấy ai đứng trước mặt cả.",
                "Chỗ trước mặt mình hiện chưa có ai đâu nè.",
                "Mình ngó thử rồi mà chưa thấy ai ở đây cả.",
            ), turn)
        return _pick((
            "Để mình xem nào, trước mặt mình đang có %d người nè.",
            "Mình đếm được có %d người ở trước mặt đó.",
            "Ở trước mặt mình đang có %d người nha.",
        ), turn) % n
    if n == 0:
        return _pick((
            "Ơ, bạn đang nắm tay lại mà, chưa xòe ngón nào đâu nè.",
            "Mình thấy bạn đang nắm tay lại rồi, chưa xòe ngón nào đâu.",
        ), turn)
    return _pick((
        "Để mình đếm nhé, bạn đang giơ %d ngón tay nè.",
        "Mình thấy bạn đang xòe %d ngón tay đó.",
        "Ừm, %d ngón tay nha bạn.",
    ), turn) % n


def suppose(evidence, words, base=None, turn=0):
    """`words` is the change as the person said it, e.g. "thêm 3 người". `base` is where a chain of changes began."""
    base, v = (base or evidence.inputs[0]).value, evidence.value
    if v is None or v.unit in ("người", "ngón") and (type(v.amount) is not int or v.amount < 0):
        return _pick((
            "Đang có %s %s thôi mà, nên mình không tính kiểu đó được đâu.",
            "Có mỗi %s %s thôi, nên phép tính này không trừ vậy được nè.",
        ), turn) % (spoken(base.amount), base.unit)
    if v.amount == 0:
        gone = "ai" if v.unit == "người" else v.unit
        return _pick((
            "Nếu từ %s %s mà %s thì hết sạch, chẳng còn %s nào đâu.",
            "Nếu đang có %s %s mà %s thì không còn %s nào nữa nè.",
        ), turn) % (spoken(base.amount), base.unit, words, gone)
    return _pick((
        "Nếu từ %s %s mà %s thì tính ra sẽ có %s %s đó.",
        "Nếu đang từ %s %s mà %s thì có %s %s nè.",
        "Nếu lấy %s %s mà %s thì sẽ có %s %s nha.",
    ), turn) % (spoken(base.amount), base.unit, words, spoken(v.amount), v.unit)


def past(value, turn=0, unclear=False):
    if value is None and unclear:
        return "Lúc nãy mình nhìn chưa rõ lắm nên chưa dám chắc con số đâu."
    if value is None:
        return "Lúc nãy mình chưa đếm nên chưa có số để nhắc lại cho bạn đâu."
    if value.amount == 0:
        return "Lúc nãy mình nhìn quanh chưa thấy ai cả." if value.unit == "người" else "Lúc nãy bạn đang nắm tay lại đó."
    return _pick((
        "Lúc nãy mình đếm được %s %s đó.",
        "Hồi nãy mình nhớ là có %s %s nha.",
        "Mới vừa rồi mình thấy %s %s nè.",
    ), turn) % (spoken(value.amount), value.unit)


def look_again(unit):
    return _LOOK_AGAIN[unit]
