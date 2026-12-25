"""What the robot says when somebody or something stands in its way: asked at the moment of the stop, never the same twice in a row.

The thing is named only when YOLO was sure enough of a word that people use; a mat was a "podium" to it with 0.97, a bag of crisps a "mouse".
One thing gets different words in different pictures (a backpack was a "chair"), so all pictures vote. No name when two are close.
"""
import time

from hb_voice import sayings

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
AGAIN_S = 60.  # another stop for the same reason this soon: the sentence shows that it knows of the first one
_asked = {}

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
    return sayings.pick(sayings.AT_FURNITURE).format(it=name if _clear(votes) and (word in TABLES or score >= NAME_SCORE) else "chỗ để đồ")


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
        lines = sayings.WAY_PERSON_AGAIN if again else sayings.WAY_PERSON
    elif word in FIXED_NAMES and named and score >= NAME_SCORE:   # a desk was a "bed" with 0.55
        lines = sayings.WAY_FIXED
    elif heavy:
        lines = sayings.WAY_UNSURE
    elif word in NAMES and score >= NAME_SCORE and named:
        lines = sayings.WAY_NAMED
    else:
        lines = sayings.WAY_THING_AGAIN if again else sayings.WAY_THING
    return sayings.pick(lines).format(it=name)


def room(thing):
    """Too near for a gesture: `thing` is a row of arm_room.Front.things or of obstacle_stop."""
    name, _, score, word = (votes := _votes(thing, lambda w: "cái bàn" if w in TABLES else FIXED_NAMES.get(w) or NAMES.get(w) or w))[0]
    if word == "person" and _clear(votes):
        return sayings.pick(sayings.ROOM_PERSON)
    known = word in TABLES or word in FIXED_NAMES or word in NAMES and not thing.get("wide")
    return sayings.pick(sayings.ROOM_NAMED if known and _clear(votes) and score >= NAME_SCORE else sayings.ROOM_THING).format(it=name)
