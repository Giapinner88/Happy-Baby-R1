"""What the robot says when it stops before it has arrived, because the object is farther away than it may walk in one go.

It names what is left as it was measured in the last look, says nothing about a permitted distance and never repeats itself at once.
"""
import random

STANDOFF_M = 1.   # it stops this far before the object, so that much is no way left
NUMBERS = ("không", "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín", "mười")
LEFT = (
    "Mình tới gần hơn rồi, mà còn chừng {left} mét nữa mới tới nơi. Bạn bảo mình đi tiếp nha.",
    "Xa ghê, còn khoảng {left} mét nữa lận. Bạn muốn mình đi tiếp không?",
    "Mình dừng ở đây chút nha, từ đây tới đó còn khoảng {left} mét nữa.",
    "Chưa tới đâu bạn ơi, còn chừng {left} mét nữa. Cần thì bạn kêu mình đi tiếp nhé.")
NEAR = (
    "Gần tới rồi, còn một chút nữa thôi. Bạn bảo mình đi tiếp nha.",
    "Mình dừng hơi sớm, còn một đoạn ngắn nữa mới tới nơi.",
    "Còn chút xíu nữa là tới, bạn kêu mình đi tiếp nhé.")
UNKNOWN = (
    "Mình đi được một đoạn rồi mà chưa tới nơi. Bạn bảo mình đi tiếp nha.",
    "Chỗ đó hơi xa, mình chưa tới được. Bạn kêu mình đi tiếp nhé.",
    "Mình dừng ở đây chút nha, vẫn chưa tới nơi đâu.")
_last = []


def sentence(state):
    """`state`: the result of the round; its last_look holds the point of the object in front of the body."""
    try:
        x, y = state["last_look"]["point"][:2]
        left = (x * x + y * y) ** .5 - STANDOFF_M
    except (KeyError, TypeError, ValueError):
        left = None
    if left is None or not left < len(NUMBERS) - .5:
        lines, words = UNKNOWN, ""
    else:
        lines, words = (NEAR, "") if left < .75 else (LEFT, NUMBERS[round(left)])
    line = random.choice([l for l in lines if l not in _last[-2:]])
    _last.append(line)
    del _last[:-2]
    return line.format(left=words)
