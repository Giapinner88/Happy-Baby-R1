"""One spoken request unlocks one use of the camera.

The Realtime model decides when to call a tool, so noise, a refusal or an
unrelated sentence can still end in a capture that is uploaded to OpenAI. This
gate sits in front of every camera-backed tool, with or without the assistant
overlay, and reads what the person actually said in the current turn.

Nothing is captured before the model asks for it. An early capture on the words
alone would save time, but no word list knows every way to say no.

The rules are deliberately simple and fail closed: a phrase they do not know
makes the robot ask "do you want me to look?", and a plain "ừ" then unlocks it.
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
import copy
import inspect
import re
import time
import unicodedata
from collections import deque
from collections.abc import Callable
from functools import partial

from loguru import logger

from . import inner_text, lines, movement, sayings, settings
from .hearing import THINGS, sounds_in, sounds_like_lowering, sounds_like_order, thing_heard

LOOK_TOOLS = frozenset({"inspect_camera"})
TASK_TOOLS = frozenset({"find_and_point", "approach_object"})
# The assistant overlay shares the authorization of the outer tool handler.
authorized_call: ContextVar[str | None] = ContextVar("authorized_call", default="")
OBJECT_NAMES = (*THINGS, "chân máy", "màn hình máy tính")
MOVE_TOOLS = movement.MOVE_TOOLS  # they need the words of the person, but no camera

GRANTED, NO_REQUEST, REFUSED, UNCLEAR = "granted", "no_request", "refused", "unclear"

# Object classifiers and holding verbs that make "đó/đấy/đây" point at a thing
# instead of ending a sentence ("bạn làm gì đấy?").
_THING = r"(?:cái|con|người|vật|đồ|quả|trái|bông|chiếc|quyển|cuốn|số|màu|chữ|hình|bạn|bên|đằng|chỗ|phía)"
_ASK = r"(?:gì|nào|mấy|ai|sao|không|chưa|phải|bao nhiêu)"
_VIEW = r"chụp|nhìn|xem|coi|dòm|ngó|ngắm|quay|ghi hình|bật|soi|quan sát|mô tả|miêu tả|theo dõi|đếm|tìm|chỉ|camera"
_ACT = (
    rf"(?:{_VIEW}|đọc|trông|ảnh|"
    r"đi|tới|đến|lại gần)"
)

_REFUSAL = re.compile(
    rf"\b(?:đừng|chớ|cấm|khỏi|ngừng|dừng|ngưng|tắt|hủy|huỷ|thôi|từ chối|phản đối)\b(?:\s+\w+){{0,3}}?\s+{_ACT}\b"
    r"|\b(?:đừng|chớ|cấm)(?:\s+(?:nhé|nha|nhá|mà|ạ))*\s*(?:[,.!?…]|$)"
    # "không cần chụp", "không cho quay", but not "không nhìn rõ" or "không biết ...".
    r"|\b(?:không|chẳng|chả|ko)\b(?!\s+(?:biết|hiểu))(?:\s+\w+){0,3}?\s+"
    rf"(?:{_VIEW})\b(?!\s+(?:rõ|ra|thấy))"
    rf"|\b{_ACT}\b[^,.!?…]*\b(?:không được|không cần|không nên|bị cấm)(?:\s+(?:đâu|nhé|nha|ạ))*\s*(?:[,.!…]|$)"
    r"|\b(?:đóng|che|cất|bịt|xóa|xoá)\b(?:\s+\w+){0,2}?\s+(?:camera|máy ảnh|ảnh|hình)\b"
    # "Chụp ảnh à? Không!", but not "Bạn thấy mình không?".
    r"|[,.!?…]\s*(?:không|thôi|bỏ|dẹp|khỏi)(?:\s+(?:đi|nhé|nha|ạ|mà|đâu|cần))*\s*[.!…]*$"
    # An unwilling verb rules the rest of its clause: "không đồng ý cho bạn chụp ảnh".
    r"|\b(?:không|chẳng|chả|ko|chưa)\s+(?:\w+\s+){0,2}?(?:muốn|đồng ý|cho|cho phép|cần|thích|nên|chịu|bằng lòng)\b"
    rf"[^,.!?…]*\b(?:{_VIEW}|đọc|trông|thấy|ảnh|hình)\b"
    r"|\b(?:sao|ai cho|ghét|sợ|ngại)\b(?:\s+\w+){0,4}?\s+(?:chụp|quay)\b"
)

# Parts of a sentence that never ask for a look: a forbidden act the list above does
# not know (up to "nữa" or the next comma), and a question about cameras or pictures as such.
_NOT_ASKED = re.compile(
    r"\b(?:đừng|chớ|cấm)\b(?:(?!\bnữa\b)[^,.!?…])*"
    r"|\b(?:camera|máy ảnh|chụp|chụp ảnh|chụp hình|quan sát|mô tả|miêu tả|ngắm|soi)\s+(?:(?:có\s+)?nghĩa\s+)?là\s+(?:cái\s+|việc\s+)?gì\b"
)

# A negation in a later clause, unless it only says why the person asks ("mình không biết").
_TAKEN_BACK = re.compile(
    r"\b(?:không|chẳng|chả|ko|chưa)\b(?!\s+(?:biết|hiểu|rõ|nhớ|nhìn|thấy|đọc|nhận ra|phải|đoán))"
    r"|\b(?:khỏi|đừng|chớ|cấm|dừng|ngừng|bỏ đi|dẹp|từ chối|miễn|đổi ý)\b"
    r"|^\s*(?:(?:à|mà|ừ|dạ|ờ|vậy)\s+)*thôi\b"  # but "một tấm thôi" means only one
)
# "Nhìn xuống bàn, có cái bút nào không?" only ends in a question tag.
_TAG = re.compile(r"\w+\s+\w+\s+(?:không|chưa)(?:\s+(?:nhỉ|ạ|vậy|thế|hả))*\s*$")
# "tìm hộp xanh, à không, hộp vàng" names another target; "không, cảm ơn" does not.
_CORRECTION = re.compile(r"^\s*(?:à|ấy|ơ|nhầm|ý)\s+không(?:\s+phải)?\s*$")
# Speech has no commas: "chụp ảnh à thôi khỏi".
_ECHO = re.compile(r"(?<=\w)\s+(à|hả|hử)\s+(?=(?:\w+\s+)?(?:không|thôi|khỏi|bỏ|dẹp|đừng)\b)")

_LOOK = re.compile(
    r"\b(?:nhìn|ngắm|quan sát|chụp|soi|mô tả|miêu tả)\b"
    r"|\b(?:bật|mở|dùng|qua|bằng)\s+(?:cái\s+)?camera\b"
    r"|\b(?:dòm|ngó)\b"
    r"|\bcoi\b(?!\s*(?:$|[,.!?…])|\s+(?:chừng|như|phim|tivi|ti vi|hoạt hình|youtube|video|ca nhạc|đá banh|bóng đá))"
    r"|\bxem\b(?!\s+(?:phim|tivi|ti vi|hoạt hình|youtube|video|ca nhạc|bóng đá))"
    rf"|\bthấy\b[^,.!?…]*\b(?:{_ASK}|đâu)\b"
    r"|\bbạn\s+(?:có\s+|nhìn\s+)*thấy\s+(?:cái|con|chiếc|quả|người|bình|chai|ghế|bàn|máy|hộp|ly|cốc)\b"
    rf"|\bđây\b[^,.!?…]*\b{_ASK}\b"
    rf"|\b{_THING}(?:\s+\w+){{0,2}}?\s+(?:này|kia|đó|đấy|đây)\b[^,.!?…]*\b{_ASK}\b"
    rf"|\b{_THING}(?:\s+\w+)?\s+(?:gì|nào|mấy)\s+(?:đây|này|kia|thế này|vậy)\b"
    rf"|\bai\s+(?:đây|kia)\b"
    rf"|\b(?:cầm|giơ|mặc|đội|đeo|đứng|ngồi)\b[^,.!?…]*\b{_ASK}\b"
    rf"|\bai\b[^,.!?…]*\b(?:cầm|giơ|đứng|ngồi)\b"
    rf"|\b(?:trước mặt|xung quanh|trong phòng)\b[^,.!?…]*\b{_ASK}\b"
    r"|\b(?:mấy|bao nhiêu)\s+(?:ngón|người|bạn|cái|quả|con|đồ vật)\b"
    r"|(?<!thích )\bmàu gì\b"
    # "bức tranh này đẹp không", but not "chuyện này" or "lúc này".
    rf"|(?<!chuyện )(?<!hát )(?<!hôm )(?<!lúc )(?<!giờ )(?<!năm )\b(?:này|kia)\b[^,.!?…]*\b{_ASK}\b"
    rf"|\b(?:phía trước|phía sau|đằng sau|sau lưng|(?:phía\s+)?bên\s+(?:trái|phải)|phía\s+(?:trái|phải)|bên cạnh|trên bàn|trên tường|trên tay|dưới đất)\b(?!\s+(?:dấu|số|chữ|cột|dòng|trang|vế)\b)[^,.!?…]*\b{_ASK}\b"
    rf"|\b(?:có|những)\s+(?:gì|ai)\b[^,.!?…]*\bđây\b"
    r"|\b(?:mình|con|em|bé|cháu|tớ)\s+(?:đang|là)\b[^,.!?…]*\bhay\b"
    r"|\btả\b[^,.!?…]*\b(?:này|đây|xung quanh)\b"
    r"|\btrông\s+(?:mình|tôi|con|em|bé|cháu|anh|chị|tớ|có)\b"
    r"|\bđọc\b[^,.!?…]*\b(?:này|đây|chữ|dòng|biển)\b"
)

# Whether somebody or something is here: "có người ở đây không", "ngoài cửa có ai", "phòng này có gì". Only a look answers it.
_SPOT = (r"(?:(?:ở|trong|ngoài|trên|dưới|trước|sau|quanh|gần|bên|phía|đằng)\s+)+(?:(?:căn|cái|khu|chỗ|gian|bên)\s+)?"
         r"(?:đây|đó|đấy|kia|này|phòng|sảnh|hội trường|hành lang|cửa|sàn|mặt|lưng|góc|quanh|trái|phải)\b(?!\s+(?:dấu|số|chữ|cột|dòng|trang|vế)\b)|\b(?:căn\s+)?phòng\s+(?:này|mình|đây)")
_WHO = r"(?:ai|gì|người|mấy|bao nhiêu|đồ|vật|cái|con|chiếc|khách|trẻ em|em bé)"
_PRESENT = re.compile(
    rf"\bcó\s+(?:\w+\s+){{0,2}}?{_WHO}\b[^,.!?…]*\b(?:{_SPOT})[^,.!?…]*(?:\b(?:không|chưa|vậy|thế|nhỉ)\b|$)"
    rf"|\b(?:{_SPOT})(?:\s+\w+){{0,2}}?\s+có\s+(?:\w+\s+)?(?:{_WHO})\b"
    r"|\bđếm\s+(?:\w+\s+){0,3}?(?:người|cái|con|chiếc|ghế|bàn|đồ|khách|ngón)\b")
_NOT_PRESENT = re.compile(r"\b(?:tên|nghĩa|chuyện|truyện|bài|ngày|mai|hôm qua|giúp|cách|tại sao|vì sao)\b")

_TASK = re.compile(
    r"\b(?:tìm|kiếm|chỉ|tiến|lại gần|tới gần|đến gần|ở đâu|đâu rồi|đâu nhỉ)\b"
    r"|\b(?:đi|chạy|bước|qua|sang|ra|lại|tới|đến)\s+(?:\w+\s+){0,2}?"
    r"(?:tới|đến|lại|ra|vào|sang|qua|về|chỗ|phía|bên|gần|cái|con|quả|người)\b"
)

# What the person orders. The object is never compared word by word: the model hears the voice itself and names it.
_ACTION = {
    "approach_object": r"(?:đi|tiến|bước|chạy|lại|ra|qua|sang)\s+(?:tới|đến|lại|ra|vào|qua|sang|gần|chỗ|bên|cạnh|về phía)"
                       r"|(?:đi|chạy|bước)\s+(?:trên|lên)\s+(?:cái|chiếc)"  # written down for "đi đến cái" on 2026-12-24
                       r"|(?:tới|đến)\s+(?:gần|chỗ|bên|cạnh)|(?:^|[,.!?…]\s*|\b(?:bạn|hãy|rồi|và)\s+)(?:tới|đến)",
    "find_and_point": r"tìm(?!\s+hiểu)|(?:^|\bbạn\s+)tim|kiếm|chỉ(?!\s+(?:chào|cần|muốn|hỏi|nói|là|có|đường)\b)",
}
# An order that is clear from its words alone: it begins with the action and is about a thing in the room.
_BEGINS = re.compile(r"(?:(?:ơi|này|bạn|em|robot|ừ|ờ|ừm|à|dạ|vâng|ok|thế|thì|vậy|giờ|bây giờ|rồi|hãy|xin|mời|làm ơn|giúp mình|giúp tôi|"
                     rf"mình muốn bạn|có thể|thử)[\s,.!]+)*(?:{'|'.join(_ACTION.values())})(?=\s|[,.!?…]|$)")
_NO_THING = re.compile(r"\b(?:cách|thông tin|bài|chuyện|truyện|đường|việc|phim|nhạc|trên mạng|ngoài|bước|mét|thẳng|lùi|về nhà|đây)\b")
# A condition, a story or another verb ("tìm hiểu") is no order.
_NOT_AN_ORDER = re.compile(r"\b(?:(?:tới|đến) đâu|nếu|thì sao|hôm qua|hôm trước|lúc nãy|hồi nãy|vừa nãy|đã|từng|có nên|kể)\b")
# A yes is one of the first and otherwise only the second, so "không đúng", "đúng không" and "vậy à" are none.
_AGREE = frozenset("dạ vâng ừ ừm ừa ờ có ok okay oke yes đúng phải được đồng nhất chuẩn chính rồi đi".split())
_AGREE_FILL = _AGREE | frozenset("à ạ á ý trí xác nhé nha nhá nào nè đó đấy vậy thế luôn chứ là nó bạn em robot ơi".split())
# "Cái ghế ở đâu?", "bình nước đâu rồi": the person wants to be shown it.
_WHERE = re.compile(r"\b(?:đâu|(?:chỗ|phía|bên|hướng|góc)\s+nào)\b")
_AROUND_WHERE = frozenset(
    "ở nằm để đặt cất đang đi mất rồi vậy thế ta nhỉ hả hở hử hen ạ à ừ ờ ừm dạ vâng nè nha nhé ơi bạn em robot r1 có biết không thấy cho hỏi xem "
    "là thì mà của trong phòng quanh đây này kia đó đấy ấy nó còn giúp mình tôi tớ với giờ bây cái chiếc quả trái con cuốn quyển màu".split())
FOUND_S = 60.0  # nho_vat_s in giong_noi.conf; by default as long as the walk remembers where the thing was, see KNOWN_S in r1_assistant/backends.py


def _keep_as_set() -> None:
    global FOUND_S
    FOUND_S = settings.number("nho_vat_s")


settings.TOLD.append(_keep_as_set)
_COLOURS = frozenset("đỏ xanh vàng trắng đen nâu xám hồng tím cam lá dương to nhỏ lớn bé cao thấp".split())
# "Mình có thấy cái ghế đâu" says that there is none.
_NOWHERE = re.compile(r"\b(?:có|không|chưa|chẳng|chả|phải)\b.*(?<!\bở )(?<!\bnằm )(?<!\bđể )\bđâu\W*$")
# The first word says what it is. A place, a person or a company is something to talk about and nothing to point at.
_NOT_A_THING = re.compile(
    r"(?:công ty|tập đoàn|nhà máy|văn phòng|trụ sở|địa chỉ|chi nhánh|cửa hàng|siêu thị|chợ|trường|bệnh viện|khách sạn|nhà|quán|toilet|wc|sân|bến|bãi|ga|"
    r"thành phố|tp|tỉnh|quận|huyện|phường|xã|làng|nước|thủ đô|đất nước|châu|đường|phố|tòa|toà|tầng|khu|quê|biển|núi|sông|đảo|hồ(?!\s+sơ)|sự kiện|chương trình|"
    r"hội|quầy|gian hàng|lối|cổng(?!\s+sạc)|chỗ|nơi|gửi|mua|bán|thuê|sạc|ăn|uống|học|làm|sống|sinh|chơi|ngồi|đỗ|đậu|lấy|nói|đến|tới|về|người|ai|mẹ|bố|cha|ba(?!\s+lô)|má|ông|bà|anh|chị|chú|cô|cậu|bác|bé|em bé|vợ|chồng|bạn bè|giám đốc|sếp|nhân viên|"
    r"bảo vệ|thầy|khách|trái đất|mặt trời|mặt trăng|sao)\b")
_WITHDRAWAL = re.compile(
    r"\b(?:dừng lại|ngừng lại|khoan(?: đã)?|thôi đừng|hủy(?: đi)?|huỷ(?: đi)?|thôi khỏi)\b"
    r"|^(?:(?:à|ừ|dạ|vâng|ờ)\s+)*(?:dừng|ngừng|ngưng|thôi|bỏ đi|dẹp)(?:\s+(?:đi|nhé|nha|ạ))*[.!…]*$"
)

# "Không tìm thùng giấy nữa mà tìm cái ghế đi" takes one thing back and orders another: only the last part counts.
_INSTEAD = re.compile(r"\b(?:không|đừng|thôi|khỏi|dừng|ngừng)\b.*\b(?:nữa[\s,.]*(?:mà\s+)?|mà\s+)"
                      r"(?:(?:hãy|bạn|giờ|bây giờ|thì|để|rồi|chuyển sang)\s+)*(?=(?:tìm|chỉ\s+(?:vào|ra|về|tay|cho))\s)")

# "Thu tay lại đi", "hạ tay xuống": the arm comes down at once. Only as an order to the robot, not in a story or a question.
_TAKE_DOWN = r"(?:thu|hạ|cất|buông|rút|bỏ|để|đưa|thả|đặt|kéo)"
_HAND = r"(?:(?:cái|cánh|bàn|hai|cả|2)\s+)*tay"
_LOWER = re.compile(rf"\b(?:thu|hạ|cất|buông|rút)\s+{_HAND}\b|\b{_TAKE_DOWN}\s+{_HAND}(?:\s+(?:của\s+)?(?:bạn|robot|em|kia|đó|ấy))*\s+(?:xuống|lại|về)\b"
                    rf"|\b{_TAKE_DOWN}\s+(?:xuống|lại)\s+{_HAND}\b|\b{_HAND}\s+(?:của\s+)?(?:bạn\s+|robot\s+|em\s+)?(?:hạ|bỏ|thu)\s+(?:xuống|lại)\b")
_NOT_LOWER = re.compile(rf"\b(?:đừng|không|chớ|khỏi|chưa|cấm|khoan)\s+(?:\w+\s+){{0,2}}{_TAKE_DOWN}\s"
                        rf"|(?<!giúp )(?<!cho )(?<!hộ )\b(?:mình|tôi|tớ|con|bé|mẹ|bố|ba|nó|họ)\s+(?:(?:sẽ|đang|phải|vừa|mới|cũng)\s+)*{_TAKE_DOWN}\s")

# "Hát lại đi", "mô tả lại đi": the words are clear and ask for something once more. Only words without a meaning are guessed by their sound.
_ONCE_MORE = re.compile(r"\b(?:hát|hò|hô|đọc|ngâm|kể|nói|hỏi|đố|đếm|tính|làm|thử|(?:mô |miêu )?tả|giải thích|giới thiệu|trả lời|nhìn|xem|tìm|chào|múa|nhảy|cười"
                        r"|(?:chỉ|vẫy|vỗ|giơ|đưa|bắt|nắm) tay|(?:thả|bắn) tim|(?:chụp|mở|bật) \w+)\s+lại\b")

# A direction seen from the robot. "bên phải cái bàn" is a place at the table, and "bên phải mình" is the side of the
# person, who usually faces the robot: neither says where the robot has to look.
_TO = r"(?:bên|phía|tay|hướng|mé|góc|sang|qua|quay|xoay|rẽ)\s+(?:(?:về|bên|phía|hướng|tay)\s+)*"
_SIDE = (rf"\b(?:{_TO}(?:phải|trái)|(?:(?:ở|đằng|phía|bên|tít)\s+)*sau(?:\s+lưng)+|(?:ở|đằng|phía|bên)\s+sau|sau(?=\s+(?:bạn|robot)\b))\b"
         r"(?!\s+(?:(?:của|với)\s+)?(?:lưng|mình|tôi|tớ|tao|anh|chị|cô|chú|bác|cái|con|chiếc|người|bàn|ghế|tủ|cửa|tường|kệ|máy)\b)")
_SEEN_SIDE = re.compile(_SIDE)
_OTHER_SIDE = re.compile(rf"\b(?:không|chẳng|đừng)\s+(?:phải\s+)?(?:(?:là|ở|nằm)\s+)*{_SIDE}")
_SIDE_AT_END = re.compile(rf"(?:\s*\b(?:(?:ở|nằm)\s+)?{_SIDE}(?:\s+(?:của\s+)?(?:bạn|robot|em))?(?:\s+(?:đấy|ấy|đó|kia|này|nhé|nha))*)+\s*$",
                          re.IGNORECASE)
_PLACE = re.compile(r"\b(?:ở|bên|phía|đằng|hướng|góc|chỗ|sau|trước|cạnh|gần|trên|dưới|trong|ngoài|kia|kìa)\b")
# What people put around a direction when they answer "where is it?". Any other word: the model decides what was meant.
_AROUND_A_SIDE = frozenset(
    "ở nằm nó đó đấy ấy kìa kia nè này nha nhé nhá nhỉ ạ à ừ ờ ừm ừa dạ vâng bạn robot em ơi của là thì mà cơ chứ hình như chắc có lẽ "
    "phải quay xoay sang qua lại nhìn xem ngó thử tìm kiếm chỉ đi hãy về hướng phía bên đằng cái chiếc con vật đồ giúp mình tôi tớ với cho "
    "rồi ngay đúng nghĩ thấy á".split())

# Words that say nothing about which thing is meant: pronouns, question words, particles, places seen from the robot, looking and pointing.
_NO_NAME = _AROUND_WHERE | _AROUND_A_SIDE | frozenset("đâu nào gì mấy sao vào ra tay hãy luôn nữa một món thứ đồ vật chỗ nơi góc thử dùm giùm hộ".split())
# "Nó ở đâu?" without a thing asks for the one that was named last; "bạn ở đâu?", "đi đâu vậy?", "đây là đâu?" and "không biết ở đâu" do not.
_NOT_FOR_IT = re.compile(
    r"\b(?:bạn|em|robot|r1|mình|tôi|tớ|con|cậu|anh|chị|chúng ta)\s+(?:(?:đang|còn|sẽ|là|vừa)\s+)*(?:(?:ở|đứng|ngồi)\s+)?(?:đâu|(?:chỗ|phía|bên|góc)\s+nào)\b"
    r"|\b(?:đi|đến|tới|về|từ|là)\s+(?:đâu|(?:chỗ|phía|bên|hướng|góc)\s+nào)\b|(?<!có )\b(?:không|chẳng|chả|chưa)\s+(?:biết|rõ|nhớ|thấy)\b|^đâu\s+(?:có|phải)\b")
# What stands before the name of a thing. After "con" it may be a person, but then the thing named before is not the last one any more.
_COUNTED = re.compile(r"\b(?:cái|chiếc|con|quả|trái|cuốn|quyển|bức|tấm|cây|chậu|bộ|món)\s+(\w+)")

# After "bạn tránh ra giúp mình nhé": the way is free. A bare "ừ" or "ok" is not enough, it may mean "I will do it".
_WAY_FREE = re.compile(
    r"\b(?:đi|bước|tiến|chạy)\s+(?:tiếp|được\s+rồi|đi)\b|\btiếp\s+tục(?:\s+(?:đi|nhé|nha|thôi|bạn|ơi|nào|nè|ạ))*\s*[.!…]*$"
    r"|\b(?:tránh|né|dời|dẹp|dọn|cất|lấy|dịch|nhích|bỏ|chuyển|mang|đem|bê)\s+(?:\w+\s+){0,4}?rồi\b"
    r"|\b(?:xong|trống|thoáng)\s+rồi\b|\bhết\s+(?:vướng|chắn|đường\s+chắn)\b")
_WAY_NOT_FREE = re.compile(r"\b(?:chưa|không|đừng|khoan|đợi|chờ|từ từ|để|sắp|đang|kể|nói|hát|đọc|chơi)\b")

# How an answer begins that goes on: "ừ, nhìn đi".
_YES = re.compile(
    r"^(?:dạ\s+|vâng\s+|à\s+)?(?:có|ừ|ừm|ừa|ờ|ok|okay|oke|vâng|dạ|được|đồng ý|rồi|nhất trí|đi)\b"
)
_NO = re.compile(r"\b(?:không|thôi|đừng|chưa|khỏi|đâu)\b")

_NOT_DONE = frozenset({"not_found_in_observed_views", "not_found", "needs_clarification", "target_lost_after_recenter", "target_unreachable"})

# After these the second of two orders is not offered: the person stopped the first one, or the robot asks something else.
_NO_MORE = frozenset({"cancelled", "cancel_requested", "replaced", "needs_clarification", "needs_confirmation", "busy", "teleop_on", "not_armed", "not_ready",
                      "unavailable", "blocked", "fault"})
_FOR_THE_LOG = re.compile(r"kết quả thử nghiệm|kết quả hợp lệ")  # sentences of the search server that nobody should hear

_OFFER = re.compile(r"\b(?:nhìn|xem|chụp|camera)\b[^.!…]*\?")

LOOK_QUESTION = "Bạn muốn mình nhìn thử không?"
# (status, what the model has to know, the sentence that may be said as it is)
_RESULTS = {
    NO_REQUEST: ("not_requested",
                 f"Chưa nghe rõ người dùng nói gì nên chưa làm gì. {inner_text.SAY_IT} Không nhắc tới ảnh hay camera.",
                 inner_text.NOT_HEARD),
    REFUSED: ("declined",
              "Người dùng không muốn. Đáp lại một câu ngắn, vui vẻ rằng mình sẽ không làm, "
              "rồi trò chuyện tiếp. Không hỏi lại và không gọi lại công cụ.", None),
    UNCLEAR: ("needs_confirmation",
              "Chưa chắc người dùng muốn vậy. Nếu câu vừa rồi trả lời được mà không cần nhìn thì "
              "trả lời luôn. Nếu cần nhìn, nói đúng câu trong answer rồi chờ. Không gọi lại công cụ trong lượt này. "
              "Chưa có ảnh nào được chụp nên không nói như thể đã nhìn.", LOOK_QUESTION),
}


# "Có người trong phòngko", "phòng hông", "phòng ko": how people and the speech step write "không".
_GLUED_NOT = re.compile(r"\b(\w*(?:[^\W\d_a-z]\w*|ng|nh|ch|[mnptc]))(?:ko|không|hông)\b")
_SHORT_NOT = re.compile(r"\b(?:ko|hok|khum|hổng|hong|k(?=\s*(?:$|[,.!?…])))\b|(?<!đau )(?<!cái )(?<!xoay )(?<!quay )(?<!lắc )(?<!bên )\bhông(?=(?:\s+(?:vậy|ta|bạn|nhỉ|ạ|nè|ơi))*\s*(?:$|[,.!?…]))")


def _normalise(text: str) -> str:
    said = " ".join(unicodedata.normalize("NFC", text or "").lower().split())
    return _SHORT_NOT.sub("không", _GLUED_NOT.sub(r"\1 không", said))


def _last_wish(text: str) -> str:
    """The words that count, normalised: what the person wants instead, or else all of them."""
    said = _normalise(text)
    changed = _INSTEAD.search(said)
    wish = said[changed.end():] if changed else said
    # A walk is never read out of a sentence that takes something back.
    clear = changed and _BEGINS.match(wish) and not re.search(rf"\b(?:{_ACTION['approach_object']})\s", wish) and not _is_question(wish)
    return wish if clear else said


def _is_question(text: str) -> bool:
    return bool(re.search(rf"\b(?:{_ASK}|đâu)\b", re.sub(rf"\b{_TO}phải\b", " ", _TAG.sub("", text))))


def is_refusal(text: str) -> bool:
    return bool(_REFUSAL.search(_last_wish(text)))


def is_withdrawal(text: str) -> bool:
    """What was ordered in these words, or just before them, may not begin. Broader than movement.stops, which ends what runs: here a doubt means no."""
    wish = _last_wish(text)
    return is_refusal(text) or bool(_WITHDRAWAL.search(wish)) or movement.stops(wish)


def other_order(text: str) -> str | None:
    """The tool that the person wants instead of what they stopped in the same sentence."""
    wish = _last_wish(text)
    return clear_order(wish) if wish != _normalise(text) else None


def lowers_arm(text: str) -> bool:
    said = _normalise(text)
    return bool(_LOWER.search(said)) and not (_NOT_LOWER.search(said) or _NOT_AN_ORDER.search(said) or _is_question(said))


def may_lower_arm(text: str) -> bool:
    """It sounds like "thu tay lại": "thu dây lại đi" was written down for it on 2026-12-24. For the time after a task only."""
    said = _normalise(text)
    return sounds_like_lowering(said) and not (_ONCE_MORE.search(said) or _NOT_LOWER.search(said) or _NOT_AN_ORDER.search(said) or _is_question(said))


def may_be_order(text: str, named=()) -> bool:
    """No order in these words, but in their sound."""
    said = _normalise(text)
    return not (_NOT_AN_ORDER.search(said) or _is_question(said) or is_withdrawal(said)) and sounds_like_order(said, named)


def agrees(text: str) -> bool:
    """Nothing but a yes: "đúng", "ừ đúng rồi", "ok em". The one rule for it, also for the overlay of the assistant."""
    words = set(re.findall(r"\w+", _normalise(text)))
    return bool(words & _AGREE) and words <= _AGREE_FILL


def thing_asked_for(text: str) -> str:
    """What is left of "cái ghế đỏ ở đâu rồi bạn?" when nothing but its place is asked: "ghế đỏ". Otherwise "".

    "Mua ghế ở đâu?" and "con hổ sống ở đâu?" leave more than a name; the caller compares it with the query of the model.
    """
    said = _normalise(text)
    if not _WHERE.search(said) or _NOWHERE.search(said) or _NOT_AN_ORDER.search(said) or is_withdrawal(said):
        return ""
    words = [word for word in re.findall(r"\w+", _WHERE.sub(" ", said)) if word not in _AROUND_WHERE]
    thing = " ".join(words)
    return "" if not set(words) - _COLOURS or _NOT_A_THING.match(thing) else thing


def _known(thing: str) -> bool:
    """One of the things in the hall, whatever its colour."""
    words = _plain(re.findall(r"\w+", _normalise(thing))) - _plain(_COLOURS) - {"cai", "chiec", "mau"}
    return any(words == _plain(name.split()) - {"cai"} for name in OBJECT_NAMES)


def asks_where(text: str, query: str) -> bool:
    """The person asks where this thing is. The model has understood that a thing is meant; the words must not say otherwise."""
    thing, words = thing_asked_for(text), query.split()
    a_name = any(word[:1].isupper() for word in words) and not _known(query)  # "Hà Nội", "tháp Eiffel", "Huế"
    same = _plain(thing.split()) - _plain(_COLOURS) <= _plain(re.findall(r"\w+", _normalise(query)))
    return bool(thing) and not a_name and not _NOT_A_THING.match(_normalise(query)) and (same or sounds_in(query, text))


def asks_for_it(text: str) -> bool:
    """"Ở đâu?", "nó đâu rồi", "chỉ đi", "chỉ cái đó đi": the person wants to be shown a thing and does not say which."""
    said = _normalise(text)
    if is_withdrawal(said) or _NOT_AN_ORDER.search(said) or not set(re.findall(r"\w+", said)) <= _NO_NAME | {"chỉ", "tìm", "kiếm"}:
        return False
    if _WHERE.search(said):
        return not (_NOT_FOR_IT.search(said) or _NOWHERE.search(said))
    return orders(said, "find_and_point") and not _is_question(said) and side_of(said) is None


def thing_named(text: str) -> str | None:
    """The thing of the hall that these words name last. "": another thing, of which only the model knows the name. None: no thing."""
    said, last, at = _normalise(text), None, -1
    for name in THINGS:
        short = name.removeprefix("cái ")
        first = r"\b(?:cái|chiếc|mấy|một|hai|ba|nhiều|\d+)\s+(?:\w+\s+)??" if short in ("bàn", "kệ") else r"\b"  # "bàn về", "kệ nó"
        for found in re.finditer(rf"{first}{short}\b", said):
            if (found.end(), len(short)) > (at, len(last or "")):
                last, at = name, found.end()
    others = [found for found in _COUNTED.finditer(said) if found[1] not in _NO_NAME and not found[1].isdigit()]
    return "" if others and others[-1].end() > at else last


def side_of(text: object) -> str | None:
    """Where the robot has to look, in the words that the search reads at the end of a query; the last one said counts."""
    said = _OTHER_SIDE.sub(" ", _normalise(text)) if isinstance(text, str) else ""
    sides = _SEEN_SIDE.findall(said)
    return None if not sides else "bên phải" if sides[-1].endswith("phải") else "bên trái" if sides[-1].endswith("trái") else "sau lưng"


def ordered_side(text: str) -> str | None:
    """The side in an order that names the thing, too: "đi tới cái ghế sau lưng bạn". None when it may belong to something else, as in "bên phải
    chậu cây", or when it is a turn of its own, as in "quay phải rồi tìm cái ghế"."""
    said = _OTHER_SIDE.sub(" ", _last_wish(text))
    sides = list(_SEEN_SIDE.finditer(said))
    if not sides or re.match(r"sang|qua|quay|xoay|rẽ", sides[-1][0]) or movement.turn_side(text, clear=False):
        return None
    after = said[sides[-1].end():]
    word = re.match(r"\s*(\w*)", after)[1]
    mine = re.match(r"\s*của\s+(?:bạn|robot|em)\b", after)
    return side_of(said) if mine or not word or word in _AROUND_A_SIDE - {"rồi", "của"} else None


def with_side(query: str, side: str | None) -> str:
    query = " ".join(unicodedata.normalize("NFC", query).split())
    return f"{_SIDE_AT_END.sub('', query) or query} {side}" if side else query


def only_a_side(text: str, query: str) -> bool:
    """Nothing but a direction, and perhaps the name of the thing: the answer to "where is it?"."""
    said = _normalise(text)
    rest = re.findall(r"\w+", _SEEN_SIDE.sub(" ", _OTHER_SIDE.sub(" ", said)))
    return side_of(said) is not None and set(rest) <= _AROUND_A_SIDE | set(re.findall(r"\w+", _normalise(query)))


def _things(query: object) -> list[str]:
    words = re.findall(r"\w+", _normalise(query)) if isinstance(query, str) else []
    vague = rf"(?:{_THING}|{_ASK}|nó|này|kia|đó|đấy|đây|ấy)"
    return words if words == ["người"] else [word for word in words if word not in _NO_NAME and not re.fullmatch(vague, word)]


def _names_a_thing(query: object) -> bool:
    return bool(_things(query))


def _plain(words) -> set[str]:
    """Without accents: "hoả" and "hỏa" are the same word."""
    return {"".join(c for c in unicodedata.normalize("NFD", word) if not unicodedata.combining(c)).replace("đ", "d") for word in words}


def _same_thing(text: str, query: object) -> bool:
    """The words and the model speak of the same thing: one word in common or its sound is enough, the rest may be misheard."""
    return bool(_plain(_things(query)) & _plain(re.findall(r"\w+", _normalise(text)))) or sounds_in(query, text)


# "Đi ra máy tính làm việc đi": what comes behind the verb and its direction, up to the purpose or the particles.
_WALK_THERE = re.compile(r"(?:^|[,.!?…]\s*|\s)(?:đi|chạy|bước|tiến|lại|ra|qua|sang|tới|đến)(?:\s+(?:tới|đến|lại|ra|vào|qua|sang|gần|chỗ|bên|cạnh|về|phía|trên|lên|đằng|ở))*\s+")
_SHOW_IT = re.compile(r"\b(?:tìm|kiếm|chỉ)(?:\s+(?:vào|ra|về|phía|tay|cho|giúp|giùm|dùm|hộ|mình|tôi|tớ|em|xem|thử|kiếm|coi|bạn))*\s+")
_BEHIND_IT = frozenset("đi nha nhé nhá nào giúp giùm dùm hộ cho rồi luôn ngay liền nữa thôi ạ bạn em robot ơi kia đó đấy ấy này để làm mà và xem coi với nè thử được "
                       "không chứ hả xong lấy ngồi uống tới đến lại".split())
_NO_GOAL = frozenset("thẳng trước tiến lùi trái phải sau đằng một nửa hai vài chút tí xíu xa gần nhanh chậm từ xuống lên trong ngoài mình tôi tớ tao vòng quanh "
                     "nơi đích mặt".split())
_THEN = re.compile(r"[\s,.]*\b(?:rồi|xong|sau đó|tiếp theo)\b(?:\s+(?:rồi|thì|hãy|bạn|mới|sau đó|xong|lại|tiếp))*\s+")
# "Đi từ thùng rap đi", "đi bằng tivi đi": the small word was misheard, the thing says that it is a walk to it.
_SMALL_WORD = re.compile(r"^(?:(?:ơi|này|bạn|em|robot|r1|ừ|ờ|ừm|à|dạ|vâng|ok|thế|thì|vậy|giờ|rồi|hãy|xin|mời)[\s,]+)*(?:đi|chạy|bước)\s+(\w+)\s+(?=\w)")
_OTHER_VERB = frozenset("mua bán lấy kiếm tìm chỉ sửa rửa dọn lau mang bê cầm bật tắt mở đóng học xem coi chơi làm thuê mượn trả vẽ đếm quét đổ nhìn không".split())


def _words_behind(rest: str) -> list[str]:
    words = []
    for word in re.findall(r"\w+|[,.!?…]", rest):
        if word in _BEHIND_IT or not word[0].isalnum():
            break
        words.append(word)
    return words


def _thing_behind(said: str, verb: re.Pattern) -> str | None:
    for found in verb.finditer(said):
        words = _words_behind(said[found.end():])
        thing, bare = " ".join(words), [word for word in words if word not in ("cái", "chiếc", "con", "quả")]
        if (bare and len(words) <= 8 and bare[0] not in _NO_GOAL and _names_a_thing(thing) and not _NOT_A_THING.match(" ".join(bare))
                and not _NO_THING.search(thing)):
            return thing
    return None


def destination(text: str) -> str | None:
    """The thing that a walk is to go to, or None: "đi ra máy tính làm việc đi" is no walk straight on."""
    said = _last_wish(text)
    if movement.metres_in(said) is not None or movement.cannot(said) or movement.circle_order(said) or not orders(said, "approach_object") or _is_question(said):
        return None
    return _thing_behind(said, _WALK_THERE)


def perhaps_to(text: str, named=()) -> str | None:
    """The thing in "đi" + any small word + a thing that can be found. Not certain: the robot asks, unless the thing was just talked about."""
    said = _normalise(text)
    found = _SMALL_WORD.match(said)
    if not found or found[1] in _OTHER_VERB or is_withdrawal(said) or _NOT_AN_ORDER.search(said) or _is_question(said) or destination(said):
        return None
    target = " ".join(_words_behind(said[found.end():]))
    if found[1] == "từ" and _names_a_thing(target):
        return target  # Keep the named place for clarification, even when it is not an approach order.
    return thing_heard(target, named)


def _wanted_thing(said: str, tool: str) -> str | None:
    return destination(said) if tool == "approach_object" else _thing_behind(said, _SHOW_IT)


def thing_for(text: str, tool: str) -> str | None:
    """The words that stand for the thing of this order, whatever they are."""
    return _wanted_thing(_last_wish(text), tool) or thing_asked_for(text) or None


def _approach_instead(text: str, query: str) -> str | None:
    """When a single wish asks to both find and go to a thing, return the thing for approach_object."""
    if not orders(text, "approach_object"):
        return None
    return destination(text) or (query if _names_a_thing(query) else None) or _thing_behind(text, _SHOW_IT)


def _ordered(clause: str) -> str | None:
    return next((tool for tool in ("approach_object", "find_and_point") if orders(clause, tool) and _wanted_thing(clause, tool)), None)


def counted(text: str) -> str:
    """"Đi tới bình nước. Đi tới cái ba lô kia đi": the last thing counts. "... rồi ..." and "... và ..." mean both, see sequel()."""
    said = _normalise(text)
    if is_withdrawal(said) or _is_question(said):
        return text
    parts = [part.strip() for part in re.split(r"[,.!?;…]+", said) if part.strip()]
    ordering = [at for at, part in enumerate(parts) if _ordered(part)]
    if len(ordering) < 2 or _ordered(parts[ordering[-1]]) != _ordered(parts[ordering[-2]]) or re.match(r"(?:rồi|xong|sau đó|và|tiếp)\b", parts[ordering[-1]]):
        return text
    return ", ".join(parts[ordering[-1]:])


def sequel(text: str) -> tuple[str, str, str] | None:
    """(the first order, the tool of the second one, its thing) of "đi tới cái ghế rồi tới cái bàn"."""
    said = _normalise(text)
    if is_withdrawal(said) or _is_question(said) or _NOT_AN_ORDER.search(said):
        return None
    for found in _THEN.finditer(said):
        first, second = said[:found.start()], said[found.end():]
        if _ordered(first) and (tool := _ordered(second)):
            return first, tool, _wanted_thing(second, tool)
    return None


def clear_order(text: str) -> str | None:
    """The tool that these words order beyond doubt, or None: then the model decides."""
    said = _last_wish(text)
    if then := sequel(said):
        said = then[0]
    said = re.sub(r"^(?:nhìn|xem|ngó|coi) (?:xung quanh )?(?:một|1) vòng (?:để )?(?=tìm )", "", said)
    if not is_withdrawal(said) and (moves := movement.order(said)):  # before "đi tới": without a thing it is a walk straight on
        return moves[0]
    if _known(thing_asked_for(said)):  # any other thing is for the model: it knows whether that is a thing
        return "find_and_point"
    if is_withdrawal(said):
        return None
    if not _BEGINS.match(said):
        if (re.search(r"\bđi tìm\b", said) and not _is_question(said)
                and orders(said, "find_and_point") and not orders(said, "approach_object")):
            return "find_and_point"
        return None
    if _NO_THING.search(said):
        return "approach_object" if destination(said) else None
    return next((tool for tool in ("approach_object", "find_and_point") if orders(said, tool)), None)


def _clauses(text: str) -> list[str]:
    return [c for c in re.split(r"[,.!?…]+", _NOT_ASKED.sub(" ", _ECHO.sub(r" \1, ", text))) if c.strip()]


def _taken_back(clauses: list[str]) -> bool:
    """Whether a negation cancels what was asked, however it is worded."""
    return any(
        _TAKEN_BACK.search(_TAG.sub("", clause)) and not (_CORRECTION.search(clause) and i + 1 < len(clauses))
        for i, clause in enumerate(clauses)
    )


def orders(text: str, tool: str) -> bool:
    """Whether the sentence tells the robot to do this action, in whatever words around it."""
    text = _last_wish(text)
    return (bool(re.search(rf"(?:\b|(?<=\s))(?:{_ACTION[tool]})(?=\s|[,.!?…]|$)", text))
            and not _NOT_AN_ORDER.search(text) and not (tool == "approach_object" and "tìm hiểu" in text) and not _taken_back(_clauses(text)))


def _asks(pattern: re.Pattern, text: str) -> bool:
    text = _normalise(text)
    if _REFUSAL.search(text):
        return False
    clauses = _clauses(text)
    asking = [i for i, clause in enumerate(clauses) if pattern.search(clause)]
    return bool(asking) and not _taken_back(clauses[asking[-1] + 1:])


# "Một bàn tay có mấy ngón?", "bạn có mấy ngón tay?": everybody knows that, nothing has to be seen. "Bàn tay này có mấy ngón?" is a look.
_BODY_FACT = re.compile(r"\b(?:(?:một|mỗi|hai|1|2) (?:bàn )?(?:tay|chân)|bàn (?:tay|chân)|con người|người(?: ta| thường| bình thường)?|"
                        r"(?:bạn|cậu|robot|r1|chúng ta|ai cũng|con \w+)) (?:thì |của \w+ |bình thường )*có (?:tất cả |tổng cộng |cả thảy )?"
                        r"(?:mấy|bao nhiêu) (?:ngón|đốt)\b")
_IS_SHOWN = re.compile(r"\b(?:giơ|xòe|xoè|duỗi|chìa|đưa|đếm|nhìn|thấy|coi|xem|đang|đây|này|nè|kia|ni|tê)\b")


def about_bodies(text: str) -> bool:
    said = " ".join(re.findall(r"\w+", _normalise(text)))
    return bool(_BODY_FACT.search(said)) and not _IS_SHOWN.search(said)


def requests_look(text: str) -> bool:
    if about_bodies(text):
        return False
    return _asks(_LOOK, text) or not _NOT_PRESENT.search(_normalise(text)) and _asks(_PRESENT, text)


def requests_task(text: str) -> bool:
    return _asks(_TASK, text)


class CameraConsent:
    """Track the current user turn and spend its permission at most once."""

    def __init__(
        self,
        *,
        wait_s: float = 3.0,
        ttl_s: float = 60.0,
        on_grant: Callable[[], object] | None = None,
        on_stop: Callable[[], object] | None = None,
        on_view_changed: Callable[[], object] | None = None,
        local_turns: bool = False,
    ) -> None:
        self._wait_s = wait_s
        self._ttl_s = ttl_s
        self._on_grant = on_grant
        self._on_stop = on_stop
        self._on_view_changed = on_view_changed
        self._local_turns = local_turns
        self._turn = 0
        self._text: str | None = None
        self._heard_at = 0.0
        self._used = False
        self._item: str | None = None
        self._old_items: list[str] = []
        self._reply: str | None = None  # what this turn may answer: "yes" or "any"
        self._next_reply: str | None = None
        self._cut: tuple[str, str] | None = None  # (an interrupted answer, the part of it that was heard)
        self._again: tuple[str, float] | None = None  # (the action the robot asked back about, when)
        # (tool, query, when, whether the person really ordered it) of a thing not found or not understood
        self._lost: tuple[str, str, float, bool] | None = None
        self._found: tuple[str, float] | None = None  # (query, when) of the thing that was found last, for "đi tới đi"
        self._way: tuple[str, str, float] | None = None  # (tool, query, when) of a walk that something stood in the way of
        self._topic: tuple[str, float] | None = None  # (thing, when) that was named last in the talk, for "ở đâu?"
        self._talk: deque[tuple[float, str]] = deque(maxlen=12)  # (when, words) of the person and the robot
        self.named: tuple[str, ...] = ()  # the last things that a tool was started for
        self.in_doubt = False  # a word of this turn may be missing
        self._clear = False    # the last granted task was ordered in clear words, so it may replace a running one
        self._query: str | None = None  # what to look for, where the words say more than the model's query
        self._walk: movement.Walk | None = None  # what the robot has asked about before it takes steps
        self._moving = 0      # movement tools that run now
        self._moved_at = float("-inf")
        self._changed = asyncio.Event()
        self._open: tuple[str, float] | None = None  # (question, when) that only a look answers: "sau lưng bạn ấy" says where
        self._look_at: str | None = None  # the side that this look needs first
        self._turn_view = None  # the handler of turn_view
        self._search: tuple[str, str] | None = None  # (tool, query) of the task that runs now
        self._then: tuple[str, str] | None = None  # (tool, thing) that the person ordered for afterwards
        self._side_asked = 0, float("-inf")  # how often "quay sang bên nào?" was asked in a row, and when
        self._thing_asked = ""  # the last question whether this thing is meant

    @classmethod
    def for_controller(cls, controller, *, local_turns: bool = False) -> CameraConsent:
        return cls(
            on_grant=controller.hold_permit,
            on_stop=controller.stop_captures,
            on_view_changed=getattr(controller, "clear_active_image", None),
            local_turns=local_turns,
        )

    async def notify_view_changed(self) -> None:
        if self._on_view_changed is None:
            return
        res = self._on_view_changed()
        if inspect.isawaitable(res):
            await res

    def attach(self, llm) -> None:
        """Listen to the Realtime service itself.

        Pipecat's user aggregator consumes transcription frames, so a processor
        placed before it never sees them.
        """
        llm.set_transcript_observer(self.observe)

        @llm.event_handler("on_conversation_item_created")
        async def on_conversation_item_created(service, item_id, item):
            if getattr(item, "role", None) == "user" and any(
                content.type == "input_audio" for content in (item.content or [])
            ):
                self.bind_item(item_id)

    def open_turn(self, *, merged: bool = False) -> None:
        """The person started speaking: nothing said before counts any more.

        merged: the same utterance goes on and will be transcribed again as a whole, so what
        it may answer stays.
        """
        if merged and self._walk is not None and self._walk.answer == self._turn:
            self._walk.answer = None
        self._turn += 1
        if self._item:
            self._old_items = [*self._old_items[-15:], self._item]
        self._item = None
        self._text = None
        self._used = self.in_doubt = False
        if not merged:
            self._reply, self._next_reply = self._next_reply, None
        self._wake()
        if self._on_stop:
            self._on_stop()

    def revoke(self) -> None:
        """The operator stopped this turn; it may not reach the camera any more."""
        self._walk = None
        self._used = True
        self._wake()
        if self._on_stop:
            self._on_stop()

    def bind_item(self, item_id: str | None) -> None:
        """Remember which audio item is this turn, so a late transcript is not mixed in."""
        if item_id and self._item is None and item_id not in self._old_items:
            self._item = item_id

    def observe(self, text: str, item_id: str | None = None) -> None:
        """Take one final transcript; partial text may still end in a refusal."""
        if not text.strip():
            return
        if item_id and item_id in self._old_items:
            logger.info("Camera consent ignored a transcript from an earlier turn")
            return
        if self._text is not None and item_id != self._item:
            self.open_turn()
        self._item = item_id or self._item
        self._text = _normalise(text)
        self._heard_at = time.monotonic()
        self._remember(text)
        self._keep_question(text)
        if self._walk is not None and self._walk.turn != self._turn:
            if self._walk.answer not in (None, self._turn):
                self._walk = None  # only the next thing that is said answers the question
            else:
                self._walk.answer = self._turn
        self._wake()

    def _keep_question(self, text: str) -> None:
        if self._side_to_look(text):
            return  # A follow-up changes the direction, keeping the original question.
        if requests_look(text):
            self._open = text, time.monotonic()
        elif is_withdrawal(text) or clear_order(text) or requests_task(text):
            self._open = None  # something new

    @property
    def open_question(self) -> str | None:
        """The last question about what can be seen, for a minute and until another order."""
        return self._open[0] if self._open is not None and time.monotonic() - self._open[1] <= FOUND_S else None

    def _side_to_look(self, text: str) -> str | None:
        """"Sau lưng bạn ấy", "còn bên trái thì sao" after "đếm xem có mấy người": where to look for the answer. "Quay trái đi" is an order."""
        if self.open_question is None or self.in_doubt or self.asked_walk or self._lost is not None and self._lost[2] > self._open[1]:
            return None
        said = re.sub(r"\b(?:còn|vậy|thế|sao|đi|cơ|mới)\b", " ", _normalise(text))
        if movement.turn_side(text) or not only_a_side(said, ""):
            return None
        return {"bên trái": "left", "bên phải": "right"}.get(side_of(said), "back")

    def _question_look_side(self, text: str) -> str | None:
        """Direct side to turn to before looking ('Bên phải có cái gì ấy?', 'Anh ở đằng sau em ấy').
        Returns None when an object precedes the direction ('cái ghế bên phải màu gì?') or when it refers to the user's/table's side."""
        if self.in_doubt or self.asked_walk or about_bodies(text) or movement.turn_side(text):
            return None
        said = _OTHER_SIDE.sub(" ", _normalise(text))
        if _NOT_PRESENT.search(said) or re.search(r"\b(?:dấu|số|chữ|cột|dòng|trang|vế)\b", said):
            return None
        matches = list(_SEEN_SIDE.finditer(said))
        if not matches:
            return None
        last = matches[-1]
        if re.match(r"^(?:sang|qua|quay|xoay|rẽ)\b", last.group(0)):
            return None
        clause_start = max(said.rfind(sep, 0, last.start()) for sep in (",", ".", "!", "?", "…", ";")) + 1
        prefix_words = re.findall(r"\w+", said[clause_start:last.start()])
        allowed_prefix = frozenset(
            "à ừ ừm ờ ơ dạ vâng này ơi bạn em robot r1 cho hỏi thử xem coi nhìn ngó dòm quan sát chụp "
            "còn thế vậy giờ bây hiện ở nằm phía bên đằng hướng mình tôi tớ anh chị cô chú bác đang đứng ngồi".split()
        )
        if not set(prefix_words) <= allowed_prefix:
            return None
        after = said[last.end():]
        if re.match(r"^\s*(?:dấu|số|chữ|cột|dòng|trang|vế)\b", after):
            return None
        found = side_of(last.group(0))
        return {"bên trái": "left", "bên phải": "right", "sau lưng": "back"}.get(found) if found else None

    def _remember(self, text: str) -> None:
        self._talk.append((time.monotonic(), _normalise(text)))
        thing = thing_named(text)
        if thing is not None:
            self._topic = (thing, time.monotonic()) if thing else None

    @property
    def topic(self) -> str | None:
        """The thing that was named last in the talk, when it is certain which one."""
        return self._topic[0] if self._topic is not None and time.monotonic() - self._topic[1] <= FOUND_S else None

    def _talked_of(self, query: str, *, before: bool = False) -> bool:
        """The model may know from the talk what "nó" is; then the talk has the word. `before`: before the words of this turn."""
        words, now = _plain(_things(query)) - _plain(_COLOURS), time.monotonic()
        return bool(words) and any(now - at <= FOUND_S and words <= _plain(re.findall(r"\w+", said)) and not (before and at >= self._heard_at)
                                   for at, said in self._talk)

    def perhaps_to(self, text: str) -> str | None:
        return perhaps_to(text, self.named)

    def note_assistant(self, text: str) -> None:
        """An offer to look makes a bare "ừ" in the following turn a real answer."""
        if text.strip() and self._cut:
            whole, _ = self._cut
            said = " ".join(re.findall(r"\w+", text.lower()))
            if whole and said and (whole.startswith(said) or said.startswith(whole)):
                self._cut = None
                return  # Playback already decided what was heard; this callback may be late.
        text = lines.back(text)
        if text.strip():
            self._remember(text)
        self._walk_heard(text)
        if not _OFFER.search(_normalise(text)):
            return
        if self._text is None:  # the person already started the answering turn
            self._reply = self._reply or "yes"
        else:
            self._next_reply = self._next_reply or "yes"

    def note_local_assistant(self, user_text: str, assistant_text: str) -> None:
        """Record a KB002 reply so a look offer ('Bạn muốn mình nhìn thử không?') unlocks 'Có' on the next turn."""
        plain_offer = _normalise(lines.back(assistant_text))
        if _OFFER.search(plain_offer) and user_text and user_text.strip():
            self.note_assistant(assistant_text)
            norm_user = _normalise(user_text)
            if not is_refusal(norm_user) and not is_withdrawal(norm_user):
                self._open = norm_user, time.monotonic()

    def cut_off(self, heard: str | None, whole: str = "") -> None:
        """The robot was interrupted: an offer that nobody heard cannot be accepted. None: it says the rest after all."""
        self._cut = None if heard is None else (" ".join(re.findall(r"\w+", whole.lower())), heard)
        if heard is not None and self._walk is not None and self._walk.is_asked_in(whole):
            # Cut before the direction and the distance were said: a yes to that is a yes to nothing.
            self._walk.heard = self._walk.is_asked_in(heard)
        if heard is not None:
            self._next_reply = "yes" if _OFFER.search(_normalise(heard)) else None

    def _walk_heard(self, text: str) -> None:
        walk = self._walk
        if walk is None or not text.strip():
            return
        if walk.is_asked_in(text):
            walk.heard, walk.at = True, time.monotonic()
        elif walk.heard and "?" in text:
            self._walk = None  # the robot has asked something else since: a yes is for that

    @property
    def asked_walk(self) -> bool:
        return self._walk is not None and time.monotonic() - self._walk.at <= movement.ANSWER_S

    @property
    def expects_move(self) -> bool:
        """The next words probably say how to move: yes to a walk, or "quay phải" after "quay trái"."""
        return self.asked_walk or not self._moving and time.monotonic() - self._moved_at <= movement.ANSWER_S

    @property
    def body_runs(self) -> bool:
        """A turn, a walk of any kind, a search or the pointing after it goes on."""
        return bool(self._moving) or self._search is not None

    def stops_body(self, text: str, *, goes_on: bool = False) -> bool:
        """These words are a stop, and there is something to stop. `goes_on`: the arm may still be up after the result of its task. Once
        nothing runs any more and the robot has asked something, "thôi" is the answer to that."""
        if not movement.stops(text):
            return False
        return self.body_runs or (goes_on or self.expects_move) and not (self.asked_walk or self.asked_where or self.way_blocked)

    def _agrees_to_walk(self, text: str, turns: tuple = ()) -> bool:
        walk = self._walk
        return (self.asked_walk and walk.heard and walk.turn != self._turn and walk.answer in (self._turn, *turns)
                and not self.in_doubt and walk.agreed(text))

    @property
    def way_blocked(self) -> bool:
        return self._way is not None and time.monotonic() - self._way[2] <= self._ttl_s

    def _goes_on(self, text: str) -> bool:
        """The person says that the way is free, or tells the robot to go on. Never read out of half a sentence."""
        said = _normalise(text)
        return (self.way_blocked and not self.in_doubt and len(said.split()) <= 12 and bool(_WAY_FREE.search(said)) and not _WAY_NOT_FREE.search(said)
                and not is_withdrawal(said) and not _NOT_AN_ORDER.search(said) and not _is_question(said) and clear_order(said) is None)

    def _to_the_found(self, text: str) -> str | None:
        """The thing that "đi tới đi" means. On 2026-12-24 the robot had just pointed at it and offered to walk half a metre."""
        if self._found is None or time.monotonic() - self._found[1] > FOUND_S or self.asked_walk or self.in_doubt or not self._local_turns:
            return None
        return self._found[0] if movement.to_it(text) else None

    def expected(self, text: str) -> tuple[str, dict] | None:
        """(tool, arguments) when these words answer what the robot has just asked."""
        if self._agrees_to_walk(text, (None,)):  # observe() gets the words a moment later
            return self._walk.tool, self._walk.arguments
        if self._goes_on(text):
            return self._way[0], {"query": self._way[1]}
        if thing := self._to_the_found(text):
            return "approach_object", {"query": thing}
        if self._side_to_look(text):
            return "inspect_camera", {}
        if place := self.follow_up(text):
            return place[0], {"query": place[1]}
        if self._local_turns and not self.in_doubt and not self.asked_walk and (thing := self.topic) and asks_for_it(text):
            return "find_and_point", {"query": thing}
        return None

    def object_order(self, text: str) -> tuple[str, dict] | None:
        """Resolve an exact object command from the final transcript or its pending question."""
        text = _normalise(text)
        if self._used or self._text != text or self.in_doubt or is_withdrawal(text):
            return None
        if expected := self.expected(text):
            return expected if expected[0] in TASK_TOOLS else None
        said = counted(text)
        if both := sequel(said):
            said = both[0]
        tool = clear_order(said)
        if tool not in TASK_TOOLS:
            return None
        if _is_question(said) or side_of(said):
            return None
        query = _wanted_thing(said, tool)
        # A valid sentence can still contain a misheard object. Let the model
        # propose a target when the words do not match the local vocabulary.
        if query and _known(query):
            return tool, {"query": query}
        return None

    def _wake(self) -> None:
        self._changed.set()
        self._changed = asyncio.Event()

    def note_lost(self, tool: str, query: object, *, ordered: bool = False) -> None:
        """This thing was not found, or its order was not carried out: "bên phải ấy" is about it now."""
        if tool in TASK_TOOLS and isinstance(query, str) and _names_a_thing(_SIDE_AT_END.sub("", _normalise(query))):
            self._lost = tool, query, time.monotonic(), ordered

    @property
    def asked_where(self) -> bool:
        return self._lost is not None and time.monotonic() - self._lost[2] <= self._ttl_s

    @property
    def searching(self) -> bool:
        return self._search is not None

    def _open_search(self, tool: str) -> str | None:
        """What this tool did not find. A walk goes on only when it was really ordered, not when the robot asked back."""
        if not self.asked_where:
            return None
        lost_by, query, _, ordered = self._lost
        return query if tool == "find_and_point" or lost_by == tool and ordered else None

    def _asked_back(self, tool: str) -> bool:
        again, at = self._again or (None, 0.0)
        return again == tool and time.monotonic() - at <= self._ttl_s

    def follow_up(self, text: str) -> tuple[str, str] | None:
        """(tool, query) when the person only says where the thing is, or yes to "do you mean this thing?"."""
        if self._search is not None and not self.in_doubt and not is_withdrawal(text) and movement.turn_side(text) is None:
            tool, query = self._search  # "quay lại mà nhìn" while it still looks around
            if movement.looks_back(text) or only_a_side(text, query):
                return tool, with_side(query, side_of(text) or "sau lưng")
        if not self.asked_where or is_withdrawal(text):
            return None
        tool, query = self._lost[:2]
        if self._asked_back(tool) and agrees(text):
            return tool, query
        if self._open_search(tool) and (only_a_side(text, query) or movement.looks_back(text)):
            return tool, with_side(query, side_of(text) or "sau lưng")
        return None

    def _wants_pointing(self, text: str, query: str, lost: str | None) -> bool:
        """No order in so many words, but about this thing: its name, more about one not found, or the answer to a question."""
        if _NOT_AN_ORDER.search(text) or _taken_back(_clauses(text)) or _is_question(text) or orders(text, "approach_object"):
            return False
        if self._reply == "any" or _same_thing(text, query):
            return True
        # Never the same question twice.
        return bool(lost) and (bool(side_of(text) or _PLACE.search(text)) or self._asked_back("find_and_point") and _same_thing(lost, query))

    def _judge_task(self, text: str, tool: str, query: str) -> str:
        """Looking and pointing start on the words alone. A walk needs its order, or a yes to the robot's question."""
        place = self.follow_up(text)
        if place and place[0] == tool and (self._search is not None or movement.looks_back(text)):
            self._query, self._clear, self._again, self._lost = place[1], True, None, None
            return GRANTED
        if tool == "approach_object" and (thing := self.perhaps_to(text)):
            marker = _SMALL_WORD.match(text)
            if marker and marker[1] != "từ" and self._talked_of(thing, before=True) and not self.in_doubt:
                self._query, self._clear, self._again, self._lost = thing, True, None, None
                return GRANTED
            query = thing
        whole, text, then = text, counted(text), sequel(text)
        if then:
            text, self._then = then[0], then[1:]
        if tool == "find_and_point" and _approach_instead(text, query):
            return UNCLEAR
        if text != whole and (thing := _wanted_thing(text, tool)) and not _same_thing(text, query):
            self._query = query = thing  # the model took the other one
        point, lost, side = tool == "find_and_point", self._open_search(tool), side_of(text)
        asked = self._asked_back(tool)
        agreed = asked and agrees(text)
        ordered = orders(text, tool)
        named = _names_a_thing(query)
        go = named and (ordered or agreed)
        if lost and (only_a_side(text, lost) or point and ordered and not named):
            self._query, go, ordered = with_side(lost, side), True, True
        elif point and not go:
            # Not `ordered`: "cái ghế đâu rồi?" may be about the task that runs, so it does not replace it.
            go = named and asks_where(text, query) or (named or self._reply == "any") and self._wants_pointing(text, query, lost)
        if point and not go and asks_for_it(text):  # "ở đâu?" after "trong phòng có mấy cái ghế"
            thing = query if named and self._talked_of(query) else self.topic
            if thing and (not named or thing == query or _same_thing(thing, query)):
                self._query, go = thing, True
        if go and not named and not self._query and not side_of(query):
            go = False  # whoever made it: "ở đâu" was searched for on 2026-12-24 and "found" on the floor
        if go and not (self.in_doubt and not point and not agreed):
            side = side or (side_of(lost) if lost and agreed else None)
            if not lost:
                side = ordered_side(text)  # the model may call it "cái ghế" only, and the robot then takes the one in front
            if side and not self._query and not side_of(query):
                self._query = with_side(query, side)
            self._again = self._lost = None
            self._clear = bool(ordered or agreed)
            return GRANTED
        if asked and _NO.search(text) and len(text.split()) <= 4:
            self._again = self._lost = None
            return REFUSED
        self._again = tool, time.monotonic()  # the robot asks back, so that a plain yes is an answer
        self._walk = None  # to this question
        self.note_lost(tool, query)
        return UNCLEAR

    def _judge(self, task: bool, tool: str, query: str) -> str:
        text, self._query, self._clear, self._look_at, self._then = self._text or "", None, False, None, None
        if is_refusal(text) or (self._local_turns and is_withdrawal(text)):
            self._again = self._lost = self._walk = self._way = None
            return REFUSED
        if tool in MOVE_TOOLS:
            return self._judge_move(text, tool)
        if task and self._way is not None and tool == self._way[0] and self._goes_on(text):
            self._query, self._clear, self._again, self._lost, self._way = self._way[1], True, None, None, None   # the same thing, whatever the model calls it
            return GRANTED
        if tool == "approach_object" and (thing := self._to_the_found(text)):
            self._query, self._clear, self._again, self._lost = thing, True, None, None
            return GRANTED
        if task and self._local_turns:
            return self._judge_task(text, tool, query)
        if not task and (side := self._side_to_look(text)):
            self._look_at = side
            return GRANTED
        if (requests_task if task else requests_look)(text):
            self._clear = task
            if not task and (side := self._question_look_side(text)):
                self._look_at = side
                if self.open_question is None:
                    self._open = text, time.monotonic()
            return GRANTED
        if self._reply and _NO.search(text) and len(text.split()) <= 4:
            return REFUSED
        if _taken_back(_clauses(text)):
            return UNCLEAR
        if self._reply == "any" or (self._reply and (_YES.search(text) or agrees(text))):
            if not task and self._look_at is None and self.open_question:
                self._look_at = self._question_look_side(self.open_question)
            return GRANTED
        return UNCLEAR

    def _judge_move(self, text: str, tool: str) -> str:
        if movement.cannot(text):
            return UNCLEAR
        if tool == "turn_view":
            if self._side_to_look(text) or self.follow_up(text):
                return UNCLEAR  # it says where the thing is that was not found
            return GRANTED if movement.turn_side(text, clear=False) or only_a_side(text, "") and not movement.turn_side(text) else UNCLEAR
        if self._to_the_found(text):
            return UNCLEAR  # not half a metre ahead, but to that thing
        if self._agrees_to_walk(text) and self._walk.tool == tool:  # a yes is good for what was asked, not for another movement
            return GRANTED
        if self._walk is not None and self._walk.answer == self._turn and movement.says_no(text) and not movement.order(text):
            self._walk = None
            return REFUSED
        return UNCLEAR

    def _ask_to_walk(self, arguments: dict, tool: str = "walk_straight") -> str:
        """The question before every walk and every circle. What was asked is kept, not what the model says later."""
        if self._walk is not None and self._walk.turn == self._turn:
            return self._walk.question  # called twice for one order
        if tool == "turn_circle":
            side = movement.circle_order(self._text or "") or ("right" if arguments.get("direction") == "right" else "left")
            self._walk = movement.Circle(side, 0., self._turn, time.monotonic())
            self._again = self._next_reply = None
            return self._walk.question
        direction, metres = movement.walk_order(self._text or "") or (arguments.get("direction"), None)
        if direction not in movement.LIMITS_M:
            direction = "backward" if str(direction).startswith(("back", "lùi")) else "forward"
        metres = movement.clamped(direction, arguments.get("distance_m") if metres is None else metres)
        self._walk = movement.Walk(direction, metres, self._turn, time.monotonic())
        self._again = self._next_reply = None  # a yes is for this question now
        return self._walk.question

    def lets_robot_prepare(self, said: str) -> bool:
        """These words are enough to take the picture, though the server's may still be on their way: a stop of the operator, a look that this turn has
        had and words that take it back forbid it here, too. What is seen may only be told after lets_robot_look()."""
        text = _normalise(said)
        return bool(text.strip()) and not self._used and self._text in (None, text) and not (is_refusal(text) or is_withdrawal(text))

    async def lets_robot_look(self, said: str) -> bool:
        """KB002 has understood that these words ask for a look, and the picture stays on the robot. Words that take it back, a stop of the
        operator and a turn that is over forbid that as well. The permission is not spent: a picture that is sent away needs it still."""
        text, end = _normalise(said), time.monotonic() + self._wait_s
        while self._text != text and (left := end - time.monotonic()) > 0:  # KB002 has the words of this turn a moment earlier
            try:
                await asyncio.wait_for(self._changed.wait(), left)
            except TimeoutError:
                break
        return bool(text.strip()) and self._text == text and not self._used and time.monotonic() - self._heard_at <= self._ttl_s and not (
            is_refusal(text) or is_withdrawal(text))

    def spend(self) -> None:
        """The robot has answered from its own look: this turn has had its picture."""
        self._used = True

    async def authorize(self, *, task: bool = False, tool: str = "", query: str = "") -> str:
        """Decide one tool call, waiting briefly for a transcript still in flight."""
        turn = self._turn
        deadline = time.monotonic() + self._wait_s
        while self._text is None and not self._used and turn == self._turn:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                await asyncio.wait_for(self._changed.wait(), remaining)
            except TimeoutError:
                break
        if (
            turn != self._turn
            or self._used
            or self._text is None
            or time.monotonic() - self._heard_at > self._ttl_s
        ):
            return NO_REQUEST
        verdict = self._judge(task, tool, query)
        if verdict == GRANTED and tool != "turn_view":  # "quay trái rồi tìm cái ghế" are two things
            self._used = True
        return verdict

    def _short_failure(self, value: dict, query: str) -> dict:
        """One short question. On 2026-12-24 the model turned a text for the log into four sentences with examples."""
        said = str(value.get("answer") or "")
        if value.get("status") == "failed" and (not said or _FOR_THE_LOG.search(said)):
            name = _SIDE_AT_END.sub("", query)
            said = f"Mình chưa tìm được {name if 0 < len(name.split()) <= 6 else 'món đó'}. Bạn muốn mình tìm lại không?"
            self._again = "find_and_point", time.monotonic()  # a plain "ừ" starts it
        if not said:
            return value
        return {**value, "answer": said, "guidance": f"{inner_text.SAY_IT} Không thêm ví dụ."}

    def gate(self, tools: list) -> list:
        """Rebuild camera-backed tools so their handler runs only when authorized."""
        from pipecat.adapters.schemas.function_schema import FunctionSchema

        self._turn_view = next((tool.handler for tool in tools if tool.name == "turn_view"), None)
        # of the assistant: why no circle is possible here. The model may call walk_straight for it too, so every movement tool knows it.
        refusal = next((getattr(tool.handler, "refusal", None) for tool in tools if tool.name == "turn_circle"), None)
        return [
            FunctionSchema(
                name=tool.name,
                description=tool.description,
                properties=tool.properties,
                required=tool.required,
                handler=(partial(self._gated_move, refusal=refusal) if tool.name in MOVE_TOOLS else self._gated)(tool.handler, tool=tool.name),
            )
            if tool.name in LOOK_TOOLS | TASK_TOOLS | MOVE_TOOLS and tool.handler is not None
            else tool
            for tool in tools
        ]

    def _gated_move(self, handler, *, tool: str, refusal=None):
        async def run(params) -> None:
            verdict = await self.authorize(tool=tool)
            text = self._text or ""
            if verdict == GRANTED:
                if tool != "turn_view":
                    params.arguments, self._walk = self._walk.arguments, None  # one yes is one walk
                elif side := movement.turn_side(text, clear=False):
                    params.arguments = {**params.arguments, "side": side}
                logger.info("Movement granted: {} {}", tool, params.arguments)
                self._moving += 1
                try:
                    await handler(params)
                finally:
                    self._moving -= 1
                    self._moved_at = time.monotonic()
                    await self.notify_view_changed()
                return
            status, guidance, answer = _RESULTS[verdict]
            if verdict == UNCLEAR and movement.cannot(text):
                status, guidance, answer = "not_possible", inner_text.SAY_IT, sayings.pick(sayings.LAP)
            elif (verdict == UNCLEAR and tool == "walk_straight" and not movement.walk_order(text)
                  and (thing := destination(text) or self.perhaps_to(text))):
                guidance, answer = f'Người dùng muốn bạn đi tới một vật. Gọi approach_object với query "{thing}".', None
            elif verdict == UNCLEAR and (thing := self._to_the_found(text)):
                guidance, answer = f'Người dùng muốn bạn đi tới vật vừa tìm thấy. Gọi approach_object với query "{thing}".', None
            elif verdict == UNCLEAR and (movement.circle_order(text) or tool == "walk_straight"
                                         or tool == "turn_circle" and not movement.order(text) and not movement.cannot(text)):
                guidance, answer = inner_text.SAY_IT, self._ask_to_walk(params.arguments, "turn_circle" if movement.circle_order(text) else tool)
                asked = self._walk
                if asked.tool == "turn_circle" and refusal is not None and (cannot := await refusal()):
                    if self._walk is asked:
                        self._walk = None   # nothing was asked, so a later yes starts nothing
                    logger.info("Circle refused before the question: {}", cannot.get("status"))
                    await params.result_callback({**cannot, "ok": False, "guidance": inner_text.SAY_IT})
                    return
            elif verdict == UNCLEAR and self._side_to_look(text):
                guidance, answer = "Người dùng nói chỗ cần nhìn để trả lời câu hỏi vừa rồi. Gọi inspect_camera ngay, công cụ tự quay sang đó.", None
            elif verdict == UNCLEAR:
                place = self.follow_up(text)
                guidance, answer = ((f'Người dùng nói chỗ của vật chưa tìm thấy. Gọi {place[0]} với query "{place[1]}".', None) if place else
                                    (inner_text.SAY_IT, self._which_side()))
            logger.info("Movement not started: {} {}", tool, verdict)
            await params.result_callback(inner_text.result(status, guidance, answer))

        return run

    def _which_side(self) -> str:
        """Never the same question twice in a row: the later ones name what can be said."""
        count, at = self._side_asked
        count = count if time.monotonic() - at <= self._ttl_s else 0
        self._side_asked = count + 1, time.monotonic()
        return sayings.WHICH_SIDE[min(count, len(sayings.WHICH_SIDE) - 1)]

    def _which_thing(self, tool: str, query: str) -> str:
        """The question before an order that is not certain. A noise after it does not make it forget the thing."""
        act = "đi tới" if tool == "approach_object" else "tìm và chỉ vào"
        if not _names_a_thing(query) and self.asked_where and self._lost[0] == tool:
            query = self._lost[1]
        if not _names_a_thing(query):
            return f"Bạn muốn mình {act} vật nào?"
        question = f"Bạn muốn mình {act} {query} đúng không?"
        if question == self._thing_asked:
            self._thing_asked = ""
            return f"Mình {act} {query} nha, bạn nói ừ là mình làm liền?"
        self._thing_asked = question
        return question

    def ask_back(self, tool: str, thing: str) -> str:
        """An order whose thing was perhaps misheard: the question about it, and a plain yes starts it."""
        self.note_lost(tool, thing, ordered=True)
        self._again = tool, time.monotonic()
        return self._which_thing(tool, thing)

    def _and_then(self, value: object, then: tuple[str, str]) -> object:
        """The first of two orders is over. The second one is not forgotten: a plain yes starts it."""
        if not isinstance(value, dict) or not value.get("answer") or value.get("status") in _NO_MORE:
            return value
        tool, thing = then
        self.note_lost(tool, thing, ordered=True)
        self._again = tool, time.monotonic()
        act = "đi tới" if tool == "approach_object" else "chỉ"
        return {**value, "answer": f"{value['answer']} Còn {thing}, giờ mình {act} luôn nha?"}

    async def _turned_there(self, params) -> bool:
        """The open question is about another side: turn there, then the look goes on. False: it did not turn, and that is the result."""
        side, question, turn, came = self._look_at, self.open_question, self._turn, []

        async def keep(value, **_):
            came.append(value)
        first = copy.copy(params)
        first.function_name, first.arguments, first.result_callback = "turn_view", {"side": side}, keep
        self._moving += 1
        try:
            await self._turn_view(first)
        finally:
            self._moving -= 1
            self._moved_at = time.monotonic()
        value = came[-1] if came and isinstance(came[-1], dict) else {"status": "failed", "answer": inner_text.NOT_HEARD}
        await self.notify_view_changed()
        if value.get("status") != "completed" or turn != self._turn:  # something else was said meanwhile
            await params.result_callback(value)
            return False
        self._open = question, time.monotonic()
        where = {"left": "bên trái bạn", "right": "bên phải bạn"}.get(side, "một phần phía sau bạn")
        params.arguments = {**params.arguments, "question": question, "where": where}
        return True

    def _gated(self, handler, *, tool: str):
        task = tool in TASK_TOOLS

        async def run(params) -> None:
            query = params.arguments.get("query", "") if task and self._local_turns else ""
            verdict = await self.authorize(task=task, tool=tool, query=query)
            if verdict != GRANTED:
                logger.info("Camera tool refused: {}", verdict)
                status, guidance, answer = _RESULTS[verdict]
                if task and self._local_turns and verdict == UNCLEAR:
                    part = counted(self._text or "")
                    if then := sequel(part):
                        part = then[0]
                    if tool == "find_and_point" and (thing := _approach_instead(part, query)):
                        answer = None
                        guidance = (
                            f'Người dùng muốn bạn đi tới vật đó, không phải chỉ tìm và chỉ. Gọi approach_object với query "{thing}" ngay.'
                        )
                    else:
                        if tool == "approach_object" and (thing := self.perhaps_to(self._text or "")):
                            query = thing
                        answer = self._which_thing(tool, query)
                        guidance = (f"{inner_text.SAY_IT} Không đưa thêm lựa chọn khác. "
                                    "Khi người dùng đồng ý thì gọi lại đúng công cụ này.")
                await params.result_callback(inner_text.result(status, guidance, answer))
                return
            if self._look_at and self._turn_view is not None and not await self._turned_there(params):
                return
            if self._on_grant:  # before anything else can wait
                self._on_grant()
            if task:
                if self._query and _normalise(self._query) != _normalise(query):
                    logger.info("Looking for {!r} instead of {!r}: the words say where", self._query, query)
                    query = self._query
                params.arguments = {**params.arguments, **({"query": query} if self._query else {}), "clear_order": self._clear}
                self._way = self._found = None
                then, self._then = self._then, None
                if _names_a_thing(query):
                    self.named = (*self.named[-3:], _SIDE_AT_END.sub("", query))
                    self._topic = self.named[-1], time.monotonic()
                deliver = params.result_callback

                async def result(value, **kwargs):
                    status = value.get("status") if isinstance(value, dict) else None
                    if status == "found" and tool == "find_and_point" and _names_a_thing(query):
                        self._found = _SIDE_AT_END.sub("", query), time.monotonic()
                    if status == "blocked":
                        self._way = tool, query, time.monotonic()
                    if status == "needs_clarification":
                        self._next_reply = "any"
                    if self._local_turns and (status in _NOT_DONE or status == "failed" and tool == "find_and_point"):
                        self.note_lost(tool, query, ordered=True)  # an approach that failed may have been stopped by the operator
                        if tool == "find_and_point":
                            value = self._short_failure(value, query)
                    if then:
                        value = self._and_then(value, then)
                    await deliver(value, **kwargs)

                params.result_callback = result
                self._search = search = tool, query
                try:
                    await allowed(params)
                finally:
                    if self._search is search:
                        self._search = None
                    await self.notify_view_changed()
                return
            await allowed(params)

        async def allowed(params) -> None:
            mark = authorized_call.set(getattr(params, "tool_call_id", None))
            try:
                await handler(params)
            finally:
                authorized_call.reset(mark)

        return run
