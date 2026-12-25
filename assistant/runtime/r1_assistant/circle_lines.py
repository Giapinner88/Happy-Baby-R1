"""What the robot says about a full circle on the spot. The question before it is in hb_voice.movement (_ASK_CIRCLE).

"Done" is said only when the measured heading went all the way round. Every other end says how far it came or that it did not begin."""
import random

DONE = ("Xong một vòng rồi nè!", "Tròn một vòng luôn rồi nha!", "Mình quay đủ một vòng rồi nè.", "Hết một vòng rồi, mình về chỗ cũ nè!",
        "Một vòng trọn vẹn rồi nha bạn!")
STOPPED = ("Mình dừng rồi, chưa quay hết vòng.", "Rồi, mình đứng lại, vòng này chưa xong nha.")
PART = ("Mình quay được khoảng {part} rồi phải dừng lại, chưa đủ vòng nha.", "Mới được chừng {part} thì mình dừng rồi, vòng này chưa trọn nha.")
DRIFTED = ("Mình bị lệch khỏi chỗ đứng nên dừng lại rồi, chưa quay hết vòng nha.", "Chân mình trôi khỏi chỗ cũ, nên mình dừng giữa vòng cho an toàn nha.")
# Also while nothing on the robot looks for near things: it can turn a circle, only not now.
NOT_BEGUN = ("Mình chưa quay được, nên mình đứng yên nha.", "Mình chưa xoay được vòng nào, vẫn đứng yên đây nha.")
NO_ROOM = ("Có đồ sát mình quá, mình chưa quay một vòng được nha.", "Gần mình đang có vật chắn, bạn dời ra giúp rồi mình quay nha.")


def part(turned_deg):
    turned = abs(turned_deg)
    return "một phần tư vòng" if turned < 135 else "nửa vòng" if turned < 225 else "ba phần tư vòng" if turned < 315 else "gần hết vòng"


def ending(result, cancelled=False):
    """The sentence for the end that the agent measured."""
    turned = abs(result.get("turned_deg") or 0.)
    if result.get("complete"):
        lines = DONE
    elif cancelled:
        lines = STOPPED
    elif turned < 20.:
        lines = NOT_BEGUN
    elif "left its place" in str(result.get("reason")):
        lines = DRIFTED
    elif turned < 60.:
        lines = STOPPED
    else:
        lines = PART
    return random.choice(lines).format(part=part(turned))
