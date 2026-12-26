"""What R1 says when the evidence alone settles the answer (T060). Natural, mình and bạn, no robotic readouts.

Zero, "not seen clearly" and "nobody was counted" are three different sentences. A supposition always repeats its condition, so a
listener hears which number was real. `turn` rotates the wording so consecutive answers sound like a real friend, not a recording.
"""
from .evidence import spoken

_LOOK_AGAIN = {
    "người": "Bạn muốn mình nhìn lại rồi đếm thử không?",
    "ngón": "Bạn đưa tay lên để mình đếm lại nha?",
}
GESTURE_SPOKEN_BY_ID = {
    "wave": (
        "Chào {call}, cho {self_w} gửi một cái vẫy tay nhé!",
        "Một cái vẫy tay chào {call} nha!",
        "Chào {call}, gặp {call} ở đây vui ghê!",
        "{self_cap} gửi {call} một cái vẫy tay thật tươi nha!",
        "Xin chào {call} nhé!",
    ),
    "heart": (
        "Thả tim tặng {call} nè!",
        "Một cái thả tim thật to dành cho {call}!",
        "Cho {self_w} gửi thêm chút yêu thương bằng cái thả tim nhé!",
        "Bắn tim cho {call} đây nè!",
        "Một trái tim nhỏ xinh dành cho {call} nhé!",
    ),
    "handshake": (
        "Bắt tay làm quen với {call} nhé!",
        "Bắt tay thay lời chào {call} nhé!",
        "Cho {self_w} làm quen với {call} bằng một cái bắt tay nha!",
        "Hợp tác vui vẻ nhé {call}!",
        "Rất vui được làm quen, {call} ơi!",
    ),
    "cool_pose": (
        "Để {self_w} tạo dáng thật ngầu cho {call} xem nha!",
        "Một, hai, ba… chuẩn bị máy ảnh nhé {call}!",
        "Cho {self_w} thử một dáng thật ngầu nhé, {call}!",
        "Tạo dáng cực chất tặng {call} nhé!",
        "{call_cap} chọn góc chụp đi, {self_w} tạo dáng cho.",
    ),
    "determined": (
        "Cố lên nhé {call}, {self_w} cổ vũ hết mình nè!",
        "Quyết tâm nào {call} ơi!",
        "Giơ nắm tay lấy tinh thần nào, {call}!",
        "Làm được mà {call}, cố lên nha!",
        "Nào, cho {self_w} cổ vũ {call} một cái!",
    ),
    "give_gift": (
        "Đến màn đưa quà rồi, {call} ơi!",
        "{call_cap} xem {self_w} diễn động tác đưa quà nhé!",
        "Màn tặng quà này dành cho {call}!",
        "Thử điệu tặng quà cho {call} xem nha!",
        "Cho {self_w} xin một màn tặng quà cho {call} nhé!",
    ),
}


def gesture_say(gesture_id: str, call: str = "bạn", self_w: str = "mình", turn: int = 0) -> str:
    pool = GESTURE_SPOKEN_BY_ID.get(gesture_id)
    if not pool:
        return ""
    fmt = {"call": call, "call_cap": call.capitalize(), "self_w": self_w, "self_cap": self_w.capitalize()}
    return _pick(pool, turn).format(**fmt)
_UNCLEAR = {
    "người": (
        "Mắt mình vừa nhìn hơi mờ nên chưa thấy hết mọi người, bạn đứng thoáng ra một chút để mình ngó lại nhé.",
        "Chỗ này hơi khuất mắt mình nên chưa dám đếm vội, chờ mình nhìn kỹ lại nha.",
        "Mắt mình ngó qua thấy hơi lờ mờ, bạn xích ra chỗ sáng chút giúp mình nhé.",
    ),
    "ngón": (
        "Mắt mình chưa nhìn rõ tay bạn lắm, bạn đưa tay lên cao chút để mình xem nhé.",
        "Tay bạn đang bị khuất góc nhìn của mắt mình rồi, bạn xoay lòng bàn tay về phía mình một chút nha.",
        "Mắt mình hơi khó nhìn các ngón tay rồi, bạn xòe tay thẳng hơn chút để mình đếm chuẩn nhé.",
    ),
}
NUMBER = ("Đây là số %d nha.", "Mình đọc được số %d đó.", "Số %d nè bạn.")  # written on what somebody shows
# One hand was seen: whoever holds up two hears it, and the robot has not claimed a sum.
ONE_HAND = ("Mình thấy một bàn tay đang giơ %d ngón.", "Có một bàn tay đang giơ %d ngón nè.", "Một bàn tay, đang giơ %d ngón nha.")
FAILED = "Ôi, lúc này mình chưa nhìn được, lát nữa bạn rủ mình xem lại nhé."
DECLINED = "Ừ, vậy mình không nhìn nữa đâu."
WHICH = "Bạn muốn mình đếm người hay đếm ngón tay nè?"
UNSURE = "Chuyện này mình chưa chắc lắm nên chưa dám nói bừa đâu."
ASK_STAFF = (
    "Cái này mình chưa có thông tin rồi, bạn hỏi giúp mình anh chị ban tổ chức nhé.",
    "Ôi, phần này mình chưa rõ lắm. Bạn thử hỏi cô chú nhân viên gần đây xem sao nha.",
    "Tiếc quá, chuyện này mình chưa nắm được. Bạn hỏi người phụ trách sự kiện giúp mình nhé.",
    "Cái đó mình không biết chắc đâu, bạn hỏi cô chú ở quầy cho chuẩn nha.",
    "Chưa ai dặn mình về chuyện đó cả, bạn hỏi anh chị nhân viên bên cạnh xem nhé.",
    "Mình không dám đoán bừa chỗ này đâu, bạn ghé hỏi ban tổ chức cho yên tâm nha.",
)
GESTURE_READY_SAY = (
    "Mình làm được động tác đó nè. Nếu muốn xem thì bạn cứ bảo mình làm nhé.",
    "Tất nhiên là được chứ! Lúc nào thích xem bạn cứ rủ mình làm nha.",
    "Có chứ, cái đó mình làm quen lắm. Muốn thử ngay thì cứ gọi mình nhé.",
)
GESTURE_READY = GESTURE_READY_SAY[0]
NO_GESTURE_SAY = (
    "Tay mình đang hơi vướng chút nên chưa làm động tác đó ngay được, bạn đợi mình xíu rồi rủ lại nha!",
    "Nhịp này tay mình chưa kịp giơ lên làm động tác đó rồi, chút nữa bạn rủ mình thử lại nhé!",
    "Ơ, tay mình đang tạm nghỉ một chút nên chưa làm động tác đó được, lát nữa bạn gọi mình làm cho xem nha!",
)
NO_GESTURE = NO_GESTURE_SAY[0]
NO_RUN_SAY = (
    "Mình không chạy ra ngoài được đâu, để an toàn mình chỉ ở quanh đây chơi cùng bạn thôi nhé.",
    "Ui, mình không ra ngoài cổng chạy được đâu. Mình đứng ở đây nói chuyện với bạn cho an toàn nha.",
    "Ra ngoài xa thì mình không đi được rồi, mình ở lại đây bầu bạn cùng bạn nha.",
)
NO_RUN = NO_RUN_SAY[0]
NO_SCENE_VISION_SAY = (
    "Mắt mình vừa nhìn hơi mờ một chút nên chưa thấy rõ món đó, bạn mô tả thêm giúp mình với nhé!",
    "Chỗ này mắt mình chưa soi kỹ được trông nó thế nào, bạn kể sơ cho mình đoán thử đi!",
    "Lượt này mắt mình nhìn chưa rõ lắm, bạn đưa lại gần hơn hoặc kể cho mình nghe xem nó giống cái gì nha?",
)
NO_SCENE_VISION = NO_SCENE_VISION_SAY[0]
RIDDLE_LAUGH = (
    "Haha, câu đố mẹo này làm khó mình rồi đó! Bạn bật mí đáp án cho mình nghe với nhé.",
    "Ui, câu này xoắn não quá, mình chịu thua luôn nè. Bạn nói đáp án cho mình học lỏm đi!",
    "Chà, mình nghĩ mãi mà vẫn chưa ra đâu. Bạn đoán hay bật mí luôn cho mình nghe với nha!",
    "Hì, câu này lắt léo thật đấy, não mình quay vòng vòng rồi. Bạn cho mình biết đáp án đi!",
    "Trời ơi, bạn đố khó quá đi mất! Mình xin đầu hàng, bật mí ngay đi nào.",
)
REPEAT = "Mình chưa nghe rõ lắm, bạn nói lại giúp mình một chút nhé."


def _pick(options, turn):
    return options[turn % len(options)]


def pick_turn(options, turn):
    return options[(max(turn, 1) - 1) % len(options)]


def count(evidence, turn=0, previous=None):
    """A look of this turn, whatever came out of it."""
    unit = evidence.value.unit if evidence.value else "ngón" if "hand" in evidence.link.source or "finger" in evidence.link.source else "người"
    if evidence.state == "failed":
        return FAILED
    if evidence.state != "ready":
        return _pick(_UNCLEAR[unit], turn)
    n = evidence.value.amount
    if unit == "số":
        return _pick(NUMBER, turn) % n
    if unit == "người":
        if n == 0:
            return _pick((
                "Ôi, mình nhìn quanh chưa thấy ai đứng trước mặt cả.",
                "Chỗ trước mặt mình hiện chưa có ai đâu nè.",
                "Mình ngó thử rồi mà chưa thấy ai ở đây cả.",
                "Trước mặt mình đang vắng, chưa thấy ai hết nha.",
                "Lúc này chưa có ai đứng trong tầm nhìn của mình đâu.",
                "Ủa, trống trơn à, mình chưa thấy ai hết nhé.",
                "Chỗ này tạm thời chưa thấy bóng ai nha.",
            ), turn)
        if previous is not None and type(previous) is int and previous != n:
            if n < previous:
                return _pick((
                    "Giờ còn %d người nhé.",
                    "Bớt đi rồi, hiện chỉ còn %d người thôi nha.",
                    "Mình nhìn lại thấy còn %d người nè.",
                    "Lúc này giảm xuống còn %d người rồi đó.",
                    "Ồ, giờ còn lại %d người thôi.",
                ), turn) % n
            diff = n - previous
            return _pick((
                "Giờ có thêm %d người, thành %d người nhé.",
                "Mới vào thêm %d người nữa, tổng là %d người nha.",
                "Đông hơn rồi, tăng %d người nên giờ có %d người nè.",
                "Thêm %d người so với lúc nãy, tổng cộng %d người nhé.",
                "Mình đếm lại là %d người, nhiều hơn trước %d người đó.",
            ), turn) % ((n, diff) if turn % 5 == 4 else (diff, n))
        return _pick((
            "Mình thấy %d người ở trước mặt nhé.",
            "Có %d người trước mặt nè.",
            "Mình đếm được %d người nha.",
            "Trước mặt mình đang có %d người.",
            "Nhìn nhanh thì có %d người ở đây đó.",
            "Hiện tại có %d người đang đứng trước mình nè.",
            "Mình vừa đếm kỹ rồi, %d người nhé.",
            "Cả thảy %d người trong khung nhìn nha.",
            "Ồ, có %d người trước mặt mình nè.",
        ), turn) % n
    if n == 0:
        return _pick((
            "Ơ, bạn đang nắm tay lại mà, chưa xòe ngón nào đâu nè.",
            "Mình thấy bạn đang nắm tay lại rồi, chưa xòe ngón nào đâu.",
            "Bạn đang nắm chặt tay mà, đâu có giơ ngón nào đâu nha.",
            "Chưa có ngón nào xòe ra hết đó bạn ơi.",
            "Tay đang khép lại rồi nên là 0 ngón nhé.",
            "Mình chưa thấy ngón nào giơ lên cả nha.",
        ), turn)
    if evidence.reason == "one_hand":
        return _pick(ONE_HAND, turn) % n
    if previous is not None and type(previous) is int and previous != n:
        return _pick((
            "Giờ là %d ngón tay nhé.",
            "Đổi rồi nè, giờ bạn đang giơ %d ngón nha.",
            "Mình nhìn lại thấy %d ngón tay rồi.",
            "Hiện tại là %d ngón tay đó.",
            "Cập nhật nhé, đang có %d ngón tay nè.",
        ), turn) % n
    return _pick((
        "Mình thấy %d ngón tay nhé.",
        "Bạn đang giơ %d ngón tay nè.",
        "Có %d ngón tay nha.",
        "Mình đếm được %d ngón tay.",
        "Nhìn rõ rồi, %d ngón tay đó.",
        "Đúng %d ngón tay đang xòe ra nhé.",
        "Mình soi thấy %d ngón nè.",
        "Tay bạn đang giơ %d ngón nha.",
    ), turn) % n


def suppose(evidence, words, base=None, turn=0):
    """`words` is the change as the person said it, e.g. "thêm 3 người". `base` is where a chain of changes began."""
    base, v = (base or evidence.inputs[0]).value, evidence.value
    if v is None or v.unit in ("người", "ngón") and (type(v.amount) is not int or v.amount < 0):
        return _pick((
            "Đang có %s %s thôi mà, nên mình không tính kiểu đó được đâu.",
            "Có mỗi %s %s thôi, nên phép tính này không trừ vậy được nè.",
            "Mình chỉ thấy có %s %s thôi, chưa đủ để bớt nhiều như thế đâu.",
        ), turn) % (spoken(base.amount), base.unit)
    if v.amount == 0:
        gone = "ai" if v.unit == "người" else v.unit
        return _pick((
            "Nếu từ %s %s mà %s thì hết sạch, chẳng còn %s nào đâu.",
            "Nếu đang có %s %s mà %s thì không còn %s nào nữa nè.",
            "Nếu lấy %s %s mà %s thì coi như không còn %s nào hết nha.",
        ), turn) % (spoken(base.amount), base.unit, words, gone)
    return _pick((
        "Nếu từ %s %s mà %s thì tính ra sẽ có %s %s đó.",
        "Nếu đang từ %s %s mà %s thì có %s %s nè.",
        "Nếu lấy %s %s mà %s thì sẽ có %s %s nha.",
        "Nếu giữ %s %s rồi %s thì mình nhẩm ra là có %s %s đó bạn.",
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
        "Mình vẫn nhớ rõ, lúc nãy là %s %s đó bạn.",
        "Lần trước mình ghi nhận là %s %s nhé.",
        "Theo trí nhớ vừa rồi thì là %s %s nha.",
        "Trước đó một chút là %s %s đó.",
    ), turn) % (spoken(value.amount), value.unit)


def look_again(unit):
    return _LOOK_AGAIN[unit]

LOST_PERSON_SAY = (
    "Đừng lo nhé, bạn đứng yên ở đây một chút rồi gọi cô chú nhân viên gần nhất giúp tìm người nhà nha.",
    "Mình không biết người nhà bạn đang ở đâu, bạn ở nguyên chỗ an toàn và nhờ nhân viên ban tổ chức hỗ trợ nhé.",
    "Bình tĩnh nha, bạn cứ đứng yên chỗ đông người sáng sủa rồi nhờ cô chú có thẻ nhân viên hỗ trợ tìm giúp nhé.",
    "Mình không tự gọi người nhà được, nên bạn ở yên ngay đây và báo bác bảo vệ hoặc nhân viên gần nhất nha.",
)
