"""What the robot says when somebody or something stands in its way: asked at the moment of the stop, never the same twice in a row.

The thing is named only when YOLO was sure enough of a word that people use; a mat was a "podium" to it with 0.97, a bag of crisps a "mouse".
One thing gets different words in different pictures (a backpack was a "chair"), so all pictures vote. No name when two are close.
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
    "Mình tới trước {it} rồi, không đi thẳng tới được nữa bạn ơi.")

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
TABLES = ("desk", "dining table", "podium", "bench")   # what the camera called one and the same desk
UNSURE = (   # "podium" and "bench" were a desk, but also a black mat: no name, and nobody is asked to carry it away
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

# Without a name, so there are few of them: prepared like the robot's other own sentences.
PREPARED = (*PERSON, *PERSON_AGAIN, *THING, *THING_AGAIN, *ROOM_PERSON, *ROOM_THING)
AGAIN_S = 60.  # another stop for the same reason this soon: the sentence shows that it knows of the first one
_last, _asked = [], {}


def _pick(lines):
    line = random.choice([l for l in lines if l not in _last[-min(3, len(lines) - 1):]])
    _last.append(line)
    del _last[:-3]
    return line


CLOSE = .5   # the second name has at least this part of the votes of the first: no name


def _votes(obstacle, name_of):
    """[(name, votes, best score, a word for it), ...], most votes first. `name_of`(word) puts words together that people call the same."""
    obstacle = obstacle or {}
    names = {}
    for word, (total, best) in (obstacle.get("votes") or {obstacle.get("word"): (1., obstacle.get("score") or 0.)}).items():
        name = name_of(word)
        old = names.get(name, (0., 0., word))
        names[name] = old[0] + total, max(old[1], best), word if best > old[1] else old[2]
    return sorted(((name, *v) for name, v in names.items()), key=lambda v: -v[1])


def _clear(votes):
    return len(votes) < 2 or votes[1][1] < CLOSE * votes[0][1]


def _is_target(name, query):
    """The robot goes to a chair and something else that is called a chair is in the way: the name would only confuse."""
    asked = " %s " % " ".join(query.lower().replace("bàn phím", "").replace("bàn chải", "").split())
    core = name.split(" ", 1)[1] if name.split()[0] in ("cái", "chiếc") else name
    return " %s " % (core if core.startswith("máy ") else core.split()[0]) in asked


def at_furniture(thing):
    votes = _votes(thing, lambda word: "cái bàn" if word in TABLES else FIXED_NAMES.get(word, "chỗ để đồ"))
    name, _, score, word = votes[0]
    return _pick(AT_FURNITURE).format(it=name if _clear(votes) and (word in TABLES or score >= NAME_SCORE) else "chỗ để đồ")


def sentence(obstacle, query=""):
    """`obstacle`: {'word', 'score', 'votes', ...} of obstacle_stop, or None when it is not known what it was. `query`: where the robot goes."""
    votes = _votes(obstacle, lambda word: FIXED_NAMES.get(word) or NAMES.get(word) or word)
    name, _, score, word = votes[0]
    kind, now = "person" if word == "person" else "thing", time.monotonic()
    again = now - _asked.get(kind, float("-inf")) < AGAIN_S
    _asked[kind] = now
    heavy = bool((obstacle or {}).get("wide")) or any(v[3] in FIXED_NAMES or v[3] in TABLES for v in votes if v[1] >= CLOSE * votes[0][1])
    # A sofa was a "chair": what is as wide as furniture is never to be carried away.
    named = _clear(votes) and not (word != "person" and name and _is_target(name, query))
    if word == "person" and named:
        lines = PERSON_AGAIN if again else PERSON
    elif word in FIXED_NAMES and named and score >= NAME_SCORE:   # a desk was a "bed" with 0.55
        lines = FIXED
    elif heavy:
        lines = UNSURE
    elif word in NAMES and score >= NAME_SCORE and named:
        lines = NAMED
    else:
        lines = THING_AGAIN if again else THING
    return _pick(lines).format(it=name)


def room(thing):
    """Too near for a gesture: `thing` is a row of arm_room.Front.things or of obstacle_stop."""
    name, _, score, word = (votes := _votes(thing, lambda w: "cái bàn" if w in TABLES else FIXED_NAMES.get(w) or NAMES.get(w) or w))[0]
    if word == "person" and _clear(votes):
        return _pick(ROOM_PERSON)
    known = word in TABLES or word in FIXED_NAMES or word in NAMES and not thing.get("wide")
    return _pick(ROOM_NAMED if known and _clear(votes) and score >= NAME_SCORE else ROOM_THING).format(it=name)
