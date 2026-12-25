"""What the robot says about a full circle on the spot. The question before it is in hb_voice.movement (_ASK_CIRCLE).

"Done" is said only when the measured heading went all the way round. Every other end says how far it came or that it did not begin."""
from hb_voice import sayings


def part(turned_deg):
    turned = abs(turned_deg)
    return "một phần tư vòng" if turned < 135 else "nửa vòng" if turned < 225 else "ba phần tư vòng" if turned < 315 else "gần hết vòng"


def ending(result, cancelled=False):
    """The sentence for the end that the agent measured."""
    turned = abs(result.get("turned_deg") or 0.)
    if result.get("complete"):
        lines = sayings.CIRCLE_DONE
    elif cancelled:
        lines = sayings.CIRCLE_STOPPED
    elif turned < 20.:
        lines = sayings.CIRCLE_NOT_BEGUN
    elif "left its place" in str(result.get("reason")):
        lines = sayings.CIRCLE_DRIFTED
    elif turned < 60.:
        lines = sayings.CIRCLE_STOPPED
    else:
        lines = sayings.CIRCLE_PART
    return sayings.pick(lines).format(part=part(turned))
