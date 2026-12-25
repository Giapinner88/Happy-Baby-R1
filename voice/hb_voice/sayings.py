"""Every fixed sentence that the robot says of its own, by situation, and the one picker for them.

An answer to a question is not here: that is KB002, a tale or a model. The voice, the assistant service and the simulation all read this
file, so it needs the standard library only and knows nothing of either. Each process has its own memory of what was said.

The sound of PREPARED is made once and kept under the exact words (own_lines.py): another word here is paid for again. Each of them has
its counterpart in voice/config/lines/nghe_an.json, so a new sentence goes there, too, under "new".

The robot sounds like a person. No sentence mentions a model, a system, data, a network or whom it asks (the user, 2026-12-25).
"""

from __future__ import annotations

import random
import threading
from collections import OrderedDict
from typing import NamedTuple

# ---------------------------------------------------------------- an order was taken
# Said as soon as an order is taken. It does not repeat the order (the user, 2026-12-24). No question, or the person answers it. No
# promise to walk, which may still be refused. About 1 s, so that it is over when YOLO has found the thing.
TAKEN = {
    "find_and_point": ("Ok, làm liền nha!", "Được luôn!", "Rồi, để mình coi thử nha!", "Nghe rõ rồi nha!", "Dạ, mình coi liền!", "Ừ, để mình xem!", "Tuân lệnh!",
        "À, mình ngó thử nha!", "Được nè, chờ mình xíu!", "Hiểu rồi nha!", "Để đó cho mình!", "Để mình lo nha!", "Rõ rồi bạn ơi!", "Sẵn sàng luôn!"),
    "approach": ("Để mình coi đường trước nha!", "Nghe rõ rồi nha!", "Dạ, mình coi lối trước!", "Ừ, chờ mình chút nha!", "Hiểu rồi, mình coi đường đã!",
        "Cho mình ngó đường chút nha!", "Xem đường cái đã nha!", "Rõ rồi bạn ơi!", "À, mình dò đường chút nha!", "Được nè, chờ mình xíu!"),
    "look": ("Ừ, mình nhìn liền nha!", "Rồi, để mình xem!", "Để mình nhìn thử nha!", "Chờ mình coi chút nha!", "À, mình nhìn kỹ nha!", "Ok, mình ngó cái nha!",
        "Cho mình nhìn kỹ chút!", "Xíu nha, mình coi liền!", "Dạ, để mình coi cho rõ!", "Mình nhìn rồi trả lời nha!", "Khoan, nhìn cho chắc đã!",
        "Để mình căng mắt coi nha!"),
    "turn": ("Ok, mình quay nè!", "Quay liền nha!", "Có ngay!", "Dạ, quay đây!", "Được luôn nha bạn!", "Mình xoay người chút nha!", "Để mình đổi hướng nha!",
        "Rồi, mình xoay nè!", "Rõ hướng rồi nha!", "Theo ý bạn liền!", "Dễ thôi, xoay nè!", "Nghe lời bạn nè!"),
    "walk": ("Ok, mình đi nha!", "Rồi, mình đi từ từ nè!", "Dạ, mình đi đây!", "Có ngay, mình bước đây!", "Xuất phát nha!", "Mình bước từng bước nha!",
        "Một đoạn ngắn thôi nha!", "Vậy mình bước nha!", "Cảm ơn bạn, mình đi nha!", "Coi mình bước nè!", "Thong thả mình đi nha!",
        "Được rồi, mình đi nè!"),
    "circle": ("Ok, mình quay một vòng nè!", "Rồi, coi mình xoay nha!", "Dạ, mình bắt đầu quay đây!", "Có ngay, một vòng nha!", "Coi mình quay nè!",
        "Ok, xoay một vòng liền nha!", "Rồi, quay tròn cho bạn coi!",
        "Vậy mình xoay từ từ nha!", "Cảm ơn bạn, mình quay nha!", "Được rồi, xoay vòng nè!")}
HURRY = ("Ok, mình làm liền nè!", "Rồi, mình làm luôn nha!", "Dạ, làm ngay đây!")  # the order that waited for a gesture begins now


# ---------------------------------------------------------------- it still searches
class Search(NamedTuple):
    front: tuple
    around: tuple
    more: tuple
    long: tuple


# Said while it has to search on, in this order: the first one fits what the robot does just then, the second says that nothing was found
# yet, the later ones that it takes long. None of them may claim that something was seen or done, or that it is nearly over.
SEARCHING = Search(
    front=("Để mình nhìn kỹ hơn một chút nha.", "Chỗ này mình coi kỹ chút nha.", "Khoan nha, mình nhìn thêm cho chắc.", "Đợi mình xíu, mình đang ngó kỹ nè.",
        "Cho mình thêm chút xíu để coi kỹ nha."),
    around=("Để mình quay qua mấy phía coi thử nha.", "Mình ngó sang hướng khác thử nha.", "Chờ mình nhìn qua mấy phía nha.",
        "Đổi góc nhìn chút, mình coi tiếp nha.", "Để mình nhìn quanh một chút nha.", "Đợi xíu, mình tìm quanh đây nha.",
        "Mình xoay qua chỗ khác tìm thử nha."),
    more=("Chưa thấy, mình tìm tiếp nha.", "Mình coi một lúc rồi mà chưa thấy.", "Chưa ra nữa, để mình ngó thêm nha.", "Hơi khó tìm à nha, mình coi tiếp nè.",
        "Đợi mình tí nha, mình chưa tìm xong.", "Mình vẫn đang tìm, bạn chờ mình chút nha.", "Ủa, chưa thấy ta, để mình ngó tiếp nha.",
        "Từ từ nha, mình còn đang kiếm nè."),
    long=("Lâu hơn mình tưởng, bạn thông cảm nha.", "Cảm ơn bạn đã chờ, mình còn đang tìm nha.", "Kiếm nãy giờ chưa ra, mà mình chưa chịu thua đâu.",
        "Ca này khó à nha, để mình tìm thêm.", "Nãy giờ mình vẫn chưa thấy, để tìm thêm nha.", "Để bạn đợi lâu quá, mình vẫn đang tìm nè.",
        "Tìm hơi lâu rồi, bạn kiên nhẫn với mình nha.", "Khó thiệt chứ, mình vẫn đang ráng tìm nè."))

# ---------------------------------------------------------------- it thinks about an answer
# Said while a model works on the answer. True whatever comes then: no question, no claim to know it. "talk" also follows a sad question,
# so nothing there is merry or praises it.
THINKING = {
    "maths": ("Ừm, để mình nghĩ xíu nha.", "Bài này hay đó, chờ mình nhẩm chút.", "À, câu này thú vị à nha.", "Để mình tính cẩn thận nha.",
        "Khoan nha, mình đang nhẩm nè.", "Cho mình nhẩm xíu nha bạn.", "Ừm, mình tính từ từ nha.", "Bài này phải nghĩ kỹ à nha.",
        "Ồ, toán nè, để mình tính.", "Đợi mình tính cho chắc nha.", "Hừm, mình tính từng bước nha.", "Rồi, mình bắt đầu nhẩm nè."),
    "talk": ("Ừm, để mình nghĩ chút nha.", "À, chờ mình xíu nha.", "Ừm, mình nghĩ một chút nè.", "Để mình ngẫm chút nha.",
        "Khoan, cho mình nghĩ đã nha.", "Ừ, bạn đợi mình xíu nha.", "Ừm, đợi mình một chút thôi nha.", "À, cho mình suy nghĩ chút nha.",
        "Mình nghe rồi, chờ mình xíu nha.", "Ừ, mình nghe nè, đợi chút nha.", "Để mình nghĩ cho kỹ nha.", "Dạ, để mình nghĩ xíu ha."),
    "long": ("Mình vẫn đang nghĩ, đợi xíu nha.", "Cho mình thêm chút xíu nữa nha.", "Mình nghĩ thêm chút nữa nha.", "Bạn đợi mình thêm xíu nha.",
        "Ừm, mình còn đang nghĩ nè.", "Mình chưa nghĩ xong, chờ mình nha.")}

# ---------------------------------------------------------------- the end of a search
FOUND = {
    # Where it is not known how far away the thing is. It may be a person, so no "nó", and it may be beside the robot.
    "found": (
        "Mình thấy rồi, bạn nhìn theo tay mình nha.",
        "Thấy rồi, mình chỉ cho bạn nè.",
        "Bạn nhìn theo tay mình là thấy nè.",
        "À, mình thấy rồi, ở hướng này nha.",
        "Đó, chỗ mình đang chỉ đó bạn.",
    ),
    "found_near": (
        "Đây nè, ngay trước mặt mình luôn.",
        "Thấy rồi, ngay gần mình nè.",
        "Bạn nhìn chỗ mình chỉ nè, ở gần thôi.",
        "Bạn ơi, mình thấy ở gần đây nè.",
        "Đây nè bạn, gần xíu hà.",
    ),
    "found_far": (
        "Mình thấy rồi, ở đằng kia nè.",
        "Thấy rồi, ngay đằng kia bạn ơi.",
        "Bạn nhìn đằng kia kìa, mình thấy rồi.",
        "Đó, ở đằng kia đó bạn.",
        "Bạn nhìn theo tay mình, ở đằng kia nè.",
    ),
    "arrived": (
        "Tới nơi rồi nè, ở ngay đây nè.",
        "Mình tới rồi nha, chỗ này nè.",
        "Tới rồi bạn ơi, ngay đây luôn.",
        "Đây nè, mình tới nơi rồi.",
        "Xong, mình tới nơi rồi, đây nè.",
        "Tới nơi rồi, ngay trước mặt mình nè.",
    ),
    "arrived_again": (  # it was lost on the way and found again
        "Mình tìm lại được rồi, ở đây nè.",
        "Thấy lại rồi, mình tới nơi rồi nè.",
    ),
    "not_found_in_observed_views": (
        "Mình chưa thấy. Bạn chỉ giúp mình hướng nào nhé?",
        "Mình chưa thấy ở những chỗ vừa nhìn. Bạn nhớ nó ở phía nào không?",
        "Mình tìm quanh đây chưa thấy. Bạn gợi ý chỗ để giúp mình nhé?",
    ),
}
TURNING = "Thấy rồi, để mình quay lại nhé."  # said when the body starts to turn to it
# The sentence before said that the thing is there, and then the arm did not follow.
NOT_POINTED = ("Ơ, mà mình chỉ tay chưa được.",
               "Ui, mà mình chưa chỉ được rồi.",
               "À, mà tay mình chưa chỉ được nha.",
               "Tiếc ghê, mình chưa chỉ tay được.",
               "Mà khoan, mình chưa chỉ tay được.")

# ---------------------------------------------------------------- to stop, to lower the arm
# Said to "dừng" and "hạ tay xuống" while the robot begins to do it: none of them says that it is done.
STOPPING = ("Ừ, mình dừng nha.", "Rồi, mình dừng liền.", "Dạ, mình ngừng ngay.", "Ok, mình dừng đây.", "Mình ngừng liền nha.")
LOWERING = ("Ừ, mình hạ tay đây.", "Rồi, mình bỏ tay xuống nha.", "Ok, mình hạ tay liền.")
# Only when the task is over.
STOPPED = ("Mình dừng rồi nhé.", "Xong, mình dừng rồi nè.", "Mình ngừng lại rồi nha.", "Rồi nha, mình dừng hẳn rồi.", "Ok, mình đã dừng rồi đó.")
IDLE, ARM_DOWN = ("Mình đang đứng yên nè.",), ("Tay mình để xuống sẵn rồi nè.",)
NOT_STOPPED = "Mình gặp xíu vấn đề, chưa chắc đã dừng hẳn, bạn nói dừng lần nữa giúp mình nhé."  # true, and it does not name the hand controller
NOT_LOWERED = "Mình gặp xíu vấn đề, tay chưa chắc đã dừng, bạn nói dừng lần nữa giúp mình nhé."

# ---------------------------------------------------------------- gestures
WITH_GESTURE = {
    "wave": (
        "Chào cả nhà nha!",
        "Xin chào bạn, vui quá trời luôn!",
        "Chào bạn nhé, hôm nay mình chơi vui nha!",
    ),
    "heart": (
        "Tặng bạn một trái tim nè!",
        "Thả tim cho bạn thật to nha!",
        "Một trái tim xinh gửi tới bạn nè!",
    ),
    "handshake": (
        "Rất vui được gặp bạn nha!",
        "Bắt tay làm quen nào, vui quá!",
        "Chào bạn mới nhé, mình rất vui được gặp bạn!",
    ),
    "cool_pose": (
        "Chụp tấm hình nha!",
        "Một hai ba, cười tươi nào!",
        "Tạo dáng xong rồi, chụp nhanh kẻo hết ngầu nha!",
    ),
    "determined": (
        "Cố lên nào!",
        "Quyết tâm hết mình nha bạn!",
        "Mình làm được mà, cố lên nhé!",
    ),
    "give_gift": (
        "Một món quà dành cho bạn nè!",
        "Tặng bạn món quà nhỏ, mong bạn thích nha!",
        "Mình gửi quà cho bạn nè, vui nhé!",
    ),
}
PROMISED_GESTURE = {  # a gesture that was promised begins
    "wave": "Chào cả nhà nha!", "heart": "Tặng bạn một trái tim nè!", "handshake": "Rất vui được gặp bạn nha!",
    "cool_pose": "Tới lượt tạo dáng ngầu nè!", "determined": "Cố lên nào!", "give_gift": "Một món quà dành cho bạn nè!"}
INSTEAD = {"wave": "Chào bạn nha, mình vui lắm!", "heart": "Mình cũng quý bạn lắm nha!"}  # when the arm cannot move now
NO_GESTURE = "Mình chưa làm động tác đó được, bạn đợi mình xíu rồi thử lại nha."

# ---------------------------------------------------------------- something went wrong, or was not understood
# For anything that the person can only answer by saying the order again. The user, 2026-12-24: no word about the hand controller or about
# who has the control right, and not always the same sentence. The cause is in the log and in `reason` of the task. Not for what the person
# needs to know: object not found, something in the way, no body state, a stop that is not confirmed.
TROUBLE = (
    "Mình đang gặp một xíu vấn đề, bạn nói lại giúp mình nhé.",
    "Ơ, mình vướng một chút rồi, bạn nói lại nha.",
    "Mình vừa bị khựng một tí, bạn nhắc lại giúp mình nhé.",
    "Hình như có chút trục trặc, bạn nhắc lại giúp mình với.",
    "Mình chưa làm xong được, bạn nói lại lần nữa nhé.",
    "Ui, mình lỡ nhịp mất rồi, bạn nói lại giúp mình nha.",
    "Lần này chưa được rồi, bạn nói lại nha.",
    "Xin lỗi bạn, mình làm chưa được, nhắc lại giúp mình nha.",
    "Cho mình thử lại nha, bạn nói lại một lần nữa đi.",
    "Mình làm chưa tới, bạn nhắc lại giùm mình nha.",
    "Việc vừa rồi mình làm chưa xong, nói lại giúp mình nha.",
    "Bạn nói lại giùm mình nha, nãy mình làm chưa được.")
# When the external microphone is not there, or was without any sound for a minute (input.py). The second one has to be true for a quiet
# room as well: this microphone sends no sound at all while nobody speaks.
DEAF = {
    "missing": "Mình chưa thấy micro đâu, bạn cắm lại giúp mình nha.",
    "silent": "Nãy giờ mình không nghe thấy gì, bạn xem micro còn bật không nha.",
}
# Instead of a model's sentence that is not true, see deeds.py.
LAP = ("Chạy vòng quanh thì mình chưa làm được, bạn chỉ mình đi tới một món đồ nha.",
       "Mình chưa đi thành vòng được đâu, còn đi tới cái ghế hay cái bàn thì mình đi được nè.",
       "Vòng quanh thì mình chịu, bạn nói tên món đồ là mình đi tới đó liền.")
NOT_DONE = ("Cái đó mình chưa làm đâu, bạn nói lại giúp mình một lần nha.", "Nãy giờ mình chưa làm gì hết, bạn nói lại việc đó giúp mình nha.",
            "Mình chưa làm được việc đó, bạn nói lại rõ hơn giúp mình nha.", "Khoan, mình vẫn chưa làm mà, bạn nói lại giúp mình nha.")
STILL = ("Mình còn đang làm nè, xong mình báo liền nha.", "Chưa xong đâu, bạn chờ mình chút nha.", "Mình vẫn đang làm dở, đợi mình xíu nha.")
REPEATED = ("Hình như mình chưa hiểu ý bạn, bạn nói cách khác giúp mình nha.", "Mình nói vậy chắc chưa đúng ý bạn, bạn nói rõ thêm chút nha.",
            "Mình nghe chưa ra ý bạn rồi, bạn thử nói ngắn gọn hơn nha.")
CAN = ("Mình đi được mà, bạn cứ nói tên món đồ, như cái ghế, là mình đi tới đó.", "Được chứ, mình biết đi tới đồ vật, tìm đồ rồi chỉ tay cho bạn nè.",
       "Mình đi được, quay được, chỉ tay được luôn, bạn thử bảo mình đi tới cái ghế xem.")
WHICH_SIDE = ("Mình chưa nghe rõ, bạn muốn mình quay sang bên nào?", "Bạn nói giúp mình một hướng nha, trái, phải, ra sau hay nhìn thẳng?",
              "Mình vẫn chưa rõ hướng, bạn chỉ cần nói quay trái hoặc quay phải nha.")  # asked in this order

# ---------------------------------------------------------------- somebody or something stands in the way, see way_lines.py
WAY_PERSON = (
    "Bạn ơi, cho mình đi nhờ chút nha.",
    "Nhường đường cho mình một chút nha bạn ơi.",
    "Bạn nhích qua một bên giúp mình nha.",
    "Mình dừng lại chờ bạn nè, bạn qua một bên giúp mình nhé.",
    "Phiền bạn né qua một chút cho mình đi nha.",
    "Cho mình qua chút nha bạn.",
    "Ơ, bạn đứng ngay lối mình đi rồi, né giúp mình xíu nha.",
    "Xin lỗi bạn, mình cần đi qua chỗ này một chút.",
    "Mình chưa qua được, bạn xích qua giúp mình xíu nha.",
    "Dạ, bạn cho mình xin lối đi nha.")
WAY_PERSON_AGAIN = (
    "Lại có người phía trước rồi, nhường mình chút nha.",
    "Vẫn chưa qua được nè, bạn nhích qua chút cho mình với nha.",
    "Bạn né chút cho mình qua với nha.")
WAY_THING = (
    "Có đồ chắn lối, bạn dời qua bên giúp mình nha.",
    "Chỗ này vướng đồ, bạn dọn giúp mình chút nha.",
    "Ơ, trước mặt mình có gì chắn lối, bạn coi giúp mình nha.",
    "Bạn ơi, dời giúp mình món đồ phía trước nha.",
    "Mình dừng lại vì phía trước có đồ, bạn giúp mình nha.",
    "Đường bị chắn rồi, bạn dọn lối giúp mình với.",
    "Khoan, có vật gì ngay lối đi, bạn dời giúp mình nhé.",
    "Kẹt đường rồi bạn ơi, dẹp giúp mình chút nha.",
    "Mình chưa qua được, bạn mở lối giúp mình nha.",
    "Nhờ bạn dẹp đồ phía trước giúp mình xíu nha.")
WAY_THING_AGAIN = (
    "Lại vướng đồ rồi, bạn dời giùm cho mình đi qua nha.",
    "Có đồ chắn nữa rồi, bạn coi giúp mình nha.",
    "Vẫn còn đồ chắn trước mặt nè, bạn dẹp giúp mình nha.")
WAY_NAMED = (
    "Có {it} chắn đường rồi, bạn dời ra giúp mình nhé.",
    "Ơ, {it} ở ngay lối mình đi, bạn lấy ra giúp mình nha.",
    "Mình bị vướng {it} rồi, bạn dẹp qua một bên giúp mình với.",
    "Phía trước có {it}, bạn dịch ra một chút cho mình qua nhé.")
WAY_FIXED = (   # nobody carries a cabinet away for a robot
    "Phía trước vướng {it} nên mình dừng ở đây nha, mình chưa biết đi vòng.",
    "Mình tới trước {it} rồi, không đi thẳng tới được nữa bạn ơi.")
# "podium" and "bench" were a desk, but also a black mat: no name, and nobody is asked to carry it away.
WAY_UNSURE = (
    "Phía trước vướng đồ nên mình dừng ở đây nha, mình chưa biết đi vòng.",
    "Lối trước mặt bị chắn rồi, mình chưa đi vòng được bạn ơi.")
# Arrived in front of the desk that carries the object. The rest of the sentence shows it: "nó đây nè."
AT_FURNITURE = (
    "Tới nơi rồi nè, vướng {it} nên mình đứng đây thôi nha, ",
    "Mình tới trước {it} rồi nè, ",
    "Mình dừng trước {it} cho khỏi đụng nha, ")
# A gesture that the arms have no room for. The robot does not step back by itself: nothing looks behind it.
ROOM_PERSON = (
    "Bạn đứng gần quá, lùi lại chút xíu cho mình vung tay nha.",
    "Khoan, mình sợ quơ tay trúng bạn, bạn đứng xa ra một chút nhé.",
    "Cho mình xin chút chỗ nha, bạn đứng sát tay mình quá.")
ROOM_THING = (
    "Trước mặt mình vướng đồ, bạn chừa cho mình chút chỗ rồi mình làm nha.",
    "Chỗ này chật quá, mình sợ quơ tay trúng đồ, bạn cho mình thêm chút chỗ nhé.",
    "Mình đứng sát đồ quá nên chưa vung tay được, bạn giúp mình có thêm chỗ nha.")
ROOM_NAMED = (
    "Mình đứng gần {it} quá, vung tay là đụng mất, bạn cho mình thêm chút chỗ nha.",
    "Có {it} ngay trước tay mình rồi, bạn chừa cho mình chút chỗ nhé.",
    "Vướng {it} nên mình chưa vung tay được, bạn giúp mình có thêm chỗ nha.")

# ---------------------------------------------------------------- a full circle, see circle_lines.py
CIRCLE_DONE = ("Xong một vòng rồi nè!", "Tròn một vòng luôn rồi nha!", "Mình quay đủ một vòng rồi nè.", "Hết một vòng rồi, mình về chỗ cũ nè!",
        "Một vòng trọn vẹn rồi nha bạn!")
CIRCLE_STOPPED = ("Mình dừng rồi, chưa quay hết vòng.", "Rồi, mình đứng lại, vòng này chưa xong nha.")
CIRCLE_PART = ("Mình quay được khoảng {part} rồi phải dừng lại, chưa đủ vòng nha.", "Mới được chừng {part} thì mình dừng rồi, vòng này chưa trọn nha.")
CIRCLE_DRIFTED = ("Mình bị lệch khỏi chỗ đứng nên dừng lại rồi, chưa quay hết vòng nha.", "Chân mình trôi khỏi chỗ cũ, nên mình dừng giữa vòng cho an toàn nha.")
# Also while nothing on the robot looks for near things: it can turn a circle, only not now.
CIRCLE_NOT_BEGUN = ("Mình chưa quay được, nên mình đứng yên nha.", "Mình chưa xoay được vòng nào, vẫn đứng yên đây nha.")
CIRCLE_NO_ROOM = ("Có đồ sát mình quá, mình chưa quay một vòng được nha.", "Gần mình đang có vật chắn, bạn dời ra giúp rồi mình quay nha.")

# ---------------------------------------------------------------- it stopped before it arrived, see far_lines.py
FAR_LEFT = (
    "Mình tới gần hơn rồi, mà còn chừng {left} mét nữa mới tới nơi. Bạn bảo mình đi tiếp nha.",
    "Xa ghê, còn khoảng {left} mét nữa lận. Bạn muốn mình đi tiếp không?",
    "Mình dừng ở đây chút nha, từ đây tới đó còn khoảng {left} mét nữa.",
    "Chưa tới đâu bạn ơi, còn chừng {left} mét nữa. Cần thì bạn kêu mình đi tiếp nhé.")
FAR_NEAR = (
    "Gần tới rồi, còn một chút nữa thôi. Bạn bảo mình đi tiếp nha.",
    "Mình dừng hơi sớm, còn một đoạn ngắn nữa mới tới nơi.",
    "Còn chút xíu nữa là tới, bạn kêu mình đi tiếp nhé.")
FAR_UNKNOWN = (
    "Mình đi được một đoạn rồi mà chưa tới nơi. Bạn bảo mình đi tiếp nha.",
    "Chỗ đó hơi xa, mình chưa tới được. Bạn kêu mình đi tiếp nhé.",
    "Mình dừng ở đây chút nha, vẫn chưa tới nơi đâu.")


def _flat(*groups) -> tuple[str, ...]:
    return tuple(dict.fromkeys(line for group in groups for line in ((group,) if isinstance(group, str) else group)))


# Their sound is made in advance, in this order. The others hold a name or a number, or are rare.
PREPARED = _flat(
    *TAKEN.values(), *SEARCHING, STOPPED, *(FOUND[status] for status in ("found", "found_near", "found_far", "arrived", "arrived_again")), TURNING,
    WAY_PERSON, WAY_PERSON_AGAIN, WAY_THING, WAY_THING_AGAIN, ROOM_PERSON, ROOM_THING, PROMISED_GESTURE.values(), TROUBLE, NOT_POINTED,
    DEAF.values(), STOPPING, LOWERING, IDLE, ARM_DOWN, LAP, NOT_DONE, STILL, REPEATED, CAN, HURRY, WHICH_SIDE, NO_GESTURE, INSTEAD.values(),
    *WITH_GESTURE.values(), *THINKING.values())

# ---------------------------------------------------------------- which one of them
NOT_AGAIN = 6  # of a large group: this many others come before a sentence is said again
_KEYS = 64
_used: OrderedDict[str, None] = OrderedDict()  # what was said, the last one at the end; at most every sentence there is
_by_key: OrderedDict[tuple, str] = OrderedDict()
_lock = threading.RLock()  # the assistant service answers in threads


def choose(lines) -> str:
    """One of them, not one that was used lately. It is only remembered by note(), because a sentence may still be refused."""
    lines = tuple(dict.fromkeys(lines))  # the same sentence twice is one, or all of them could be kept back
    fewest = min(2, len(lines) - 1)  # to keep back in a small group
    with _lock:
        lately = [line for line in reversed(_used) if line in lines][:min(NOT_AGAIN, max(len(lines) - 2, fewest))]
        return random.choice([line for line in lines if line not in lately])


def note(line: str) -> None:
    """This one was said."""
    with _lock:
        _used[line] = None
        _used.move_to_end(line)


def pick(lines, key: tuple | None = None) -> str:
    """One that is said for sure. The same `key` gets the same sentence again, for two places that report one thing."""
    with _lock:
        if key is not None and _by_key.get(key) in lines:
            return _by_key[key]
        line = choose(lines)
        note(line)
        if key is not None:
            _by_key[key] = line
            while len(_by_key) > _KEYS:
                _by_key.popitem(last=False)
        return line


def again(line: str) -> str:
    """A sentence of TROUBLE that another process has picked: another one when this process said the same one just before."""
    with _lock:
        if next((said for said in reversed(_used) if said in TROUBLE), None) == line:
            return pick(TROUBLE)
        note(line)
        return line
