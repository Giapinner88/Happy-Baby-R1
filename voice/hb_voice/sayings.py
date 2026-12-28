"""Every fixed sentence that the robot says of its own, by situation, and the one picker for them.

An answer to a question is not here, only who the robot is and what it can do: the rest is KB002, a tale or a model. The voice, the assistant service and the simulation all read this
file, so it needs the standard library only and knows nothing of either. Each process has its own memory of what was said.

The sound of PREPARED is made once and kept under the exact words (own_lines.py): another word here is paid for again. Each of them has
its counterpart in voice/config/lines/nghe_an.json, so a new sentence goes there, too, under "new".

The robot sounds like a person. No sentence mentions a model, a system, data, a network or whom it asks (the user, 2026-12-25).
"""

from __future__ import annotations

import random
import re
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
    front=("Để mình nhìn kỹ hơn một chút nha.", "Mắt mình đang nhìn kỹ phía trước thêm một chút.", "Khoan nha, mình nhìn thêm cho chắc.", "Đợi mình xíu, mình đang ngó kỹ nè.",
        "Cho mình thêm chút xíu để coi kỹ nha."),
    around=("Để mình quay qua mấy phía coi thử nha.", "Mình ngó sang hướng khác thử nha.", "Chờ mình nhìn qua mấy phía nha.",
        "Đổi hướng xem mắt mình có dễ thấy hơn không.", "Để mình nhìn quanh một chút nha.", "Đợi xíu, mình tìm quanh đây nha.",
        "Mình xoay qua chỗ khác tìm thử nha."),
    more=("Chưa thấy, mình tìm tiếp nha.", "Mình coi một lúc rồi mà chưa thấy.", "Chưa ra nữa, để mình ngó thêm nha.", "Vẫn chưa thấy đâu, để mình xem tiếp.",
        "Đợi mình tí nha, mình chưa tìm xong.", "Mình vẫn đang tìm, bạn chờ mình chút nha.", "Ủa, chưa thấy ta, để mình ngó tiếp nha.",
        "Từ từ nha, mình còn đang kiếm nè."),
    long=("Lâu hơn mình tưởng, bạn thông cảm nha.", "Cảm ơn bạn đã chờ, mình còn đang tìm nha.", "Kiếm nãy giờ chưa ra, mà mình chưa chịu thua đâu.",
        "Lượt này hơi lâu, mắt mình vẫn đang ráng tìm tiếp.", "Nãy giờ mình vẫn chưa thấy, để tìm thêm nha.", "Để bạn đợi lâu quá, mình vẫn đang tìm nè.",
        "Tìm hơi lâu rồi, bạn kiên nhẫn với mình nha.", "Khó thiệt chứ, mình vẫn đang ráng tìm nè."))

# ---------------------------------------------------------------- it thinks about an answer
# Said while a model works on the answer. True whatever comes then: no question, no claim to know it. "talk" also follows a sad question,
# so nothing there is merry or praises it.
THINKING = {
    "maths": ("Ừm, để mình nghĩ xíu nha.", "Để mình nhẩm phép này.", "Mình tính từng phần một.", "Để mình tính cẩn thận nha.",
        "Chờ mình nhẩm một chút.", "Mình xem kỹ phép tính này chút.", "Ừm, mình tính từ từ nha.", "Phép này mình tính kỹ một chút.",
        "Ồ, toán nè, để mình tính.", "Đợi mình tính cho chắc nha.", "Hừm, mình tính từng bước nha.", "Để mình nhẩm lại cho chắc."),
    "talk": ("Ừm, để mình nghĩ một chút.", "À, chờ mình xíu nha.", "Mình đang nghĩ cách trả lời.", "Để mình ngẫm chút nha.",
        "Cho mình một chút để suy nghĩ.", "Mình nghĩ kỹ một chút đã.", "Bạn đợi mình một chút nhé.", "À, cho mình suy nghĩ chút nha.",
        "Mình đang suy nghĩ về câu vừa rồi.", "Chờ mình nghĩ thêm một chút.", "Để mình nghĩ cho kỹ nha.", "Dạ, để mình nghĩ xíu ha."),
    "long": ("Mình vẫn đang suy nghĩ.", "Cho mình thêm chút xíu nữa nha.", "Mình nghĩ thêm chút nữa nha.", "Cảm ơn bạn đã đợi.",
        "Ừm, mình còn đang nghĩ nè.", "Mình cần thêm chút thời gian để nghĩ.")}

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
# The arm met something on its way: it goes back, so none of them says what it met or that the arm is down already. Rare, so not in PREPARED.
ARM_STUCK = ("Ui, tay mình vướng rồi, mình không chỉ nữa nha.",
             "Ơ, tay mình chạm phải cái gì rồi, mình thu tay lại nha.",
             "Vướng tay rồi, thôi mình không chỉ nữa nha.",
             "Khoan, tay mình bị vướng, để mình rút tay về nha.",
             "À, có gì cản tay mình rồi, mình hạ tay xuống nha.",
             "Chỗ này hơi chật, tay mình vướng nên mình thôi chỉ nha.",
             "Tay mình mắc rồi bạn ơi, mình không chỉ tiếp đâu.",
             "Úi, đụng tay rồi, mình dừng chỉ cho an toàn nha.",
             "Mình đưa tay không tới được, vướng mất rồi, mình thu về nha.",
             "Ấy, tay mình bị chặn rồi, mình không cố chỉ nữa nha.",
             "Tiếc ghê, tay mình vướng nên chưa chỉ được, mình bỏ tay xuống nha.",
             "Hình như tay mình kẹt rồi, bạn đợi mình thu tay lại nha.")

# ---------------------------------------------------------------- to stop, to lower the arm
# Said to "dừng" and "hạ tay xuống" while the robot begins to do it: none of them says that it is done.
STOPPING = ("Ừ, mình dừng nha.", "Rồi, mình dừng liền.", "Dạ, mình ngừng ngay.", "Ok, mình dừng đây.", "Mình ngừng liền nha.")
LOWERING = ("Ừ, mình hạ tay đây.", "Rồi, mình bỏ tay xuống nha.", "Ok, mình hạ tay liền.")
# Only when the task is over.
STOPPED = ("Mình dừng rồi nhé.", "Xong, mình dừng rồi nè.", "Mình ngừng lại rồi nha.", "Rồi nha, mình dừng hẳn rồi.", "Ok, mình đã dừng rồi đó.")
IDLE, ARM_DOWN = ("Mình đang đứng yên nè.",), ("Tay mình để xuống sẵn rồi nè.",)
NOT_STOPPED = "Mình gặp xíu vấn đề, chưa chắc đã dừng hẳn, bạn nói dừng lần nữa giúp mình nhé."  # true, and it does not name the hand controller
NOT_LOWERED = "Mình gặp xíu vấn đề, tay chưa chắc đã dừng, bạn nói dừng lần nữa giúp mình nhé."

# ---------------------------------------------------------------- who it is, greetings
# One sentence each, because the reader finds its sound sentence by sentence: introduce() puts two or three of them together.
# Only what config/prompt.txt says and the code can do. Nothing of an event here, that is only true while it runs. No shaking hands.
INTRO = {
    "who": ("Mình là Hạnh Phúc R1, robot của Magicwave nè.", "Mình là robot Hạnh Phúc R1, rất vui được gặp bạn.",
        "Mình là Hạnh Phúc R1, bạn robot thích trò chuyện nè.", "Hạnh Phúc R1 đây, mình là robot của Magicwave nha.",
        "Mình là robot Hạnh Phúc R1, đang nói chuyện với bạn nè."),
    "name": ("Mình tên là Hạnh Phúc R1 nè.", "Tên mình là Hạnh Phúc R1, bạn nhớ nha.", "Bạn cứ gọi mình là Hạnh Phúc R1 nha."),
    "robot": ("Mình là robot Hạnh Phúc R1, không phải người thật đâu.", "Mình là robot thiệt đó, tên là Hạnh Phúc R1 nha."),
    "owner": ("Mình là robot của Magicwave nè.", "Mình là Hạnh Phúc R1 của Magicwave nha."),
    "skills": ("Mình biết trò chuyện, kể chuyện và đố vui nè.", "Mình tìm được đồ vật rồi chỉ tay cho bạn xem nha.",
        "Mình đi tới được món đồ mà bạn gọi tên nè.", "Mình đếm được ngón tay và đọc được số bạn giơ lên.",
        "Mình biết làm toán, bạn đố mình thử nha.", "Mình biết vẫy tay, thả tim và tạo dáng chụp hình nè."),
    "invite": ("Bạn muốn thử cái nào trước nè?", "Bạn muốn mình làm gì thì cứ nói nha.", "Bạn thích gì thì nói mình nghe nha.")}
_PARTS = {"about": "who skills invite", "skills": "skills skills invite"}
# None of them says that it waves: the arm may be busy.
GREETING = {
    "hello": ("Chào bạn nha, mình vui lắm!", "Xin chào bạn, vui quá trời luôn!", "Chào bạn nhé, hôm nay mình chơi vui nha!",
        "Chào bạn nha, gặp bạn mình vui ghê!", "Chào bạn, hôm nay bạn vui không nè?", "Chào bạn, mình nghe bạn nói nè.",
        "Chào bạn nè, nói chuyện với mình nha!", "Chào bạn, bạn muốn chơi gì nào?", "Chào bạn, bạn muốn mình giúp gì nè?"),
    "several": ("Chào cả nhà nha!", "Chào mọi người, vui quá đi!", "Chào các bạn nha, đông vui ghê!", "Xin chào cả nhà, mình là Hạnh Phúc R1 nè!"),
    "child": ("Chào bạn nhỏ nha, mình vui lắm!", "Chào bạn nhỏ, bạn muốn nghe kể chuyện không?", "Chào bạn nhỏ nè, chơi với mình nha!")}
CHECK_IN = ("Mình nghe rõ bạn nè.", "Mình nghe rõ rồi, bạn nói đi nha!", "Mình ở đây nè, nghe rõ bạn lắm.", "Bạn cứ nói nha, mình nghe rõ lắm!")
GOODBYE = ("Tạm biệt bạn, hẹn gặp lại nha!", "Hẹn gặp lại bạn nha!", "Tạm biệt bạn, chúc bạn một ngày thật vui!",
    "Chào bạn nha, lúc nào rảnh ghé chơi với mình nữa nhé!")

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
        "Bạn chọn góc chụp đi, mình tạo dáng cho.",
        "Nào, chuẩn bị máy ảnh nhé!",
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
INSTEAD = {"heart": ("Mình cũng quý bạn lắm nha!",)}  # when the arm cannot move now; a greeting is the same without it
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
    "Mình đang chờ phía sau, bạn cho mình qua với.",
    "Xin lỗi bạn, mình cần đi qua chỗ này một chút.",
    "Mình chưa qua được, bạn xích qua giúp mình xíu nha.",
    "Dạ, bạn cho mình xin lối đi nha.")
WAY_PERSON_AGAIN = (
    "Lối phía trước vẫn chưa trống, bạn nhường mình chút nhé.",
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
    "Mình cần thêm chút khoảng trống để bước qua.",
    "Mình chưa qua được, bạn mở lối giúp mình nha.",
    "Nhờ bạn dẹp đồ phía trước giúp mình xíu nha.")
WAY_THING_AGAIN = (
    "Lối vẫn còn vướng nên mình đứng chờ ở đây nhé.",
    "Có đồ chắn nữa rồi, bạn coi giúp mình nha.",
    "Vẫn còn đồ chắn trước mặt nè, bạn dẹp giúp mình nha.")
WAY_NAMED = (
    "Có {it} chắn đường rồi, bạn dời ra giúp mình nhé.",
    "{it} ở ngay lối đi, bạn giúp mình chừa thêm chỗ nhé.",
    "Mình dừng trước {it}, nếu tiện bạn dời sang một bên giúp mình nha.",
    "Phía trước có {it}, bạn dịch ra một chút cho mình qua nhé.")
WAY_FIXED = (   # nobody carries a cabinet away for a robot
    "Mình dừng trước {it} vì lối này chưa đủ rộng cho chân mình đi qua.",
    "Mình tới sát {it} rồi, không bước thẳng tới được nữa bạn ơi.")
# "podium" and "bench" were a desk, but also a black mat: no name, and nobody is asked to carry it away.
WAY_UNSURE = (
    "Phía trước bị chắn nên mình dừng ở đây chờ lối trống nhé.",
    "Chỗ này chưa bước qua được, mình đứng đây chờ chút nha.")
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


# ---------------------------------------------------------------- people the robot knows again
# {name}: how the person is called, {you}: anh, chị, cô..., {me}: em or cháu. The question always says what the look is for: to know the face again.
# KNOWN says nothing about the last meeting: it is also for the first one, and for when the robot does not know how long ago it was.
KNOWN = {
    "elder": (
        "A, {name} đây rồi! {Me} chào {you} ạ, vui quá trời luôn!",
        "Ôi, {name}! {Me} chào {you} ạ, gặp {you} là {me} vui hết cỡ luôn!",
        "Dạ {me} chào {name} ạ! Có {you} tới là ở đây vui hẳn lên!",
        "Ơ kìa, {name}! {Me} chào {you} ạ, {me} nhận ra {you} liền luôn!",
        "{Me} chào {name} ạ! {You} tới là {me} phấn khởi ghê luôn!",
        "A, {name} nè! {Me} chào {you} ạ, {you} chơi với {me} nha!",
        "{Me} chào {name} ạ, hôm nay trông {you} tươi quá trời luôn!",
        "Dạ {name} ơi, {me} chào {you} ạ! Thấy {you} là {me} vui liền!",
        "Hay quá, {name} tới rồi! {Me} chào {you} ạ!",
        "{Me} chào {name} ạ! Gặp {you} mà {me} vui như được sạc đầy pin luôn!",
        "Ôi vui quá, {name} nè! {Me} chào {you}, {you} khỏe không ạ?",
        "{Me} chào {name} ạ! {You} ghé chơi là {me} thích nhất luôn!"),
    "friend": (
        "A, {name} đây rồi! Chào bạn nha, vui quá trời luôn!",
        "Ôi, {name}! Gặp bạn là mình vui hết cỡ luôn!",
        "Chào {name} nha! Có bạn tới là ở đây vui hẳn lên!",
        "Ơ kìa, {name}! Mình nhận ra bạn liền luôn, chào bạn nha!",
        "Chào {name}! Bạn tới là mình phấn khởi ghê luôn!",
        "A, {name} nè! Chào bạn, hôm nay mình chơi gì cho vui đây?",
        "Chào {name} nha, hôm nay trông bạn tươi quá trời luôn!",
        "{name} ơi, chào {name} nha! Thấy bạn là mình vui liền!",
        "Hay quá, {name} tới rồi! Chào bạn nha!",
        "Chào {name}! Gặp bạn mà mình vui như được sạc đầy pin luôn!",
        "{name} đó hả? Ôi vui quá, chào {name} nha!",
        "Chào {name}, bạn ghé chơi là mình thích nhất luôn!")}
TODAY_S, LONG_S = 12 * 3600, 24 * 3600  # since the robot last recognised them
KNOWN_AGAIN = {  # later on the same day, beside KNOWN
    "elder": (
        "A, lại gặp {name} rồi! {Me} chào {you} ạ, vui ghê luôn!",
        "{Me} chào {name} ạ! Lại được gặp {you}, {me} vui quá trời!",
        "A, {name} quay lại rồi! {Me} chào {you} ạ, mình chơi tiếp nha!",
        "Ơ, {name} quay lại với {me} rồi nè! {Me} chào {you} ạ, thích quá!"),
    "friend": (
        "A, lại gặp {name} rồi! Chào bạn nha, vui ghê luôn!",
        "Chào {name}! Lại được gặp bạn, mình vui quá trời!",
        "A, {name} quay lại rồi nè! Chào {name}, mình chơi tiếp nha!",
        "Ơ, {name} quay lại với mình rồi nè! Thích quá, chào bạn nha!")}
KNOWN_TODAY = {  # after TODAY_S
    "elder": (
        "A, hôm nay lại được gặp {name}! {Me} chào {you} ạ, vui quá trời!",
        "{Me} chào {name} ạ, hôm nay lại gặp {you}, {me} vui hết cỡ luôn!",
        "Dạ {me} chào {name}! Hôm nay {you} lại ghé chơi với {me}, thích quá ạ!",
        "Ơ kìa, {name}! {Me} chào {you}, hôm nay lại gặp {you} rồi, vui ghê!",
        "Ôi, {name}! {Me} chào {you} ạ, hôm nay {you} lại tới, {me} mừng quá!",
        "Hay quá, hôm nay {name} lại tới! {Me} chào {you} ạ!"),
    "friend": (
        "A, hôm nay lại được gặp {name}! Chào bạn nha, vui quá trời!",
        "Chào {name}, hôm nay lại gặp bạn, mình vui hết cỡ luôn!",
        "{name} ơi, hôm nay bạn lại ghé chơi với mình, thích quá!",
        "Ơ kìa, {name}! Hôm nay mình lại gặp nhau rồi, vui ghê!",
        "Ôi, {name}! Hôm nay bạn lại tới, mình mừng quá!",
        "Hay quá, hôm nay {name} lại tới! Chào bạn nha!")}
KNOWN_LONG = {  # after LONG_S
    "elder": (
        "Ôi, {name}! Lâu quá mới gặp, {me} chào {you} ạ, mừng quá trời luôn!",
        "A, {name} đây rồi! {Me} chào {you} ạ, lâu ngày quá, {me} nhớ {you} ghê!",
        "Ơ kìa, {name}! Lâu lắm rồi mới gặp, {me} chào {you} ạ, vui quá!",
        "{Me} chào {name} ạ! Lâu ngày gặp lại {you}, {me} vui hết cỡ luôn!",
        "Hay quá, {name} tới rồi! Lâu quá không gặp, {you} khỏe không ạ?",
        "Lâu ngày quá {name} ơi! {Me} chào {you}, dạo này {you} có gì vui không ạ?",
        "Dạ {me} chào {name}! Lâu rồi {you} mới ghé, {me} mừng ghê luôn!",
        "Ôi vui quá, {name} nè! Lâu ngày không gặp mà {me} vẫn nhớ {you} đó!"),
    "friend": (
        "Ôi, {name}! Lâu quá mới gặp, mình mừng quá trời luôn!",
        "A, {name} đây rồi! Lâu ngày quá, mình nhớ bạn ghê!",
        "Ơ kìa, {name}! Lâu lắm rồi mới gặp, chào bạn nha, vui quá!",
        "Chào {name}! Lâu ngày gặp lại bạn, mình vui hết cỡ luôn!",
        "Hay quá, {name} tới rồi! Lâu quá không gặp, bạn khỏe không?",
        "Lâu ngày quá {name} ơi! Dạo này bạn có gì vui kể mình nghe nha?",
        "Chào {name}! Lâu rồi bạn mới ghé, mình mừng ghê luôn!",
        "Ôi vui quá, {name} nè! Lâu ngày không gặp mà mình vẫn nhớ bạn đó!")}
NAMED = {  # the name was only told in this talk: nothing about knowing the face
    "elder": (
        "Dạ {me} chào {name} ạ! Nói chuyện với {you} vui quá trời luôn!",
        "A, {name}! {Me} chào {you} ạ, {you} chơi với {me} nha!",
        "{Me} chào {name} ạ! {You} muốn chơi gì cho vui nè?",
        "Dạ {name} ơi, {me} chào {you} ạ, {me} vui ghê luôn!"),
    "friend": (
        "Chào {name} nha! Nói chuyện với bạn vui quá trời luôn!",
        "A, {name}! Chào bạn nha, chơi với mình nhé!",
        "Chào {name}! Bạn muốn chơi gì cho vui nè?",
        "{name} ơi, chào {name} nha, mình vui ghê luôn!")}
KNOWN_SHORT = {  # before the answer to a question that came with the greeting
    "elder": (
        "A, {me} chào {name} ạ, vui quá!",
        "Ôi, {me} chào {name} ạ!",
        "Dạ {me} chào {name}, gặp {you} vui ghê!"),
    "friend": (
        "A, chào {name} nha, vui quá!",
        "Ôi, {name}! Chào bạn nha!",
        "Chào {name}, gặp bạn vui ghê!")}
# To "bạn có nhận ra mình không?", as one says it to a friend: never "mình nhận ra {name}", the user found that stiff (2026-12-28).
YES_KNOWN = (
    "Ui giời, {name} chứ ai!",
    "Ơ, {name} chứ ai vào đây nữa!",
    "Trời ơi, {name} chứ còn ai nữa!",
    "Ôi, {name} đây mà, sao mà quên được!",
    "Nhìn cái biết liền, {name} nè!",
    "Dễ ợt, {name} chứ ai!",
    "Úi, {name} mà! Quên ai chứ quên {name} sao được!",
    "A, {name} nè, nhìn thoáng cái là biết liền!",
    "Câu này dễ quá, {name} chứ ai!",
    "Có chứ, {name} đây mà!",
    "Á à, {name} định đố mình hả? Biết liền luôn!",
    "Ui, {name} chứ ai, lẫn đi đâu được!",
    "Ủa, {name} mà cũng phải hỏi hả? Nhớ kỹ lắm luôn!",
    "Hì hì, {name} chứ ai, đố câu khó hơn đi!")
NOT_KNOWN = (
    "Mình nhìn chưa chắc lắm nên không dám đoán đâu. Bạn tên gì nè?", "Ơ, mình chưa nhận ra bạn. Bạn cho mình biết tên nha?", "Mình chưa nhớ ra, bạn tên là gì nhỉ?",
    "Mình thấy chưa rõ lắm, bạn nói tên cho mình biết nha?", "Ui, mình chịu rồi, chưa nhận ra bạn. Bạn tên gì vậy?")
FACE_ASK = (
    "Bạn tên là {name} nhỉ? Cho mình nhìn rõ mặt bạn một xíu, để lần sau gặp là mình nhận ra liền nha!",
    "{name} đúng không nè? Bạn nhìn mình một chút nha, để lần sau mình nhận ra {name}.",
    "A, bạn là {name} hả? Cho mình ngắm mặt bạn một xíu, lần tới gặp mình nhận ra ngay, chịu không?",
    "Tên {name} nghe hay ghê! Mình nhìn mặt bạn một chút để lần sau nhận ra bạn được không?",
    "Bạn là {name} phải không? Đứng gần mình xíu cho mình nhìn rõ mặt, để lần sau gặp mình còn nhận ra nha!",
    "Rất vui được gặp {name}! Cho mình nhìn kỹ mặt bạn chút xíu để lần sau mình nhận ra bạn nhé?",
    "{name} hả, mình nghe đúng tên chưa? Nếu đúng thì nhìn mình một xíu, để lần sau mình nhận ra bạn nha!",
    "Ồ, {name}! Mình muốn lần sau gặp là nhận ra bạn luôn, cho mình nhìn mặt bạn một chút nha?")
FACE_RENAMED = (
    "À, {name}, mình nghe nhầm xíu! Cho mình nhìn mặt bạn để lần sau nhận ra {name} nha?",
    "Ồ, là {name} hả? Vậy {name} nhìn mình một xíu, để lần sau mình nhận ra bạn nhé?",
    "Mình sửa lại rồi, {name} nha! Cho mình nhìn rõ mặt bạn để lần tới nhận ra được không?")
FACE_KEPT = (
    "Rồi nè, rất vui được quen {name}! Lần sau gặp là mình nhận ra liền.", "Xong rồi, mình nhớ mặt {name} rồi nha!",
    "Mình nhớ {name} rồi nè, lần sau ghé chơi mình chào liền!", "Tuyệt quá, giờ mình biết mặt {name} rồi!", "Nhớ rồi nha {name}, hẹn lần sau mình gọi đúng tên luôn!")
FACE_ALREADY = (
    "A, mình biết {name} rồi mà, bạn của mình đó!",
    "{name} thì mình nhớ mặt từ trước rồi nè, sao mà quên được!",
    "Ơ, {name} là người quen của mình rồi mà, vui ghê!")
FACE_UNCLEAR = (
    "{name} nhìn thẳng vào mình chút xíu nha, mình chưa thấy rõ. Được chưa nè?", "Mình chưa nhìn rõ lắm, {name} đứng gần thêm xíu rồi nói mình nghe nha?",
    "Ơ, mình chưa thấy rõ mặt {name}. Bạn nhìn mình thêm lần nữa được không?")
FACE_CROWD = ("Đông vui quá, mình thấy nhiều người nên chưa biết ai là {name}. {name} đứng một mình trước mặt mình xíu được không?",
              "Có nhiều người quá nè! {name} đứng riêng ra cho mình nhìn một chút nha?")
FACE_FAILED = ("Mình chưa nhìn rõ được nên chưa nhớ mặt {name}, lát nữa mình thử lại nha. Mình vẫn nhớ tên {name} nè!",
               "Tiếc ghê, mình chưa nhớ được mặt {name}. Mình nhớ tên trước, lần khác mình nhìn lại nhé!")
FACE_DECLINED = ("Không sao, mình gọi {name} là được rồi nha!", "Dạ được, vậy mình chỉ nhớ tên {name} lúc này thôi nhé!", "Ok {name}, mình không nhớ mặt đâu, mình nói chuyện tiếp nha!")

_ELDERS = {"anh": "em", "chị": "em", "cô": "cháu", "chú": "cháu", "bác": "cháu", "ông": "cháu", "bà": "cháu", "dì": "cháu"}


def person(lines, name: str) -> str:
    """One of these about somebody with a name. The robot is "em" only in the greeting, see KNOWN."""
    return pick(lines).format(name=name)


def known(name: str, away: float | None = None) -> str:
    """The greeting for somebody the robot knows: "Em chào anh Khánh ạ!", "Chào Nam, rất vui được gặp lại!".
    `away`: seconds since they were here before, None: not known."""
    def of(kind):
        if away is None:
            return KNOWN[kind]
        return KNOWN_LONG[kind] if away >= LONG_S else KNOWN_TODAY[kind] if away >= TODAY_S else (*KNOWN[kind], *KNOWN_AGAIN[kind])

    return _greeting(of, name)


def named(name: str) -> str:
    """The greeting for somebody who has told the name in this talk, but whose face the robot does not know."""
    return _greeting(NAMED.get, name)


def known_short(name: str) -> str:
    return _greeting(KNOWN_SHORT.get, name)


def _greeting(of, name: str) -> str:
    you = name.split()[0].lower() if len(name.split()) > 1 else ""
    if me := _ELDERS.get(you):
        return pick(of("elder")).format(name=name, you=you, You=you.capitalize(), me=me, Me=me.capitalize())
    return person(of("friend"), name)


def _flat(*groups) -> tuple[str, ...]:
    return tuple(dict.fromkeys(line for group in groups for line in ((group,) if isinstance(group, str) else group)))


# Their sound is made in advance, in this order. The others hold a name or a number, or are rare.
PREPARED = _flat(
    *TAKEN.values(), *INTRO.values(), *GREETING.values(), CHECK_IN, GOODBYE, *SEARCHING, STOPPED, *(FOUND[status] for status in ("found", "found_near", "found_far", "arrived", "arrived_again")), TURNING,
    WAY_PERSON, WAY_PERSON_AGAIN, WAY_THING, WAY_THING_AGAIN, ROOM_PERSON, ROOM_THING, TROUBLE, NOT_POINTED,
    DEAF.values(), STOPPING, LOWERING, IDLE, ARM_DOWN, LAP, NOT_DONE, STILL, REPEATED, CAN, HURRY, WHICH_SIDE, NO_GESTURE, *INSTEAD.values(),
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


def introduce(kind: str) -> str:
    """A group of INTRO, or "about": who it is, what it can do and an invitation."""
    return " ".join(pick(INTRO[part]) for part in _PARTS.get(kind, kind).split())


def again(line: str) -> str:
    """A sentence of TROUBLE that another process has picked: another one when this process said the same one just before."""
    with _lock:
        if next((said for said in reversed(_used) if said in TROUBLE), None) == line:
            return pick(TROUBLE)
        note(line)
        return line


# ---------------------------------------------------------------- honorific addressing for fixed lines
_ADDRESS_PAIRS: tuple[tuple[str, str], ...] = (
    ("em", "anh"),
    ("em", "chị"),
    ("con", "ông"),
    ("con", "bà"),
    ("con", "bác"),
    ("con", "chú"),
    ("con", "cô"),
    ("con", "dì"),
)

_RE_U_PREFIX = re.compile(r"^Ừ,\s*")
_RE_BAN_LO = re.compile(r"\bbạn\b(?!\s+(?:bè|học|thân|gái|trai|đồng nghiệp|cùng|nhỏ|mới)\b)")
_RE_BAN_HI = re.compile(r"\bBạn\b(?!\s+(?:bè|học|thân|gái|trai|đồng nghiệp|cùng|nhỏ|mới)\b)")
_RE_MINH_LO = re.compile(r"(?<!tự )(?<!một )(?<!chúng )\bmình\b")
_RE_MINH_HI = re.compile(r"\bMình\b")


def address(text: str, self_w: str = "mình", call_u: str = "bạn") -> str:
    """Adapt a fixed 'mình / bạn' sentence to the active honorific pair (e.g. 'em' / 'anh' or 'em' / 'chị')."""
    if not text or (self_w == "mình" and call_u == "bạn"):
        return text
    out = text
    if self_w in ("em", "con"):
        out = _RE_U_PREFIX.sub("Dạ, ", out)
    if call_u != "bạn":
        out = _RE_BAN_LO.sub(call_u, out)
        out = _RE_BAN_HI.sub(call_u.capitalize(), out)
    if self_w != "mình":
        out = _RE_MINH_LO.sub(self_w, out)
        out = _RE_MINH_HI.sub(self_w.capitalize(), out)
    return out


def addressed_variants(pool) -> tuple[str, ...]:
    """Every sentence in `pool` plus its honorific-addressed variants (deduplicated, order preserved)."""
    base = tuple(pool)
    out = list(base)
    for self_w, call_u in _ADDRESS_PAIRS:
        for line in base:
            variant = address(line, self_w, call_u)
            if variant != line:
                out.append(variant)
    return tuple(dict.fromkeys(out))
