"""Does this sentence ask how many people or fingers are there, now or a moment ago? Fixed rules, no model.

    read(said, last=None) -> Ask(when, unit) or None        `said` is router.normal(text), `last` the unit that was counted last

    when    now     a look is asked for, which is also the permission for one picture
            past    the number of an earlier look, no picture
            first   the number of the first look
    unit    người, ngón, số for "đây là số mấy?", or None when the sentence asks to count and does not say what

A question about other people ("nhà bạn có mấy người", "lớp có 28 bạn nghỉ 3 còn mấy bạn") or with a description ("mấy người mặc
áo đỏ") is none: a wrong look takes a picture nobody asked for, a missed one costs a second question.
"""
import re
from typing import NamedTuple

from .numbers_vi import find


class Ask(NamedTuple):
    when: str
    unit: str | None


_HOW_MANY = r"(?:mấy|bao nhiêu|nhiêu)"
_FINGER = r"ngón(?: tay)?"
_PEOPLE = r"(?:người|đứa|bạn|khách|em bé|bé|cháu|nhóc|trẻ con|con nít|mống|mạng)"
_CROWD = r"(?:mọi người|tụi nhỏ|tụi mình|tụi con|tụi em|bọn mình|bọn nhỏ|cả nhà)"
# Words that carry no other request. A sentence made of these and a count is plain.
_FILL = frozenset("""à ạ á ơi ờ ừ ừm dạ vâng này nè đây đó đấy kia nha nhé nhá nhỉ vậy thế hả hở đi với giùm dùm giúp hộ cho cái coi xem thử lại nào
    mới nữa rồi giờ bây hiện tại thì là có được không hông hong chưa em con cháu anh chị cô chú bác ông bà bạn mình tôi tui tớ robot r1 người ta
    hết thảy tất cả tổng cộng cả kể đang đứng ở trước mặt trong khung hình xung quanh quanh nhìn thấy đếm mấy bao nhiêu nhiêu ngón tay giơ xòe xoè
    duỗi đưa lên ra gần đố biết đoán hãy làm ơn phiền chỗ phòng đủ thật sự thực tế bên cạnh cùng nhau một chút xíu tí đứa khách nhóc mạng mống trẻ
    mọi tụi nhỏ bọn nhà bé luôn đúng ý mà thôi ai đông vắng lắm quá hỏi các mau nhanh lên hộ nhờ và rứa hè ni ngó chìa máy ảnh tay mở số dì ấy đoán chắc phải thử còn""".split())
_PAST = re.compile(r"\b(?:(?:lúc|hồi|khi|vừa|ban) nãy|nãy(?: giờ)?|lúc trước|lần trước|hồi trước|trước đó|(?:lúc|lần|hồi) đầu(?: tiên)?|lần nhìn trước)\b")
_FIRST = re.compile(r"\b(?:lúc|lần|hồi) đầu\b|\bđầu tiên\b")
_TURN = re.compile(r"\b(?:à không|ý là|nhầm|thôi)\s+(?=(?:\w+ ){0,2}?(?:đếm|coi|xem|nhìn)\b)")  # "đếm người à không đếm ngón tay"
_NO = re.compile(r"\b(?:đừng|khỏi|chớ|không cần|chưa cần|không muốn|không được|không cho|chẳng cần|cấm|(?<!đông )(?<!vắng )không)\b(?: \w+){0,3}? (?:đếm|nhìn|coi|xem|chụp)\b"
                 r"|\b(?:thôi|khỏi)$|\bthôi (?:khỏi|không|đừng)\b")
_ELSE = re.compile(r"\bđếm (?:số(?! ngón)|từ|đến|tới|ngược|cừu|sao|tiền|nhịp|bước)\b|\b(?:mấy|người|bạn) ơi\b(?=.*\b(?:lên|lại) đây\b)|\bmấy bạn ơi\b|\b(?:lên|lại) đây\b"
                   r"|\bngười bạn\b|\bmấy bạn\b(?= (?:học|chơi|đi|làm|muốn|có))")
_OWN = re.compile(r"(?<!mặt )(?<!quanh )(?<!cạnh )\b(?:bạn|robot|mình|tôi|tui|em|con) có " + _HOW_MANY + r"\b")  # friends, fingers one owns
_SHOWN = re.compile(r"\b(?:chìa|giơ|xòe|xoè|duỗi|đưa|thấy|đếm|coi|xem|nhìn|đang|đây|nè|này)\b")
_STILL_SHOWN = re.compile(r"\b(giơ|xòe|xoè|duỗi) còn\b|\bcòn (?=giơ|xòe|xoè|duỗi\b)")
_HERE = re.compile(r"\b(?:ở đây|bên ni|đây|đứng|trước mặt|xung quanh|quanh đây|trong khung|khung hình|trong phòng|thấy|coi|xem|nhìn|đếm|đó|này|nè|hiện tại|bây giờ|giờ|hết thảy"
                   r"|tất cả|tổng cộng)\b")
_ANYONE = re.compile(r"\bcó (?:ai|người nào|người)(?: (?:ở đây|đây|đó|ở đó|trước mặt|trước mặt bạn|xung quanh|nào|khác))* ?(?:không|hông|hong|chưa|hả)?$")
_HANDS = re.compile(r"\b(?:(?:một|hai|cả hai|1|2) )?(?:bàn )?tay(?: của (?:mình|tôi|tui|tớ|em|con|cháu|anh|chị|cô|chú|bác))?\b")  # "giơ hai tay" is no sum
_AGAIN = re.compile(r"\b(?:nhìn|đếm|coi|xem|thử|kiểm tra) lại\b(?= (?:đi|coi|xem|giúp|giùm|dùm|nha|nhé|nào|lần nữa|thử|cho)\b|$)")
_WHICH_NUMBER = re.compile(r"\bsố (?:mấy|gì|nào|bao nhiêu)\b|\b(?:mấy|bao nhiêu) (?:đây|nè|này)$|\bđọc (?:\w+ ){0,3}?số\b")
_ON_PAPER = frozenset("tờ giấy bảng thẻ màn hình điện thoại cuốn sách cầm ghi viết chữ con số đọc gì nào phải bạn biết trên tấm".split())
_BY_HAND = re.compile(r"\b(?:tay|ngón)\b")
_PAPER = re.compile(r"\b(?:tờ|giấy|bảng|thẻ|màn hình|điện thoại|sách|tấm|ghi|viết|đọc)\b")


_MISHEARD = re.compile(r"\b((?:mấy|bao nhiêu|nhiêu)) (?:ngon|ngong|(?:ngọn|ngôn)(?= tay\b))(?!\w)", re.I)


def fingers_meant(text):
    """The words with "ngón" where a recogniser has written "đây là mấy ngon" (2026-12-25). Only where every other word belongs to a question about
    what is shown now, so "mấy món ngon", "món này ngon không" and "quán nào ngon" stay as they are."""
    fixed = _MISHEARD.sub(r"\1 ngón", text)
    said = " ".join(re.findall(r"\w+", fixed.lower()))
    return fixed if fixed != text and _plain(said) and ("ngón tay" in said or _SHOWN.search(said)) and not _NO.search(said) else text


def _number(said):
    """"Đây là số mấy?", "tờ giấy này ghi số mấy?". A hand without a sheet: fingers. "Nhà số mấy?" is none."""
    if not (_WHICH_NUMBER.search(said) and (_SHOWN.search(said) or _PAPER.search(said)) and all(w in _FILL or w in _ON_PAPER for w in said.split())):
        return None
    return "ngón" if _BY_HAND.search(said) and not _PAPER.search(said) else "số"


def _unit(said):
    """The last thing that is named: a correction comes after what it corrects."""
    found = [(m.start(), "ngón") for m in re.finditer(_FINGER, said)]
    found += [(m.start(), "người") for m in re.finditer(r"\b(?:%s %s|đếm (?:\w+ ){0,3}?%s|%s)\b" % (_HOW_MANY, _PEOPLE, _PEOPLE, _CROWD), said)]
    return max(found)[1] if found else None


def _plain(said):
    return all(w in _FILL for w in said.split())


def read(said, last=None):
    turn = list(_TURN.finditer(said))
    if turn:
        said = said[turn[-1].end():]
    if "ngón" in said.split():
        said = _HANDS.sub("tay", said)
    if not said or _ELSE.search(said) or _NO.search(said):
        return None
    past = _PAST.search(said)
    if past:
        rest = re.sub(r"\bcó bao nhiêu người ấy\b", "có bao nhiêu người", _PAST.sub(" ", said))
        asks = re.search(r"\b%s\b(?! (?:giờ|tuổi|tiền|phút|ngày|cái|con|hộp|lần))" % _HOW_MANY, rest)
        meant = re.search(r"\bý (?:\w+ )?(?:hỏi|nói)\b", rest) and last
        unit = _unit(rest) or last
        if unit and (asks and _plain(rest.replace("lần", " ")) or meant):
            return Ask("first" if _FIRST.search(said) else "past", unit)
        return None
    counts, many = "đếm" in said.split(), re.search(r"\b%s\b" % _HOW_MANY, said)
    unit = _unit(said)
    if not counts and find(said):  # "28 bạn nghỉ 3 bạn còn mấy bạn" is a sum
        return None
    if unit and _plain(_STILL_SHOWN.sub(lambda m: m.group(1) or " ", _numbers_out(said) if counts else said)):
        if counts:
            return Ask("now", unit)
        if many and not _OWN.search(said):
            if unit == "ngón" and (last == "ngón" or _SHOWN.search(said)) or unit == "người" and (_HERE.search(said) or re.match(r"(?:\w+ )?có (?:mấy|bao nhiêu|nhiêu) người\b", said)):
                return Ask("now", unit)
    if not many and _ANYONE.search(said) and _plain(said):
        return Ask("now", "người")
    again = _AGAIN.search(said)
    if again and last and not unit and (_plain(said[:again.end()]) or "đếm lại" in again[0] and _plain(said[again.start():])):
        return Ask("now", last)
    if not unit and not _OWN.search(said) and (shown := _number(said)):
        return Ask("now", shown)
    if counts and not unit and _plain(said):
        return Ask("now", last)
    if last and re.fullmatch(r"(?:\w+ ){0,2}?(?:coi|nhìn|xem)(?: (?:giúp|giùm|dùm|thử|đi|nha|nhé|mình|lại))+", said) and _plain(said):
        return Ask("now", last)
    return None


def _numbers_out(said):
    """"đếm xem đủ năm người chưa": the number is what the person expects."""
    return re.sub(r"\b(?:\d+|hai|ba|bốn|năm|sáu|bảy|tám|chín|mười)\b", " ", said)
