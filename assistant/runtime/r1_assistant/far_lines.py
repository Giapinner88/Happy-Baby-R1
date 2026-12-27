"""What the robot says when it stops before it has arrived, because the object is farther away than it may walk in one go.

It names what is left as it was measured in the last look, says nothing about a permitted distance and never repeats itself at once.
"""
from hb_voice import sayings

NUMBERS = ("không", "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín", "mười")


def sentence(state):
    """`state`: the result of the round; its last_look holds the point of the object in front of the body."""
    from ai_modules.navigation.rolling_approach import STANDOFF_M  # it stops this far before the object: no way left. RobotBackends has set the path
    try:
        x, y = state["last_look"]["point"][:2]
        left = (x * x + y * y) ** .5 - STANDOFF_M
    except (KeyError, TypeError, ValueError):
        left = None
    if left is None or not left < len(NUMBERS) - .5:
        lines, words = sayings.FAR_UNKNOWN, ""
    else:
        lines, words = (sayings.FAR_NEAR, "") if left < .75 else (sayings.FAR_LEFT, NUMBERS[round(left)])
    return sayings.pick(lines).format(left=words)
