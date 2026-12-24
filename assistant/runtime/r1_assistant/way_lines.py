"""What the robot says when somebody or something stands in its way: asked at the moment of the stop, never the same twice in a row.

The thing is named only when YOLO was sure enough of a word that people use; a mat was a "podium" to it with 0.97, a bag of crisps a "mouse".
"""
import random
import time

PERSON = (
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
PERSON_AGAIN = (
    "Lại có người phía trước rồi, nhường mình chút nha.",
    "Vẫn chưa qua được nè, bạn nhích qua chút cho mình với nha.",
    "Bạn né chút cho mình qua với nha.")
THING = (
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
THING_AGAIN = (
    "Lại vướng đồ rồi, bạn dời giùm cho mình đi qua nha.",
    "Có đồ chắn nữa rồi, bạn coi giúp mình nha.",
    "Vẫn còn đồ chắn trước mặt nè, bạn dẹp giúp mình nha.")
NAMED = (
    "Có {it} chắn đường rồi, bạn dời ra giúp mình nhé.",
    "Ơ, {it} ở ngay lối mình đi, bạn lấy ra giúp mình nha.",
    "Mình bị vướng {it} rồi, bạn dẹp qua một bên giúp mình với.",
    "Phía trước có {it}, bạn dịch ra một chút cho mình qua nhé.")
FIXED = (   # nobody carries a cabinet away for a robot
    "Phía trước vướng {it} nên mình dừng ở đây nha, mình chưa biết đi vòng.",
    "Mình đứng sát {it} rồi, không đi thẳng tới được nữa bạn ơi.")

NAMES = {
    "chair": "cái ghế", "office chair": "cái ghế", "stool": "cái ghế", "backpack": "cái ba lô", "suitcase": "cái va li", "handbag": "cái túi",
    "cardboard box": "cái thùng giấy", "paper box": "cái hộp giấy", "box": "cái hộp", "trash bin": "thùng rác", "bucket": "cái xô", "bottle": "cái chai",
    "water bottle": "chai nước", "water jug": "bình nước", "fire extinguisher": "bình cứu hỏa", "potted plant": "chậu cây", "ladder": "cái thang",
    "tripod": "cái chân máy", "fan": "cái quạt", "bicycle": "chiếc xe đạp", "safety cone": "cái cọc tiêu", "toolbox": "hộp đồ nghề",
    "sports ball": "quả bóng", "bench": "cái ghế dài", "umbrella": "cái dù", "teddy bear": "con gấu bông", "doll": "con búp bê",
    "guitar": "cây đàn guitar", "drum": "cái trống", "broom": "cây chổi", "mop": "cây lau nhà", "vacuum cleaner": "cái máy hút bụi",
    "basket": "cái giỏ", "cart": "xe đẩy", "car": "chiếc xe", "truck": "chiếc xe", "motorcycle": "chiếc xe", "skateboard": "cái ván trượt",
    "pillow": "cái gối", "printer": "cái máy in", "microwave": "cái lò vi sóng", "flower pot": "chậu hoa", "bouquet of flowers": "bó hoa",
    "vase": "bình hoa", "gift box": "hộp quà", "shopping bag": "cái túi", "paper bag": "cái túi", "plastic bag": "cái túi", "trash bag": "cái túi",
    "kettle": "cái ấm", "pot": "cái nồi", "thermos": "bình giữ nhiệt", "thermos flask": "bình giữ nhiệt", "cup": "cái ly", "paper cup": "cái ly",
    "bowl": "cái tô", "book": "cuốn sách", "laptop": "cái laptop", "keyboard": "bàn phím", "computer monitor": "cái màn hình", "drink can": "cái lon"}
# On purpose without a name: a dog or cat (it may be a toy or a robot), clothes, shoes, hats and helmets (somebody may wear them), and words
# that were wrong or are often mixed up, such as podium, speaker, standee, mouse, microphone stand, fire hydrant, milk carton, first aid kit.
FIXED_NAMES = {"desk": "cái bàn", "dining table": "cái bàn", "couch": "cái sofa", "bed": "cái giường", "cabinet": "cái tủ", "wardrobe": "cái tủ",
               "bookcase": "cái kệ", "bookshelf": "cái kệ", "shelf": "cái kệ", "refrigerator": "cái tủ lạnh", "washing machine": "cái máy giặt", "drawer": "cái tủ"}
NAME_SCORE = .6

# Without a name, so there are few of them: prepared like the robot's other own sentences.
PREPARED = (*PERSON, *PERSON_AGAIN, *THING, *THING_AGAIN)
AGAIN_S = 60.  # another stop for the same reason this soon: the sentence shows that it knows of the first one
_last, _asked = [], {}


def sentence(obstacle):
    """`obstacle`: {'word', 'score', ...} of obstacle_stop, or None when it is not known what it was."""
    word, score = (obstacle or {}).get("word"), (obstacle or {}).get("score") or 0.
    kind, now = "person" if word == "person" else "thing", time.monotonic()
    again = now - _asked.get(kind, float("-inf")) < AGAIN_S
    _asked[kind] = now
    if word == "person":
        lines, name = PERSON_AGAIN if again else PERSON, ""
    elif word in FIXED_NAMES:
        lines, name = FIXED, FIXED_NAMES[word]
    elif word in NAMES and score >= NAME_SCORE:
        lines, name = NAMED, NAMES[word]
    else:
        lines, name = THING_AGAIN if again else THING, ""
    line = random.choice([l for l in lines if l not in _last[-min(3, len(lines) - 1):]])
    _last.append(line)
    del _last[:-3]
    return line.format(it=name)
