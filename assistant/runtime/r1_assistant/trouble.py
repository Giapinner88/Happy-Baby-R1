"""One short sentence for anything that went wrong and that the person can only answer by saying the order again.

The user, 2026-12-24: no word about the hand controller or about who has the control right, and not always the same sentence.
The cause is in the log and in `reason` of the task. Not for what the person needs to know: object not found, something in the way,
no body state, a stop that is not confirmed.
"""
import random

LINES = ("Mình đang gặp một xíu vấn đề, bạn nói lại giúp mình nhé.",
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
# The sentence before said that the thing is there, and then the arm did not follow.
NOT_POINTED = ("Ơ, mà mình chỉ tay chưa được.",
               "Ui, mà mình chưa chỉ được rồi.",
               "À, mà tay mình chưa chỉ được nha.",
               "Tiếc ghê, mình chưa chỉ tay được.",
               "Mà khoan, mình chưa chỉ tay được.")
# Said to an order to stop while the robot begins to do it, and never that it is done. The same texts as in hb_voice/own_lines.py,
# which this process cannot import: their sound is there already.
STOPPING = ("Ừ, mình dừng nha.", "Rồi, mình dừng liền.", "Dạ, mình ngừng ngay.", "Ok, mình dừng đây.", "Mình ngừng liền nha.")
NOT_STOPPED = "Mình gặp xíu vấn đề, chưa chắc đã dừng hẳn, bạn nói dừng lần nữa giúp mình nhé."  # true, and again without the hand controller
_last = []
_last_arm = [None]


def not_pointed():
    """One of NOT_POINTED, never the same twice in a row."""
    _last_arm[0] = random.choice([line for line in NOT_POINTED if line != _last_arm[0]])
    return _last_arm[0]


def say(wanted=None):
    """A sentence that is not one of the last three; `wanted` when it is one of ours and was not the last."""
    line = wanted if wanted in LINES and wanted not in _last[-1:] else random.choice([line for line in LINES if line not in _last])
    _last.append(line)
    del _last[:-3]
    return line
