"""Coarse-to-fine object gate shared by front check, find-and-point, and approach.

Flow:
  query -> preserve raw text, parse COCO class / attributes / spatial cues
        -> quality check (blur / brightness / validity)
        -> YOLO candidate filter (YOLOE with VOCABULARY, or YOLO26n with COCO; cached session per worker)
           - clear + supported + 0 candidates -> skip Qwen/OpenAI
           - candidates -> padded labeled crops (+ overview when spatial cues present)
                           -> verifier returns exact candidate_id / ask / reject
                           -> strict image_id, turn_id, cancel, candidate_id ownership check
           - blurry / bad / unsupported / detector error -> bounded fallback, no guessing

No motor publisher or DDS import in this module.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, replace
import json
import math
from pathlib import Path
import re
import socket
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.request

if str(Path(__file__).resolve().parents[3]) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parents[3]))
from ai_modules.vision import object_range

SIZE = 640

COCO_LABELS = (
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck",
    "boat", "traffic light", "fire hydrant", "stop sign", "parking meter", "bench",
    "bird", "cat", "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra",
    "giraffe", "backpack", "umbrella", "handbag", "tie", "suitcase", "frisbee",
    "skis", "snowboard", "sports ball", "kite", "baseball bat", "baseball glove",
    "skateboard", "surfboard", "tennis racket", "bottle", "wine glass", "cup",
    "fork", "knife", "spoon", "bowl", "banana", "apple", "sandwich", "orange",
    "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair", "couch",
    "potted plant", "bed", "dining table", "toilet", "tv", "laptop", "mouse",
    "remote", "keyboard", "cell phone", "microwave", "oven", "toaster", "sink",
    "refrigerator", "book", "clock", "vase", "scissors", "teddy bear",
    "hair drier", "toothbrush",
)
COCO_SET = frozenset(COCO_LABELS)

# Phrases that look like a COCO head noun in Vietnamese but refer to a different object class.
UNSUPPORTED_PHRASES = (
    "bình cứu hỏa", "bình cứu hoả", "bình xịt", "bình nước nóng", "bình sữa",
    "bàn là", "bàn ủi", "bàn tay", "bàn cờ", "bàn chân",
    "máy tính bảng", "máy quạt", "máy giặt", "máy điều hòa",
    "hộp sữa", "hộp nước", "hộp trà", "hộp giấy", "hộp bút",
    "cốc giấy", "ly giấy", "đèn bàn", "đèn pin", "đèn ngủ",
    "chìa khóa", "chìa khoá", "tủ quần áo", "kệ sách", "giá sách",
    "tủ sách", "máy tính để bàn", "máy tính cầm tay", "máy tính bỏ túi", "túi rác",
    "bóng bay", "bút bi", "bút chì", "cây bút", "gối", "chăn", "mền",
    "quạt", "đèn", "cửa sổ", "cửa ra vào", "tường", "thảm", "gương",
    "ví tiền", "bóp tiền", "tai nghe", "sạc dự phòng", "dây sạc",
    "ổ cắm", "hộp", "thùng", "tờ giấy", "tấm ảnh", "bức tranh",
    "khăn", "mũ", "nón", "giày", "dép", "áo", "quần", "kính mắt",
    "nhẫn", "vòng tay", "vở", "sổ tay", "tạp chí", "báo",
    "rubik", "khối rubik", "xe đồ chơi", "đồ chơi", "lego",
    "ly nhựa", "bình giữ nhiệt", "túi nilon", "bọc",
    "fire extinguisher", "tablet", "ipad", "lamp", "fan", "pillow",
    "blanket", "key", "keys", "pen", "pencil", "notebook", "box",
    "trash can", "bin", "mirror", "window", "door", "hat", "shoe", "glasses",
)

# Longest phrase wins. All keys must be NFC lower-case.
_PHRASE_TO_COCO = {
    # Vietnamese
    "người": "person", "em bé": "person", "đàn ông": "person", "phụ nữ": "person", "cậu bé": "person", "cô bé": "person",
    "xe đạp": "bicycle", "xe hơi": "car", "ô tô": "car", "xe máy": "motorcycle", "mô tô": "motorcycle",
    "máy bay": "airplane", "xe buýt": "bus", "tàu hỏa": "train", "tàu hoả": "train", "xe lửa": "train", "tàu điện": "train",
    "xe tải": "truck", "thuyền": "boat", "tàu thủy": "boat", "tàu thuỷ": "boat",
    "đèn giao thông": "traffic light", "trụ cứu hỏa": "fire hydrant", "biển báo dừng": "stop sign",
    "ghế dài": "bench", "ghế công viên": "bench",
    "chim": "bird", "mèo": "cat", "con mèo": "cat", "chó": "dog", "con chó": "dog",
    "ngựa": "horse", "cừu": "sheep", "bò": "cow", "voi": "elephant", "gấu": "bear",
    "ngựa vằn": "zebra", "hươu cao cổ": "giraffe",
    "ba lô": "backpack", "balo": "backpack", "cặp sách": "backpack",
    "cái ô": "umbrella", "chiếc ô": "umbrella", "cây dù": "umbrella", "cái dù": "umbrella",
    "túi xách": "handbag", "túi": "handbag", "cà vạt": "tie", "vali": "suitcase", "va li": "suitcase",
    "đĩa bay": "frisbee", "ván trượt tuyết": "snowboard", "ván trượt": "skateboard",
    "quả bóng": "sports ball", "trái bóng": "sports ball", "bóng đá": "sports ball", "bóng rổ": "sports ball", "bóng": "sports ball",
    "con diều": "kite", "diều": "kite", "gậy bóng chày": "baseball bat", "vợt tennis": "tennis racket",
    "chai nước": "bottle", "chai": "bottle", "bình nước": "bottle",
    "ly rượu": "wine glass", "cốc": "cup", "ly": "cup", "tách": "cup",
    "nĩa": "fork", "dĩa": "fork", "con dao": "knife", "dao": "knife",
    "thìa": "spoon", "muỗng": "spoon", "bát": "bowl", "chén": "bowl", "tô": "bowl",
    "chuối": "banana", "quả chuối": "banana", "táo": "apple", "quả táo": "apple",
    "bánh mì kẹp": "sandwich", "cam": "orange", "quả cam": "orange",
    "súp lơ": "broccoli", "bông cải": "broccoli", "cà rốt": "carrot",
    "xúc xích": "hot dog", "pizza": "pizza", "bánh rán": "donut", "bánh kem": "cake", "bánh ngọt": "cake",
    "ghế sofa": "couch", "ghế bành": "couch", "sô pha": "couch", "sofa": "couch",
    "ghế": "chair", "chiếc ghế": "chair", "cái ghế": "chair",
    "chậu cây": "potted plant", "cây cảnh": "potted plant",
    "giường": "bed", "bàn ăn": "dining table", "bàn": "dining table", "bồn cầu": "toilet",
    "tivi": "tv", "ti vi": "tv", "tv": "tv", "màn hình": "tv",
    "máy tính xách tay": "laptop", "laptop": "laptop", "máy tính": "computer", "bàn phím máy tính": "keyboard",
    "chuột máy tính": "mouse", "con chuột": "mouse",
    "điều khiển": "remote", "remote": "remote", "bàn phím": "keyboard",
    "điện thoại": "cell phone", "lò vi sóng": "microwave", "lò nướng": "oven", "máy nướng bánh": "toaster",
    "bồn rửa": "sink", "tủ lạnh": "refrigerator",
    "quyển sách": "book", "cuốn sách": "book", "sách": "book",
    "đồng hồ treo tường": "clock", "đồng hồ": "clock",
    "bình hoa": "vase", "lọ hoa": "vase", "kéo": "scissors", "cái kéo": "scissors",
    "gấu bông": "teddy bear", "thú bông": "teddy bear",
    "máy sấy tóc": "hair drier", "bàn chải đánh răng": "toothbrush", "bàn chải": "toothbrush",
    # English
    **{label: label for label in COCO_LABELS},
    "television": "tv", "monitor": "tv", "phone": "cell phone", "smartphone": "cell phone",
    "mobile": "cell phone", "sofa": "couch", "fridge": "refrigerator", "table": "dining table",
    "ball": "sports ball", "mug": "cup", "glass": "wine glass", "plane": "airplane",
    "bike": "bicycle", "motorbike": "motorcycle", "teddy": "teddy bear",
}

# One word for several YOLO classes; the verifier decides which box is meant.
# The names that are not COCO classes exist only in the open-vocabulary model.
CLASS_GROUPS = {"computer": ("laptop", "tv", "computer monitor"), "tv": ("tv", "computer monitor"),
                "bottle": ("bottle", "water jug"), "dining table": ("dining table", "desk")}
CLASS_ALIASES = {"computer monitor": "tv", "water jug": "bottle", "desk": "dining table"}  # one object, one box
# YOLO26n misses screens seen from behind or from the side at every threshold, so Qwen looks at the picture when nothing holds.
# YOLOE sees them, and the 5 s of that second look on the robot are longer than the turn to the next view.
SECOND_LOOK = frozenset({"computer", "tv"})

# YOLOE scores every word on its own, so a wrong word can be high alone. The back of a monitor was a "chair" with 0.82 to 0.90
# in about 20 of 85 different "sure" chairs of the stored robot pictures, and the robot pointed at it (2026-12-24). Two signs give it away, and
# then the verifier decides: a word for a flat screen on the same place, even a weak one, or a chair that is wider than tall.
SCREENS = ("tv", "laptop", "computer monitor", "desktop computer", "tablet computer", "projector screen", "whiteboard", "speaker")
# The same with a red extinguisher: a "bottle" with 0.50 to 0.73 and "fire extinguisher" the weaker word in 20 stored boxes. On a real
# bottle that word is over 0.2 only where the extinguisher stands in front of it.
TELLING = ((SCREENS, 0.1), (("fire extinguisher",), 0.2))     # words, and the score from which they count
WIDEST = {"chair": 1.3}     # width / height of the box
# What YOLOE is sure of and what is still another thing: a sofa (0.52 to 0.83) and a round table with a trash can behind it (0.51 to 0.89)
# as a chair, the screen half of a laptop (0.50 to 0.82) as a TV (simulation, 2026-12-24). Its own word is the weaker one on the same place, or
# stands on a larger box around it. Request -> (words and the score from which they count, words that settle it alone from a score on, the
# question for the verifier about that box alone). In the usual question it takes a sofa for a chair; this one told 15 of 16 sofas and tables
# from 123 chairs, and the last sofa has "couch" 0.74 (chairs at most 0.32). It knows only 24 of 36 laptops, but there YOLOE
# mostly has "laptop" over 0.5, and on the TVs and monitors of the robot pictures at most 0.37.
LOOKALIKES = {"chair": ({"couch": .2, "stool": .1}, {"couch": .5}, "Is the main object in the picture a sofa or a table?"),
              "tv": ({"laptop": .1}, {"laptop": .5}, "Is the main object in the picture a laptop or a cabinet?")}
# A box up to this much larger that holds the candidate may be the whole thing: a laptop is 1.8 to 2.8 times its screen. Larger ones are
# something else: a desk under a bottle, or the "laptop" of 3.8 around a real monitor on the robot.
AROUND = 3.
# "màn hình" is a TV or a monitor. The screen of a laptop will do when the whole search shows nothing better.
LAPTOP_WILL_DO = ("màn hình", "monitor")
# Of several sure ones in a picture the nearest, which stands lowest in it, and not the one with a hundredth more. Only for what stands on the floor.
NEAREST_FIRST = frozenset({"chair"})

# The verifier refused the extinguisher half hidden by a green strap (YOLO 0.23, 0.33, 0.28; 2026-12-24 00:56 and 00:57), and two of
# seven tries on the same crop were a yes. A narrow box fills only a third of its tile; with more of the room around it, it was seven
# of seven. More room for every crop is worse: then the back of a monitor passes as a chair. So only a refused box that YOLO
# has some reason for is shown again: a narrow one.
WIDER_PADDING, WIDER_SCORE, NARROW = 0.5, 0.2, 2.5

# YOLO has one word for every table. The low coffee table was a sure "dining table" (0.50) for "bàn ăn", and the robot walked to it and
# said that it had arrived (simulation, 2026-12-24). So a request that names the kind always goes to the verifier, one box at a time and
# with a plain question: all 17 boxes of the two tables were told apart, and in the usual question with several tiles 6 of 9 coffee
# tables passed. Plain "bàn" is any table, and desks were not tried. Request -> (what the box must show, what it must not show).
KINDS = {"bàn ăn": ("dining table", None),
         **dict.fromkeys(("bàn trà", "bàn cà phê", "bàn nước", "bàn uống nước"), ("low coffee table", "dining table"))}
SIMILAR_SCORE = .3   # from here a refused box is a table for sure, only not the kind that was asked for (the coffee table had .31 to .50)

# The same word again near the direction of the object that was chosen a moment ago is that object. A few degrees come from the turn of the body
# itself: 1.2 to 4.7 deg on the robot (2026-12-24). Narrower than same_object_deg of the search (16): in between only a sure box needs no verifier.
SAME_PLACE_DEG = 8.0

# Things YOLO has no class for. Qwen alone turns "thùng các tông" into "tonneau" and "đàn ghi ta" into "piano".
_PHRASE_TO_ENGLISH = {
    "thùng các tông": "cardboard box", "hộp các tông": "cardboard box", "thùng carton": "cardboard box",
    "hộp carton": "cardboard box", "thùng giấy": "cardboard box", "hộp giấy": "paper box", "hộp": "box", "thùng": "box",
    "thùng rác": "trash bin", "sọt rác": "trash bin", "túi rác": "trash bag",
    "bình cứu hỏa": "fire extinguisher", "bình cứu hoả": "fire extinguisher", "bình xịt": "spray bottle",
    "bình giữ nhiệt": "thermos", "phích nước": "thermos flask", "ấm nước": "kettle", "ấm đun nước": "kettle", "nồi": "pot",
    "chảo": "frying pan", "thớt": "cutting board", "rổ": "basket", "xô": "bucket",
    "máy in": "printer", "máy chiếu": "projector", "máy ảnh": "camera", "máy quay": "camera", "máy quay phim": "camera", "camera": "camera", "máy quạt": "fan", "quạt": "fan",
    "máy giặt": "washing machine", "máy hút bụi": "vacuum cleaner", "máy điều hòa": "air conditioner",
    "điều hòa": "air conditioner", "máy tính bảng": "tablet computer", "máy tính để bàn": "desktop computer",
    "máy tính cầm tay": "calculator", "máy tính bỏ túi": "calculator",
    "loa": "speaker", "tai nghe": "headphones", "ổ cắm": "power outlet", "dây sạc": "charging cable",
    "sạc dự phòng": "power bank", "đèn bàn": "desk lamp", "đèn ngủ": "night lamp", "đèn pin": "flashlight", "đèn": "lamp",
    "micro": "microphone",
    "thang": "ladder", "chổi": "broom", "cây lau nhà": "mop", "bàn là": "clothes iron", "bàn ủi": "clothes iron",
    "búa": "hammer", "tua vít": "screwdriver", "kìm": "pliers", "băng dính": "roll of tape", "băng keo": "roll of tape",
    "hộp dụng cụ": "toolbox", "xe đẩy": "cart",
    "gối": "pillow", "chăn": "blanket", "mền": "blanket", "thảm": "rug", "rèm cửa": "curtain", "gương": "mirror",
    "cửa sổ": "window", "cửa ra vào": "door", "tủ quần áo": "wardrobe", "tủ sách": "bookcase", "kệ sách": "bookshelf",
    "giá sách": "bookshelf", "ngăn kéo": "drawer", "bảng trắng": "whiteboard", "bức tranh": "painting", "tấm ảnh": "photo",
    "giày": "shoes", "dép": "slippers", "mũ bảo hiểm": "helmet", "mũ": "hat", "nón": "hat", "nón bảo hiểm": "helmet",
    "áo khoác": "jacket", "áo": "shirt", "quần": "trousers", "khăn": "towel", "kính mắt": "glasses",
    "khẩu trang": "face mask", "ví tiền": "wallet", "bóp tiền": "wallet", "chìa khóa": "keys", "chìa khoá": "keys",
    "bút bi": "pen", "cây bút": "pen", "bút chì": "pencil", "cục tẩy": "eraser", "quyển vở": "notebook",
    "sổ tay": "notebook", "vở": "notebook", "tờ giấy": "sheet of paper", "tạp chí": "magazine", "tờ báo": "newspaper",
    "lon nước": "drink can", "hộp sữa": "milk carton", "cốc giấy": "paper cup", "ly giấy": "paper cup",
    "khối rubik": "rubik cube", "rubik": "rubik cube", "búp bê": "doll", "trống": "drum", "đàn ghi ta": "guitar",
    "đàn guitar": "guitar", "bóng bay": "balloon", "cây nến": "candle", "lá cờ": "flag",
    "chân máy ảnh": "tripod", "giá ba chân": "tripod", "màn chiếu": "projector screen", "bục phát biểu": "podium",
    "cầu thang": "stairs", "hộp quà": "gift box", "cúp": "trophy",
}

# The words of the open-vocabulary YOLOE model: export_yoloe.py builds it from this list and writes the list next to it.
# A new word needs a new export. Until then Qwen searches the whole picture for it.
VOCABULARY = tuple(dict.fromkeys((*COCO_LABELS, *_PHRASE_TO_ENGLISH.values(),
    "computer monitor", "water jug", "desk", "office chair", "stool", "cabinet", "shelf", "table lamp", "power strip",
    "electric cable", "light switch", "wall socket", "picture frame", "certificate", "water dispenser", "name tag",
    "lanyard", "banner", "standee", "microphone stand", "bouquet of flowers", "flower pot", "shopping bag",
    "paper bag", "plastic bag", "first aid kit", "safety cone", "robot", "router", "ceiling fan", "sign",
    "door handle", "tissue box", "extension cord", "remote control", "water bottle", "stapler", "folder")))

# More names for words the model already has. After VOCABULARY, so that its order stays the one of the exported model.
_PHRASE_TO_ENGLISH.update({
    "cánh cửa": "door", "cửa chính": "door", "cửa phòng": "door", "cửa kính": "door", "cửa gỗ": "door", "cửa": "door",
    "tay nắm cửa": "door handle", "bình chữa cháy": "fire extinguisher", "bình chữa lửa": "fire extinguisher",
    "tủ": "cabinet", "kệ": "shelf", "khung ảnh": "picture frame", "khung tranh": "picture frame", "giấy khen": "certificate",
    "công tắc": "light switch", "công tắc đèn": "light switch", "dây điện": "electric cable", "bảng": "whiteboard",
    "cây nước": "water dispenser", "máy lọc nước": "water dispenser", "hộp khăn giấy": "tissue box", "quạt trần": "ceiling fan",
    # Without these Qwen searched the whole picture: 4 to 8 s per view instead of 0.2 s (robot, 2026-12-24).
    "chân máy": "tripod", "chân máy quay": "tripod", "chân máy quay phim": "tripod", "chân đế máy ảnh": "tripod",
    "cặp": "backpack", "cặp táp": "backpack", "cặp đi học": "backpack", "cặp đeo": "backpack",
    **{f"{box} {board}": "cardboard box" for box in ("thùng", "hộp", "thùng giấy", "hộp giấy", "thùng bìa", "hộp bìa")
       for board in ("các tông", "cát tông", "cạc tông", "các-tông", "cáctông", "carton")},
    "thùng bìa": "cardboard box", "hộp bìa": "cardboard box",
})

# "người mặc áo đen": YOLO finds every person and the verifier picks the one with these clothes. The whole request has to be of this form, so
# that "con gấu mặc áo đỏ" is no person and "người không mặc áo đen" is not turned into its opposite.
_WEARERS = ("người", "người đàn ông", "đàn ông", "người phụ nữ", "phụ nữ", "em bé", "cậu bé", "cô bé",
            "bạn", "bạn nam", "bạn nữ", "anh", "chị", "em", "cô", "chú", "bác", "ông", "bà")
_CLOTHES = {
    "áo sơ mi": "shirt", "áo thun": "T-shirt", "áo phông": "T-shirt", "áo khoác": "jacket", "áo vest": "suit jacket", "áo len": "sweater",
    "áo": "shirt or jacket", "quần": "trousers", "quần áo": "clothes", "đồ": "clothes", "bộ đồ": "clothes", "váy": "dress or skirt",
    "đầm": "dress", "mũ": "hat", "nón": "hat", "mũ bảo hiểm": "helmet", "nón bảo hiểm": "helmet", "kính": "glasses",
    "khẩu trang": "face mask", "cà vạt": "tie",
}

_ATTRIBUTE_TOKENS = (
    "đỏ", "xanh dương", "xanh lam", "xanh biển", "xanh lá", "xanh lục", "xanh",
    "vàng", "cam", "hồng", "tím", "nâu", "đen", "trắng", "xám", "ghi", "bạc",
    "to", "lớn", "nhỏ", "bé", "cao", "thấp", "dài", "ngắn", "sáng", "tối", "đậm", "nhạt",
    "red", "blue", "green", "yellow", "orange", "pink", "purple", "brown",
    "black", "white", "grey", "gray", "silver", "bright", "dark", "light",
    "big", "large", "small", "tiny", "tall", "short",
)

_COLOURS = _ATTRIBUTE_TOKENS[:_ATTRIBUTE_TOKENS.index("to")]

_SPATIAL_PHRASES = (
    "bên trái", "bên phải", "phía trái", "phía phải", "bên cạnh", "phía sau", "đằng sau",
    "phía trước", "ở giữa", "chính giữa", "gần nhất", "xa nhất", "bên trên", "bên dưới",
    "nằm trên", "nằm dưới", "ở trên", "kế bên", "sát bên", "cạnh", "sau", "trên", "dưới", "giữa", "gần", "xa",
    "left of", "right of", "on the left", "on the right", "next to", "beside",
    "behind", "in front of", "between", "above", "under", "below", "near", "far", "middle",
)

_SCENE_PATTERNS = (
    r"\bcó\s+gì\s+(?:ở\s+)?trước\s+mặt\b",
    r"\btrước\s+mặt\s+(?:robot\s+|bạn\s+|mình\s+)?có\s+gì\b",
    r"\bbạn\s+(?:đang\s+)?thấy\s+gì\b",
    r"\brobot\s+(?:đang\s+)?thấy\s+gì\b",
    r"\bmô\s+tả\s+(?:cảnh|khung\s+hình|phía\s+trước)\b",
    r"\bnhìn\s+xem\s+có\s+gì\b",
    r"\bwhat(?:'s|\s+is)\s+in\s+front\b",
    r"\bdescribe\s+(?:the\s+)?scene\b",
)

_SEARCH_VERBS = ("tìm", "chỉ", "đi tới", "đi đến", "tiến lại", "lại gần", "tìm rộng", "quét", "find", "point", "approach", "go to")
_CURRENT_VIEW_PATTERNS = (
    r"\b(?:có\s+.+\s+trước\s+mặt\s+không|trước\s+mặt\s+có\s+.+\s+không)\b",
    r"\b(?:đây|cái\s+này|vật\s+này)\s+(?:có\s+)?phải\s+(?:là\s+)?",
    r"\btrong\s+khung\s+(?:hình\s+)?(?:này|hiện\s+tại)\b",
    r"\b(?:is|are)\s+there\s+.+\s+in\s+front\b",
)

DEFAULT_CONFIG = {
    "enabled": False,
    "yolo_model_path": None,
    "yolo_threads": 2,
    "score_threshold": 0.25,
    "max_candidates": 5,
    "crop_padding_fraction": 0.12,
    "tile_size": 256,
    "blur_laplacian_min": 40.0,
    "min_brightness": 12.0,
    "max_brightness": 248.0,
    "open_score_threshold": 0.05,  # YOLOE scores are far lower than YOLO26n scores; score_threshold is for COCO
    "sure_score": None,            # YOLOE: from this score on YOLO decides without the verifier; None: the verifier always decides
    "word_thresholds": {},         # YOLOE, per VOCABULARY word or class group
    "verifier_backend": "qwen",
    "qwen_url": "http://127.0.0.1:23482/v1/chat/completions",
    "verifier_timeout_s": 20.0,
    "max_fallback_calls": 1,
    "fallback_on_unsupported": True,
    "fallback_on_detector_error": True,
    "fallback_on_blur": False,
    "include_context_always": False,
    "jpeg_quality": 85,
    "watch": {"enabled": False, "rate_hz": 2.0, "remember_s": 120.0, "min_free_mb": 700, "stop_score": 0.3},   # watcher.py
}

_ALLOWED_BACKENDS = ("qwen", "openai", "none")


def validate_front_gate_config(cfg: dict | None) -> dict:
    if cfg is None:
        return dict(DEFAULT_CONFIG)
    if not isinstance(cfg, dict):
        raise ValueError("front_gate config must be a dict")
    unknown = set(cfg) - set(DEFAULT_CONFIG)
    if unknown:
        raise ValueError(f"unknown front_gate config keys: {sorted(unknown)}")
    out = {**DEFAULT_CONFIG, **cfg}
    for key in ("enabled", "fallback_on_unsupported", "fallback_on_detector_error",
                "fallback_on_blur", "include_context_always"):
        if type(out[key]) is not bool:
            raise ValueError(f"front_gate.{key} must be bool")
    if out["verifier_backend"] not in _ALLOWED_BACKENDS:
        raise ValueError(f"front_gate.verifier_backend must be one of {_ALLOWED_BACKENDS}")
    for key in ("yolo_threads", "max_candidates", "tile_size", "max_fallback_calls", "jpeg_quality"):
        if type(out[key]) is not int or out[key] < (0 if key == "max_fallback_calls" else 1):
            raise ValueError(f"invalid front_gate.{key}")
    if not 50 <= out["jpeg_quality"] <= 100:
        raise ValueError("front_gate.jpeg_quality must be in 50..100")
    if not 0 < out["score_threshold"] < 1:
        raise ValueError("front_gate.score_threshold must be in (0, 1)")
    if not isinstance(out["word_thresholds"], dict) or not all(
            0 < value < 1 for value in (out["open_score_threshold"], *out["word_thresholds"].values())):
        raise ValueError("front_gate.open_score_threshold and word_thresholds must be in (0, 1)")
    if out["sure_score"] is not None and not 0 < out["sure_score"] < 1:
        raise ValueError("front_gate.sure_score must be in (0, 1) or null")
    if not 0 <= out["crop_padding_fraction"] <= 0.5:
        raise ValueError("front_gate.crop_padding_fraction must be in [0, 0.5]")
    if out["verifier_timeout_s"] <= 0 or not math.isfinite(out["verifier_timeout_s"]):
        raise ValueError("front_gate.verifier_timeout_s must be positive finite")
    if out["blur_laplacian_min"] < 0 or not math.isfinite(out["blur_laplacian_min"]):
        raise ValueError("front_gate.blur_laplacian_min must be non-negative finite")
    watch = out["watch"] = {**DEFAULT_CONFIG["watch"], **out["watch"]}
    if set(watch) != set(DEFAULT_CONFIG["watch"]) or type(watch["enabled"]) is not bool or not (
            0 < watch["rate_hz"] <= 5 and 0 < watch["remember_s"] <= 600 and watch["min_free_mb"] >= 0 and 0 < watch["stop_score"] < 1):
        raise ValueError("invalid front_gate.watch")
    return out


def _norm(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", str(text or "")).casefold().split())


def _contains_phrase(text: str, phrase: str) -> bool:
    return re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text) is not None


def is_scene_description(query: str) -> bool:
    """True for open scene questions such as 'Có gì trước mặt?' that stay on the scene-description path."""
    text = _norm(query)
    if not text:
        return False
    return any(re.search(pattern, text) for pattern in _SCENE_PATTERNS)


def infer_scope(query: str, action: str | None = None) -> str:
    """Return 'current_view' or 'search'."""
    if action == "check_front":
        return "current_view"
    if action in ("find_and_point", "approach"):
        return "search"
    text = _norm(query)
    if any(re.search(pattern, text) for pattern in _CURRENT_VIEW_PATTERNS):
        return "current_view"
    if any(_contains_phrase(text, verb) for verb in _SEARCH_VERBS):
        return "search"
    return "current_view"


@dataclass(frozen=True)
class ParsedQuery:
    raw_query: str
    target_class: str | None
    class_supported: bool
    attributes: tuple[str, ...]
    needs_context_image: bool
    scope: str
    scene_description: bool
    unsupported_reason: str | None = None

    @property
    def wearing(self) -> str | None:
        """What the person that the request names wears, in English for the verifier, or None."""
        return _wearing(_target_text(_norm(self.raw_query)))

    @property
    def kind(self) -> tuple[str, str | None] | None:
        """The entry of KINDS that the request names, or None."""
        text = _norm(self.raw_query)
        return next((KINDS[phrase] for phrase in KINDS if self.target_class == "dining table" and _contains_phrase(text, phrase)), None)


def _target_text(text: str) -> str:
    """Without the trailing reference to another thing: "ghế đỏ bên trái bàn" -> "ghế đỏ", so that the target is no "bàn"."""
    for spatial in sorted(_SPATIAL_PHRASES, key=len, reverse=True):
        m = re.search(r"(?<!\w)" + re.escape(spatial) + r"(?!\w)", text)
        if m and m.start() > 0:
            return text[:m.start()].strip()
    return text


def _wearing(text: str) -> str | None:
    """"người mặc áo đen quần trắng" -> "black shirt or jacket and white trousers"; None unless every word fits."""
    def one_of(words):
        return "|".join(re.escape(word) for word in sorted(words, key=len, reverse=True))
    piece = rf"(?:cái |chiếc )?({one_of(_CLOTHES)})(?: (?:màu )?({one_of(_COLOURS)}))?"
    link = r"(?:đang )?(?:mặc|đội|đeo|mang) "
    m = re.fullmatch(rf"(?:(?:{one_of(_FILLER_WORDS | {'chỗ'})}) )*(?:{one_of(_WEARERS)}) (?:nào |kia |đó )?"
                     rf"(?P<clothes>(?:{link})?{piece}(?:,? (?:và |với )?(?:{link})?{piece})*)(?: (?:{one_of(_FILLER_WORDS)}))*", text)
    if m is None:
        return None
    return " and ".join(" ".join(filter(None, (_ATTR_TO_EN.get(colour), _CLOTHES[thing])))
                        for thing, colour in re.findall(rf"(?<!\w){piece}(?!\w)", m["clothes"]))


def parse_query(raw_query: str, *, action: str | None = None) -> ParsedQuery:
    """Preserve raw query text while extracting COCO class, attributes, spatial cues, and scope."""
    text = _norm(raw_query)
    scene_desc = is_scene_description(raw_query)
    scope = infer_scope(raw_query, action=action)
    attrs = tuple(a for a in _ATTRIBUTE_TOKENS if _contains_phrase(text, a))
    # Remove redundant "xanh" if a more specific "xanh dương"/"xanh lá" matched.
    if "xanh" in attrs and any(x != "xanh" and x.startswith("xanh ") for x in attrs):
        attrs = tuple(a for a in attrs if a != "xanh")
    needs_context = any(_contains_phrase(text, sp) for sp in _SPATIAL_PHRASES)

    # Cut trailing relative-reference clause when extracting the primary target noun,
    # e.g., "ghế đỏ bên trái bàn" -> target noun is "ghế đỏ" (chair), not "bàn" (dining table).
    head_text = _target_text(text)
    wearing = _wearing(head_text)
    if wearing:     # never without an attribute: YOLO alone cannot tell which person it is
        return ParsedQuery(raw_query, "person", True, attrs or (wearing,), needs_context, scope, scene_desc)

    # Explicit COCO exceptions that contain substrings from UNSUPPORTED_PHRASES.
    if _contains_phrase(head_text, "bàn chải đánh răng"):
        return ParsedQuery(raw_query, "toothbrush", True, attrs, needs_context, scope, scene_desc)
    if _contains_phrase(head_text, "máy sấy tóc"):
        return ParsedQuery(raw_query, "hair drier", True, attrs, needs_context, scope, scene_desc)
    if _contains_phrase(head_text, "đồng hồ") and not _contains_phrase(head_text, "đồng hồ đeo tay"):
        return ParsedQuery(raw_query, "clock", True, attrs, needs_context, scope, scene_desc)
    # Check unsupported compound phrases BEFORE matching shorter COCO substrings.
    for bad in sorted(UNSUPPORTED_PHRASES, key=len, reverse=True):
        if _contains_phrase(head_text, bad):
            return ParsedQuery(raw_query, None, False, attrs, needs_context, scope, scene_desc,
                               unsupported_reason=f"unsupported_phrase:{bad}")

    # Prefer non-color object nouns so "orange spoon" -> "spoon" and "ghế cam" -> "chair",
    # while "orange" or "quả cam" still resolves to "orange".
    _ambiguous_color_nouns = {"orange", "cam"}
    matched = None
    fallback_color_noun = None
    for phrase in sorted(_PHRASE_TO_COCO, key=len, reverse=True):
        if not _contains_phrase(head_text, phrase):
            continue
        if phrase in _ambiguous_color_nouns:
            if fallback_color_noun is None:
                fallback_color_noun = _PHRASE_TO_COCO[phrase]
            continue
        matched = _PHRASE_TO_COCO[phrase]
        break
    if matched is None:
        matched = fallback_color_noun
    if matched is None:
        return ParsedQuery(raw_query, None, False, attrs, needs_context, scope, scene_desc,
                           unsupported_reason="unsupported_class")
    return ParsedQuery(raw_query, matched, True, attrs, needs_context, scope, scene_desc)


def vocabulary_word(query: str) -> str | None:
    """The VOCABULARY entry for a thing parse_query has no COCO class for.

    Only when the other words cannot change what the thing is: "giá treo quần áo" must not look for trousers.
    """
    text = _target_text(_norm(query))
    words = {**{word: word for word in VOCABULARY}, **_PHRASE_TO_ENGLISH}
    known = next((p for p in sorted(words, key=len, reverse=True) if _contains_phrase(text, p)), None)
    if known is None:
        return None
    rest = text.replace(known, " ", 1)
    for attribute in sorted(_ATTRIBUTE_TOKENS, key=len, reverse=True):
        rest = re.sub(r"(?<!\w)" + re.escape(attribute) + r"(?!\w)", " ", rest)
    return words[known] if set(re.findall(r"\w+", rest)) <= _FILLER_WORDS else None


def watched_words(query: str, config: dict, names) -> tuple[dict[str, float], str | None]:
    """(detector word -> lowest score, English name for the verifier) that a search for this query looks for; no words: YOLO cannot help."""
    parsed = parse_query(query)
    target, english = (parsed.target_class if parsed.class_supported else None), (f"person wearing {parsed.wearing}" if parsed.wearing else None)
    if target is None and not parsed.scene_description:
        target = vocabulary_word(query)
        english = target and " ".join([*(_ATTR_TO_EN.get(a, a) for a in parsed.attributes), target])
    floor = config["word_thresholds"].get(target, config["open_score_threshold"])
    return {word: floor for word in CLASS_GROUPS.get(target, (target,)) if word in names}, english


def watch_floors(config: dict, names) -> list[float]:
    """Per detector column the lowest score that any search accepts for it."""
    if tuple(names) == COCO_LABELS:
        return [config["score_threshold"]] * len(names)
    limits, usual = config["word_thresholds"], config["open_score_threshold"]
    return [min([limits.get(name, usual), *(limits[group] for group, members in CLASS_GROUPS.items() if name in members and group in limits)])
            for name in names]


def assess_image_quality(image_bgr, cfg: dict | None = None) -> dict:
    """Reject corrupt, flat/blurry, or severely under/over-exposed frames."""
    settings = validate_front_gate_config(cfg) if cfg is not None else DEFAULT_CONFIG
    if image_bgr is None or not hasattr(image_bgr, "shape") or image_bgr.ndim != 3:
        return {"ok": False, "reason": "bad_image"}
    h, w, c = image_bgr.shape
    if h < 32 or w < 32 or c != 3:
        return {"ok": False, "reason": "bad_image", "shape": [int(h), int(w)]}
    import cv2
    gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    mean_lum = float(gray.mean())
    if not (math.isfinite(lap_var) and math.isfinite(mean_lum)):
        return {"ok": False, "reason": "bad_image", "shape": [int(h), int(w)]}
    meta = {"shape": [int(h), int(w)], "laplacian_var": round(lap_var, 2), "mean_brightness": round(mean_lum, 2)}
    if mean_lum < settings["min_brightness"]:
        return {"ok": False, "reason": "too_dark", **meta}
    if mean_lum > settings["max_brightness"]:
        return {"ok": False, "reason": "too_bright", **meta}
    # Last: a black or burnt-out frame is flat too, and only a "blurry" frame is still searched.
    if lap_var < settings["blur_laplacian_min"]:
        return {"ok": False, "reason": "blurry_image", **meta}
    return {"ok": True, "reason": None, **meta}


def make_candidate_id(image_id: str, turn_id: str, index: int) -> str:
    short = re.sub(r"[^A-Za-z0-9]", "", str(image_id or ""))[:8] or "img"
    turn = re.sub(r"[^A-Za-z0-9_-]", "", str(turn_id or ""))[:16] or "t0"
    return f"c_{short}_{turn}_{index}"


def _fit_letterbox(width: int, height: int):
    scale = min(SIZE / width, SIZE / height)
    w, h = max(1, round(width * scale)), max(1, round(height * scale))
    return w, h, (SIZE - w) // 2, (SIZE - h) // 2


def _place_back(x: float, y: float, size: tuple[int, int], place: tuple[int, int, int, int]):
    (width, height), (w, h, left, top) = size, place
    return ((x * SIZE - left) * width / w, (y * SIZE - top) * height / h)


TILES, TILE_WIDTH, TILE_EDGE_PX = 3, .4375, 4  # three 560 px tiles of a 1280 px frame, 200 px shared by neighbours


def _spans(w: int) -> list[tuple[int, int]]:
    """The whole width, then the tiles of a wide frame."""
    width = min(w, int(w * TILE_WIDTH))
    return [(0, w)] + [(round(i * (w - width) / (TILES - 1)), round(i * (w - width) / (TILES - 1)) + width)
                       for i in range(TILES) if w > SIZE]


def _same_box(a, b, nested: bool = True) -> bool:
    """Two detections of one object: strong overlap, or (nested: boxes of one class) one box nearly inside the other."""
    inter = max(0., min(a[2], b[2]) - max(a[0], b[0])) * max(0., min(a[3], b[3]) - max(a[1], b[1]))
    area_a, area_b = (a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1])
    return inter > .5 * (area_a + area_b - inter) or nested and inter > .8 * min(area_a, area_b)


def _candidate(box, name: str, score, size: tuple[int, int], image_id: str, turn_id: str, index: int) -> dict | None:
    (x0, y0, x1, y1), (w, h) = box, size
    norm = {
        "x_min": max(0, min(999, int(round(x0 * 1000 / w)))),
        "y_min": max(0, min(999, int(round(y0 * 1000 / h)))),
        "x_max": max(1, min(1000, int(round(x1 * 1000 / w)))),
        "y_max": max(1, min(1000, int(round(y1 * 1000 / h)))),
    }
    if norm["x_min"] >= norm["x_max"] or norm["y_min"] >= norm["y_max"]:
        return None
    return {
        "candidate_id": make_candidate_id(image_id, turn_id, index),
        "tag": f"R{index}",
        "image_id": image_id,
        "turn_id": turn_id,
        "class_name": name,
        "score": score,
        "bbox_px": [round(x0), round(y0), round(x1), round(y1)],
        "bbox_norm_1000": norm,
    }


_SESSION_CACHE: dict[tuple[str, int], object] = {}
_CACHE_LOCK = threading.Lock()


class Yolo26Detector:
    """Cached YOLO ONNX detector matching test/ai_lab/hybrid/perception.py preprocessing.

    A <model>.classes.json next to the model marks an open-vocabulary (YOLOE) export and names its columns.
    Without it the model is YOLO26n with the COCO classes.
    """

    _local = threading.local()     # the furniture of the picture that detect() looks at, one per thread

    def __init__(self, model_path: str | Path, threads: int = 2):
        self.model_path = str(Path(model_path).expanduser().resolve())
        self.threads = int(threads)
        names = Path(self.model_path).with_suffix(".classes.json")
        self.open_vocabulary = names.is_file()
        self.names = tuple(json.loads(names.read_text(encoding="utf-8"))) if self.open_vocabulary else COCO_LABELS

    def _get_session(self):
        gpu = _SESSION_CACHE.get((self.model_path, "gpu"))
        if gpu is not None:
            return gpu
        key = (self.model_path, self.threads)
        with _CACHE_LOCK:
            session = _SESSION_CACHE.get(key)
            if session is not None:
                return session
            import onnxruntime as ort
            options = ort.SessionOptions()
            options.intra_op_num_threads = self.threads
            options.inter_op_num_threads = 1
            session = ort.InferenceSession(self.model_path, sess_options=options,
                                           providers=["CPUExecutionProvider"])
            _SESSION_CACHE[key] = session
            return session

    def warm_gpu(self) -> threading.Thread:
        """Use the GPU: the process hb_assistant keeps ready, else load the engine here in the background, about 3 s.

        Views that come earlier, and robots without an engine, use the CPU: the same answer, ten times slower.
        The thread is not a daemon, because leaving Python while CUDA starts can crash the process.
        """
        def load():
            import numpy as np
            import yolo_engine
            try:
                _SESSION_CACHE[(self.model_path, "gpu")] = yolo_engine.RemoteSession(self.model_path)
                return
            except (OSError, ValueError, AttributeError):       # not running; no Unix sockets on Windows
                pass
            try:
                engine = yolo_engine.engine_for(self.model_path)
                if engine is None:
                    return
                session = yolo_engine.EngineSession(engine)
                session.run(None, {"pixel_values": np.zeros((1, 3, SIZE, SIZE), np.float32)})  # the first run is slow
                _SESSION_CACHE[(self.model_path, "gpu")] = session
            except Exception as error:  # GPU trouble must not end the search
                print(f"YOLO stays on the CPU, the GPU engine failed: {error}", file=sys.stderr, flush=True)
        thread = threading.Thread(target=load, name="yolo-gpu")
        thread.start()
        return thread

    def detect(self, image_bgr, target_class: str, *, image_id: str, turn_id: str,
               score_threshold: float = 0.25, max_candidates: int = 5) -> list[dict]:
        """The whole frame plus overlapping full-height tiles: at 640 px a wide frame loses a laptop 3.5 m away."""
        h, w = image_bgr.shape[:2]
        spans = _spans(w)
        boxes, furniture = [], []
        for x0, x1 in spans:
            self._local.furniture = []
            for score, box, name, rival, doubt, other in self._boxes(image_bgr[:, x0:x1], target_class, score_threshold):
                # A tile edge inside the frame cuts objects; the neighbour tile or the whole frame has them complete.
                if (x0 > 0 and box[0] < TILE_EDGE_PX) or (x1 < w and box[2] > x1 - x0 - TILE_EDGE_PX):
                    continue
                boxes.append([score, (box[0] + x0, box[1], box[2] + x0, box[3]), name, rival, doubt, other])
            furniture += [(score, (box[0] + x0, box[1], box[2] + x0, box[3]), name) for score, box, name in self._local.furniture
                          if not (x0 > 0 and box[0] < TILE_EDGE_PX or x1 < w and box[2] > x1 - x0 - TILE_EDGE_PX)]
        kept = []
        for item in sorted(boxes, key=lambda item: -item[0]):
            # A laptop in front of a monitor lies inside its box and is still a second object.
            same = next((k for k in kept if _same_box(item[1], k[1], nested=item[2] == k[2])), None)
            if same is None:
                kept.append(item)
            elif _same_box(item[1], same[1], nested=False):     # a tile may show the doubt better than the whole frame
                same[4], same[5] = same[4] or item[4], max(same[5], item[5])
        found = []
        settled = LOOKALIKES.get(target_class, ({}, {}))[1]
        for score, (x0, y0, x1, y1), name, rival, doubt, (other_score, other) in kept[:max_candidates]:
            if doubt is None and x1 - x0 > WIDEST.get(name, math.inf) * (y1 - y0):
                doubt = "shape"
            n_idx = len(found) + 1
            candidate = _candidate((x0, y0, x1, y1), name, round(score, 4), (w, h), image_id, turn_id, n_idx)
            if candidate is not None:
                under = [[round(s, 3), [round(v) for v in place], word] for s, place, word in object_range.carriers_of((x0, y0, x1, y1), furniture)[:4]]
                found.append({**candidate, **({"rival": rival} if rival else {}), **({"doubt": doubt} if doubt else {}), **({"furniture": under} if under else {}),
                              **({"lookalike": other} if other else {}), **({"is_lookalike": True} if other_score >= settled.get(other, math.inf) else {})})
        return found

    def everything(self, image_bgr, floors, tiles=(), stop=lambda: False, most: int = 60) -> list[tuple]:
        """(score, pixel box, word) of every word above its floor, best first: the whole frame and the given tiles. stop: asked before each."""
        import numpy as np
        w = image_bgr.shape[1]
        spans, limit = _spans(w), np.log(np.asarray(floors, np.float32) / (1 - np.asarray(floors, np.float32)))
        found = []
        for x0, x1 in [spans[0], *(spans[1 + i] for i in tiles if 1 + i < len(spans))]:
            if stop():
                break
            table, boxes, size, place = self._forward(image_bgr[:, x0:x1])
            rows, columns = np.nonzero(table > limit)
            values = table[rows, columns]
            for i in np.argsort(-values)[:most]:
                box = self._pixels(boxes[rows[i]], size, place)
                if box is None or x0 > 0 and box[0] < TILE_EDGE_PX or x1 < w and box[2] > x1 - x0 - TILE_EDGE_PX:
                    continue
                found.append((float(1 / (1 + np.exp(-values[i]))), (box[0] + x0, box[1], box[2] + x0, box[3]), self.names[columns[i]]))
        kept = []
        for score, box, word in sorted(found, key=lambda item: -item[0]):
            if all(word != other or not _same_box(box, place) for _, place, other in kept):
                kept.append((score, box, word))
        return kept[:most]

    def _forward(self, image_bgr):
        """(class scores per box, boxes, picture size, place in the network input)."""
        import cv2
        import numpy as np
        h, w = image_bgr.shape[:2]
        nw, nh, left, top = _fit_letterbox(w, h)
        canvas = np.full((SIZE, SIZE, 3), 114, dtype=np.uint8)
        resized = cv2.resize(image_bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
        canvas[top:top + nh, left:left + nw] = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)
        tensor = (canvas.transpose(2, 0, 1)[None].astype(np.float32)) / 255.0
        try:
            raw, boxes = self._get_session().run(None, {"pixel_values": tensor})
        except OSError as error:        # the YOLO process ended: the rest of this search uses the CPU
            print(f"YOLO goes back to the CPU: {error}", file=sys.stderr, flush=True)
            _SESSION_CACHE.pop((self.model_path, "gpu"), None)
            raw, boxes = self._get_session().run(None, {"pixel_values": tensor})
        return raw[0], boxes[0], (w, h), (nw, nh, left, top)

    @staticmethod
    def _pixels(box, size, place):
        """A network box in pixels of the picture, or None when nothing of it is inside."""
        (w, h), (cx, cy, bw, bh) = size, (float(v) for v in box)
        x0, y0 = _place_back(cx - bw / 2, cy - bh / 2, size, place)
        x1, y1 = _place_back(cx + bw / 2, cy + bh / 2, size, place)
        x0, y0 = max(0.0, min(float(w), x0)), max(0.0, min(float(h), y0))
        x1, y1 = max(0.0, min(float(w), x1)), max(0.0, min(float(h), y1))
        return None if x1 <= x0 + 1 or y1 <= y0 + 1 else (x0, y0, x1, y1)

    def _boxes(self, image_bgr, target_class: str, score_threshold: float) -> list[tuple]:
        """(score, pixel box, class, rival, doubt, lookalike) of one class or class group in one picture, best first.

        rival: the other word of YOLOE that scores higher on the same place ("fire extinguisher" on a "bottle"), or None.
        "office chair" is no rival of "chair": the same noun. doubt: a weaker word of TELLING on the same place, or None.
        lookalike: (score, word) of LOOKALIKES there, or (0, "")."""
        import numpy as np
        raw, boxes, size, place = self._forward(image_bgr)
        group = CLASS_GROUPS.get(target_class, (target_class,))
        # YOLOE scores every word on its own, so only the wanted columns count: a similar word cannot take the box away.
        columns = [i for i, name in enumerate(self.names) if name in group] if self.open_vocabulary else None
        self._local.furniture = self._furniture(raw, boxes, size, place)
        if columns == []:
            return []
        table = raw if columns is None else raw[:, columns]
        vals = table.max(axis=1)
        cls_ids = table.argmax(axis=1)
        scores = 1.0 / (1.0 + np.exp(-np.clip(vals, -50.0, 50.0)))
        found = []
        for idx in np.argsort(-scores):
            score = float(scores[idx])
            if score < score_threshold:
                break
            cls_name = self.names[int(cls_ids[idx]) if columns is None else columns[int(cls_ids[idx])]]
            if cls_name not in group:
                continue
            box = self._pixels(boxes[idx], size, place)
            if box is None:
                continue
            rival, doubt, other = self._rival(raw, boxes, idx, vals[idx], columns, target_class) if columns else (None, None, (0., ""))
            found.append((score, box, CLASS_ALIASES.get(cls_name, cls_name) if columns else cls_name, rival, doubt, other))
        return found

    def _furniture(self, raw, boxes, size, place) -> list[tuple]:
        """(score, pixel box, word) of the furniture in a picture that the network has just looked at: what the thing may stand on."""
        import numpy as np
        columns = [i for i, name in enumerate(self.names) if name in object_range.CARRIERS]
        if not columns:
            return []
        table = raw[:, columns]
        rows, picks = np.nonzero(table > math.log(object_range.CARRIER_SCORE / (1 - object_range.CARRIER_SCORE)))
        values, kept = table[rows, picks], []
        for i in np.argsort(-values)[:60]:
            box, word = self._pixels(boxes[rows[i]], size, place), self.names[columns[picks[i]]]
            if box and all(word != other or not _same_box(box, seen) for _, seen, other in kept):
                kept.append((float(1 / (1 + np.exp(-values[i]))), box, word))
        return kept

    def _rival(self, raw, boxes, idx, value, columns, target_class):
        import numpy as np
        half = boxes[:, 2:] / 2
        low, high = boxes[:, :2] - half, boxes[:, :2] + half
        both = np.clip(np.minimum(high, high[idx]) - np.maximum(low, low[idx]), 0, None).prod(axis=1)
        area = boxes[:, 2] * boxes[:, 3]
        near = both > .6 * (area + area[idx] - both)
        around = near | (both > .8 * area[idx]) & (area < AROUND * area[idx])
        others = raw[near].max(axis=0)
        nouns = {self.names[c].split()[-1] for c in columns}
        others[[i for i, name in enumerate(self.names) if name.split()[-1] in nouns]] = -np.inf
        best = int(others.argmax())
        doubt = None
        for words, limit in TELLING:
            telling = [i for i, name in enumerate(self.names) if name in words]
            word = max(telling, key=lambda i: others[i], default=None)
            if doubt is None and word is not None and not set(columns) & set(telling) and others[word] >= math.log(limit / (1 - limit)):
                doubt = self.names[word]
        limits = LOOKALIKES.get(target_class, ({},))[0]
        words = {name: 1 / (1 + math.exp(-min(50., max(-50., float(raw[around, i].max()))))) for i, name in enumerate(self.names) if name in limits}
        other = max(((score, name) for name, score in words.items() if score >= limits[name]), default=(0., ""))
        return self.names[best] if others[best] > value else None, doubt, other


def build_crop_canvas(image_bgr, candidates: list[dict], *, padding_fraction: float = 0.12,
                      tile_size: int = 256, jpeg_quality: int = 85) -> bytes:
    """Create a labeled grid JPEG of padded candidate crops."""
    import cv2
    import numpy as np
    h, w = image_bgr.shape[:2]
    tiles = []
    for cand in candidates:
        x0, y0, x1, y1 = (int(v) for v in cand["bbox_px"])
        pad = max(4, round(padding_fraction * max(x1 - x0, y1 - y0)))
        crop = image_bgr[max(0, y0 - pad):min(h, y1 + pad), max(0, x0 - pad):min(w, x1 + pad)]
        if crop.size == 0:
            continue
        ch, cw = crop.shape[:2]
        factor = tile_size / max(ch, cw)
        pix = cv2.resize(crop, (max(1, round(cw * factor)), max(1, round(ch * factor))))
        tile = np.full((tile_size, tile_size, 3), 114, dtype=np.uint8)
        ph, pw = pix.shape[:2]
        yoff, xoff = (tile_size - ph) // 2, (tile_size - pw) // 2
        tile[yoff:yoff + ph, xoff:xoff + pw] = pix
        tag = cand["tag"]
        cv2.rectangle(tile, (2, 2), (56, 30), (0, 0, 0), -1)
        cv2.putText(tile, tag, (8, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.72, (0, 255, 255), 2, cv2.LINE_AA)
        tiles.append(tile)
    if not tiles:
        raise ValueError("no non-empty candidate crops")
    cols = 1 if len(tiles) == 1 else 2
    while len(tiles) % cols:
        tiles.append(np.full((tile_size, tile_size, 3), 114, dtype=np.uint8))
    canvas = np.vstack([np.hstack(tiles[i:i + cols]) for i in range(0, len(tiles), cols)])
    ok, buf = cv2.imencode(".jpg", canvas, [int(cv2.IMWRITE_JPEG_QUALITY), int(jpeg_quality)])
    if not ok:
        raise RuntimeError("failed to encode crop canvas")
    return buf.tobytes()


def build_context_overview(image_bgr, candidates: list[dict], *, max_edge: int = 640,
                           jpeg_quality: int = 85) -> bytes:
    """Create a full-scene overview JPEG with labeled rectangles for relative-position checks."""
    import cv2
    h, w = image_bgr.shape[:2]
    scale = min(1.0, max_edge / max(h, w))
    out = cv2.resize(image_bgr, (max(1, round(w * scale)), max(1, round(h * scale)))) if scale < 1.0 else image_bgr.copy()
    for cand in candidates:
        x0, y0, x1, y1 = (int(round(v * scale)) for v in cand["bbox_px"])
        cv2.rectangle(out, (x0, y0), (x1, y1), (0, 0, 255), 2)
        tx, ty = max(0, x0), max(22, y0)
        cv2.rectangle(out, (tx, ty - 22), (tx + 46, ty), (0, 0, 0), -1)
        cv2.putText(out, cand["tag"], (tx + 4, ty - 5), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (0, 255, 255), 2, cv2.LINE_AA)
    ok, buf = cv2.imencode(".jpg", out, [int(cv2.IMWRITE_JPEG_QUALITY), int(jpeg_quality)])
    if not ok:
        raise RuntimeError("failed to encode context overview")
    return buf.tobytes()


def validate_verifier_reply(reply: dict | None, *, image_id: str, turn_id: str,
                            valid_ids: set[str] | frozenset[str],
                            cancelled: bool = False) -> tuple[bool, dict]:
    """Verify exact image_id, turn_id, cancellation state, and candidate_id ownership."""
    if cancelled:
        return False, {"error": "cancelled", "verdict": None, "selected_id": None, "candidate_ids": []}
    if not isinstance(reply, dict):
        return False, {"error": "malformed_reply", "verdict": None, "selected_id": None, "candidate_ids": []}
    if reply.get("turn_id") != turn_id:
        return False, {"error": "turn_mismatch", "verdict": None, "selected_id": None, "candidate_ids": []}
    if reply.get("image_id") != image_id:
        return False, {"error": "image_mismatch", "verdict": None, "selected_id": None, "candidate_ids": []}
    verdict = reply.get("verdict")
    if verdict not in ("selected", "ask", "reject"):
        return False, {"error": "invalid_verdict", "verdict": None, "selected_id": None, "candidate_ids": []}
    selected_id = reply.get("selected_id")
    candidate_ids = reply.get("candidate_ids") or []
    if not isinstance(candidate_ids, list):
        return False, {"error": "invalid_candidate_ids", "verdict": None, "selected_id": None, "candidate_ids": []}
    if verdict == "selected":
        if not isinstance(selected_id, str) or selected_id not in valid_ids:
            return False, {"error": "invalid_candidate_id", "verdict": None, "selected_id": None, "candidate_ids": []}
        return True, {"verdict": "selected", "selected_id": selected_id, "candidate_ids": [],
                      "clarification": None, "reason": str(reply.get("reason") or "")}
    if verdict == "ask":
        if selected_id is not None:
            return False, {"error": "invalid_candidate_id", "verdict": None, "selected_id": None, "candidate_ids": []}
        if len(candidate_ids) > 2 or len(set(candidate_ids)) != len(candidate_ids):
            return False, {"error": "invalid_candidate_ids", "verdict": None, "selected_id": None, "candidate_ids": []}
        if any(not isinstance(cid, str) or cid not in valid_ids for cid in candidate_ids):
            return False, {"error": "invalid_candidate_id", "verdict": None, "selected_id": None, "candidate_ids": []}
        clarification = str(reply.get("clarification") or "Có nhiều vật giống nhau, bạn muốn chọn cái nào?").strip()
        return True, {"verdict": "ask", "selected_id": None, "candidate_ids": list(candidate_ids),
                      "clarification": clarification, "reason": str(reply.get("reason") or "")}
    if selected_id is not None:
        return False, {"error": "invalid_candidate_id", "verdict": None, "selected_id": None, "candidate_ids": []}
    return True, {"verdict": "reject", "selected_id": None, "candidate_ids": [],
                  "clarification": None, "reason": str(reply.get("reason") or "")}


def _run_cancellable(fn, timeout_s: float, cancel_event=None):
    """Run a blocking model call with prompt cancellation; late results are discarded."""
    box = {}
    done = threading.Event()

    def target():
        try:
            box["value"] = fn()
        except BaseException as exc:
            box["error"] = exc
        finally:
            done.set()

    worker = threading.Thread(target=target, daemon=True)
    worker.start()
    deadline = time.monotonic() + timeout_s
    while not done.is_set():
        if cancel_event is not None and (cancel_event() if callable(cancel_event) else cancel_event.is_set()):
            raise InterruptedError("cancelled")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("verifier_timeout")
        done.wait(min(0.02, remaining))
    if cancel_event is not None and (cancel_event() if callable(cancel_event) else cancel_event.is_set()):
        raise InterruptedError("cancelled")
    if "error" in box:
        raise box["error"]
    return box["value"]


_ATTR_TO_EN = {
    "đỏ": "red", "xanh dương": "blue", "xanh lam": "blue", "xanh biển": "blue",
    "xanh lá": "green", "xanh lục": "green", "xanh": "blue or green",
    "vàng": "yellow", "cam": "orange", "hồng": "pink", "tím": "purple",
    "nâu": "brown", "đen": "black", "trắng": "white", "xám": "grey", "ghi": "grey",
    "bạc": "silver", "to": "large", "lớn": "large", "nhỏ": "small", "bé": "small",
    "cao": "tall", "thấp": "short", "dài": "long", "ngắn": "short",
    "sáng": "bright", "tối": "dark", "đậm": "dark", "nhạt": "light",
}


def _english_target_hint(query: str) -> str:
    """Build an English descriptor from parsed class + attributes for Qwen while preserving raw_query."""
    parsed = parse_query(query)
    if not parsed.class_supported or not parsed.target_class:
        return query
    if parsed.wearing:      # not "black person"
        return f"person wearing {parsed.wearing}"
    en_attrs = [_ATTR_TO_EN.get(a, a) for a in parsed.attributes]
    return " ".join([*en_attrs, parsed.kind[0] if parsed.kind else parsed.target_class])


def _post_json(url: str, body: dict, timeout_s: float) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except socket.timeout as exc:
        raise TimeoutError("verifier_timeout") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, socket.timeout) or "timed out" in str(exc.reason).lower():
            raise TimeoutError("verifier_timeout") from exc
        raise ConnectionError(f"verifier_unavailable: {exc}") from exc


class QwenHttpVerifier:
    """Local OpenAI-compatible Qwen3-VL verifier (e.g., llama-server)."""

    def __init__(self, url: str = DEFAULT_CONFIG["qwen_url"], timeout_s: float = 20.0):
        self.url = url
        self.timeout_s = float(timeout_s)

    def _build_grammar(self, tags: list[str]) -> str:
        # Verdict-first grammar avoids tag-token bias while staying 1-3 tokens total.
        tag_alt = " | ".join(f'"{tag}"' for tag in tags)
        yes_branch = f'"YES " ({tag_alt})'
        if len(tags) >= 2:
            return f'root ::= "NO" | "ASK" | {yes_branch}\n'
        return f'root ::= "NO" | {yes_branch}\n'

    def _decode_tag_reply(self, token: str, tag_to_id: dict[str, str],
                          image_id: str, turn_id: str) -> dict:
        valid_ids = list(tag_to_id.values())
        cleaned = " ".join(str(token or "").strip().split())
        if cleaned.startswith("YES "):
            tag = cleaned[4:]
            if tag in tag_to_id:
                return {"verdict": "selected", "selected_id": tag_to_id[tag],
                        "candidate_ids": [], "image_id": image_id, "turn_id": turn_id}
            return {"verdict": "invalid", "selected_id": tag,
                    "candidate_ids": [], "image_id": image_id, "turn_id": turn_id}
        if cleaned == "ASK" and len(valid_ids) >= 2:
            return {"verdict": "ask", "selected_id": None,
                    "candidate_ids": valid_ids[:2], "image_id": image_id, "turn_id": turn_id}
        if cleaned == "NO":
            return {"verdict": "reject", "selected_id": None,
                    "candidate_ids": [], "image_id": image_id, "turn_id": turn_id}
        return {"verdict": "invalid", "selected_id": cleaned,
                "candidate_ids": [], "image_id": image_id, "turn_id": turn_id}

    def _tile_question(self, crop_jpeg: bytes, count: int, timeout: float):
        """ask(index, question): whether the answer about that tile alone is YES."""
        import cv2
        import numpy as np
        canvas = cv2.imdecode(np.frombuffer(crop_jpeg, np.uint8), cv2.IMREAD_COLOR)
        columns = 1 if count == 1 else 2    # as in build_crop_canvas
        size = canvas.shape[1] // columns

        def ask(index, question):
            y, x = index // columns * size, index % columns * size
            tile = base64.b64encode(cv2.imencode(".jpg", canvas[y:y + size, x:x + size], [int(cv2.IMWRITE_JPEG_QUALITY), 95])[1].tobytes()).decode("ascii")
            data = _post_json(self.url, {
                "temperature": 0, "seed": 42, "max_tokens": 4, "cache_prompt": False, "grammar": 'root ::= "YES" | "NO"',
                "messages": [{"role": "user", "content": [
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + tile}},
                    {"type": "text", "text": f"{question} Reply YES or NO."}]}]}, timeout)
            return data["choices"][0]["message"]["content"].strip() == "YES"
        return ask

    def _of_kind(self, crop_jpeg: bytes, candidates: list[dict], kind: tuple[str, str | None], timeout: float) -> list[dict]:
        """The candidates whose own tile shows the named kind."""
        ask = self._tile_question(crop_jpeg, len(candidates), timeout)

        def shows(index, noun):
            return ask(index, f"Does the picture clearly show a {noun}?")
        wanted, unwanted = kind
        return [c for i, c in enumerate(candidates) if shows(i, wanted) and not (unwanted and shows(i, unwanted))]

    def __call__(self, *, query: str, crop_jpeg: bytes, candidates: list[dict],
                 context_jpeg: bytes | None, image_id: str, turn_id: str,
                 timeout_s: float | None = None, cancel_event=None) -> dict:
        timeout = self.timeout_s if timeout_s is None else float(timeout_s)
        parsed_q = parse_query(query)
        kind = parsed_q.kind
        if kind:
            candidates = _run_cancellable(lambda: self._of_kind(crop_jpeg, candidates, kind, timeout), timeout, cancel_event=cancel_event)
            if not candidates or not (parsed_q.attributes or parsed_q.needs_context_image):   # a colour or a place still needs the question below
                best = max(candidates, key=lambda c: c.get("score") or 0, default=None)
                return {"verdict": "selected" if best else "reject", "selected_id": best and best["candidate_id"],
                        "candidate_ids": [], "image_id": image_id, "turn_id": turn_id}
        if any(c.get("lookalike") for c in candidates):
            ask = self._tile_question(crop_jpeg, len(candidates), timeout)
            candidates = _run_cancellable(lambda: [c for i, c in enumerate(candidates) if not c.get("lookalike") or not ask(
                i, LOOKALIKES[c["class_name"]][2])], timeout, cancel_event=cancel_event)
            sure = next((c for c in candidates if c.get("sure_otherwise")), None)     # that was the only open question
            if sure or not candidates:
                return {"verdict": "selected" if sure else "reject", "selected_id": sure and sure["candidate_id"],
                        "candidate_ids": [], "image_id": image_id, "turn_id": turn_id}
        tag_to_id = {c["tag"]: c["candidate_id"] for c in candidates}
        tags = list(tag_to_id.keys())
        en_hint = candidates[0].get("name_en") or _english_target_hint(query)
        target_line = (
            f"Does a tile clearly show a {en_hint}?"
            if en_hint == query.strip()
            else f"Does a tile clearly show a {en_hint}? (Original request: {query})"
        )
        color_note = (
            f"Pay strict attention to the requested attribute(s): {parsed_q.wearing or ', '.join(_ATTR_TO_EN.get(a, a) for a in parsed_q.attributes)}. "
            "Reject if the color/attribute does not clearly match (e.g. do NOT treat red as pink, or blue as red).\n"
            if parsed_q.attributes else ""
        )
        # Asked only for a bottle, Qwen took a lone red extinguisher for one in 17 of 20 crops; with this line in none. Screens are not named:
        # the back of a monitor is refused without it, and with it doors and chairs next to a screen got other answers.
        others = sorted({c["doubt"] for c in candidates if c.get("doubt") not in (None, "shape", *SCREENS)})
        other_note = "".join(f"A {word} is NOT a {en_hint}: do not choose a tile whose main object is a {word}.\n" for word in others)
        prompt = (
            f"{target_line}\n{other_note}"
            f"Tiles are labeled with yellow tags: {', '.join(tags)}.\n"
            "If a second overview image is provided, use it to check relative position.\n"
            f"{color_note}"
            "- If NO tile clearly matches, reply: NO\n"
            + ("- If two or more tiles clearly match equally and the request does not distinguish them, reply: ASK\n"
               if len(tags) >= 2 else "")
            + "- If exactly ONE tile clearly matches, reply: YES <tag> (for example: YES R1)."
        )
        content = [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(crop_jpeg).decode("ascii")}}]
        if context_jpeg is not None:
            content.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(context_jpeg).decode("ascii")}})
        content.append({"type": "text", "text": prompt})
        body = {
            "temperature": 0,
            "seed": 42,
            "max_tokens": 8,
            "cache_prompt": False,
            "grammar": self._build_grammar(tags),
            "messages": [{"role": "user", "content": content}],
        }

        def send():
            data = _post_json(self.url, body, timeout)
            token = data["choices"][0]["message"]["content"].strip()
            return self._decode_tag_reply(token, tag_to_id, image_id, turn_id)

        return _run_cancellable(send, timeout, cancel_event=cancel_event)


_REQUEST_WORDS = frozenset("tìm chỉ vào đi tới đến lại gần giúp cho tôi mình cái chiếc con cây đôi quả cuộn tấm bộ một".split())
_FILLER_WORDS = _REQUEST_WORDS | frozenset("màu và xem thử giùm hộ nhé bạn ơi với nào hãy đó kia đâu ở đằng phía find point at go to the a an approach please".split())


class QwenHttpGrounder:
    """Proposes boxes for things YOLO has no class for ("bình cứu hỏa"). A proposal only: the verifier still decides on the crops."""
    BOX = '"{\\"bbox_2d\\": [" n ", " n ", " n ", " n "]}"'
    GRAMMAR = f'root ::= "[]" | "[" box (", " box){{0,2}} "]"\nbox ::= {BOX}\nn ::= [0-9] | [1-9] [0-9] | [1-9] [0-9] [0-9] | "1000"\n'

    def __init__(self, url: str = DEFAULT_CONFIG["qwen_url"], max_edge: int = 1280):
        self.url, self.max_edge = url, max_edge
        self._english: dict[str, str] = {}

    def english(self, query: str, timeout_s: float) -> str:
        """Short English name of the thing. The verifier refuses half of the right crops when it only gets the Vietnamese words."""
        if query not in self._english:
            text = " ".join(_norm(query).split())
            known = next((p for p in sorted(_PHRASE_TO_ENGLISH, key=len, reverse=True) if _contains_phrase(text, p)), None)
            hint = f"{known} -> {_PHRASE_TO_ENGLISH[known]}\n" if known else ""
            if known and set(text.replace(known, " ", 1).split()) <= _REQUEST_WORDS:
                self._english[query] = _PHRASE_TO_ENGLISH[known]
                return self._english[query]
            data = _post_json(self.url, {
                "temperature": 0, "seed": 42, "max_tokens": 24, "cache_prompt": False,
                "grammar": 'root ::= [a-z] [a-z ,-]{1,60}\n',
                "messages": [{"role": "user", "content": (
                    "Translate the object name from Vietnamese to English. Translate only the words that are there and add nothing: "
                    "no colour, material or detail that is not in the Vietnamese.\n"
                    "Tìm cái ghế -> chair\nđi tới hộp quà đỏ -> red gift box\nchỉ vào máy in -> printer\n"
                    "cái gối xanh lá bên trái -> green pillow on the left\n" + hint + query + " ->")}]}, timeout_s)
            self._english[query] = " ".join(data["choices"][0]["message"]["content"].split())
        return self._english[query]

    def __call__(self, image_bgr, query: str, *, image_id: str, turn_id: str, timeout_s: float) -> list[dict]:
        import cv2
        name = self.english(query, timeout_s)
        h, w = image_bgr.shape[:2]
        scale = min(1.0, self.max_edge / max(h, w))
        small = cv2.resize(image_bgr, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA) if scale < 1 else image_bgr
        ok, jpeg = cv2.imencode(".jpg", small, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
        if not ok:
            raise RuntimeError("failed to encode the view")
        prompt = (f"Locate every {name} in the image. "
                  'Output a JSON list like [{"bbox_2d": [x1, y1, x2, y2]}], at most 3 boxes. '
                  "If no object clearly matches, output [].")
        body = {"temperature": 0, "seed": 42, "max_tokens": 120, "cache_prompt": False, "grammar": self.GRAMMAR,
                "messages": [{"role": "user", "content": [
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpeg.tobytes()).decode("ascii")}},
                    {"type": "text", "text": prompt}]}]}
        data = _post_json(self.url, body, timeout_s)
        found = []
        for item in json.loads(data["choices"][0]["message"]["content"]):
            x0, y0, x1, y1 = (v / 1000 * side for v, side in zip(item["bbox_2d"], (w, h, w, h)))
            if x1 <= x0 + 1 or y1 <= y0 + 1 or any(_same_box((x0, y0, x1, y1), c["bbox_px"]) for c in found):
                continue
            candidate = _candidate((x0, y0, x1, y1), query, None, (w, h), image_id, turn_id, len(found) + 1)
            if candidate is not None:
                found.append({**candidate, "name_en": name})
        return found


def _box_list_from_norm(box: dict) -> list[float]:
    return [box["x_min"] / 1000.0, box["y_min"] / 1000.0, box["x_max"] / 1000.0, box["y_max"] / 1000.0]


class OpenAIVerifier:
    """Adapter around an OpenAI-style query_fn(request, timeout_s) returning JSON text."""

    def __init__(self, query_fn, config: dict | None = None):
        self.query_fn = query_fn
        self.config = dict(config or {})

    def __call__(self, *, query: str, crop_jpeg: bytes, candidates: list[dict],
                 context_jpeg: bytes | None, image_id: str, turn_id: str,
                 timeout_s: float | None = None, cancel_event=None) -> dict:
        timeout = float(timeout_s if timeout_s is not None else self.config.get("timeout_s", 20.0))
        valid_ids = [c["candidate_id"] for c in candidates]
        mapping = ", ".join(f"{c['tag']}={c['candidate_id']}" for c in candidates)
        schema = {
            "type": "object", "additionalProperties": False,
            "properties": {
                "verdict": {"type": "string", "enum": ["selected", "ask", "reject"]},
                "selected_id": {"anyOf": [{"type": "string", "enum": valid_ids}, {"type": "null"}]},
                "clarification": {"type": ["string", "null"]},
            },
            "required": ["verdict", "selected_id", "clarification"],
        }
        content = [
            {"type": "input_image", "image_url": "data:image/jpeg;base64," + base64.b64encode(crop_jpeg).decode("ascii"),
             "detail": self.config.get("image_detail", "high")}
        ]
        if context_jpeg is not None:
            content.append({
                "type": "input_image",
                "image_url": "data:image/jpeg;base64," + base64.b64encode(context_jpeg).decode("ascii"),
                "detail": "low",
            })
        content.append({
            "type": "input_text",
            "text": (
                f"User request: {query}\n"
                f"Candidate regions in the labeled tile image: {mapping}.\n"
                "Choose one candidate_id if it uniquely matches the request and all attributes. "
                "Use verdict='ask' if multiple match equally, or verdict='reject' if none match."
            ),
        })
        request = {
            "model": self.config.get("model", "gpt-6.1-sol"),
            "input": [{"role": "user", "content": content}],
            "text": {"format": {"type": "json_schema", "name": "front_gate_verdict", "strict": True, "schema": schema}},
            "max_output_tokens": int(self.config.get("max_output_tokens", 128)),
        }
        resp = self.query_fn(request, timeout)
        if isinstance(resp, dict) and "verdict" in resp:
            parsed = dict(resp)
        else:
            raw_text = resp.get("output_text") if isinstance(resp, dict) else str(resp)
            parsed = json.loads(raw_text)
        parsed["image_id"] = image_id
        parsed["turn_id"] = turn_id
        if parsed.get("verdict") == "ask" and "candidate_ids" not in parsed:
            parsed["candidate_ids"] = valid_ids[:2] if len(valid_ids) >= 2 else []
        return parsed


class FrontGatePipeline:
    """Shared coarse-to-fine evaluation pipeline with bounded fallback and strict turn/ID guards."""

    def __init__(self, config: dict | None = None, *, detector=None, verifier=None, full_image_fallback=None, grounder=None):
        self.config = validate_front_gate_config(config)
        if detector is not None:
            self.detector = detector
        elif self.config.get("yolo_model_path"):
            self.detector = Yolo26Detector(self.config["yolo_model_path"], threads=self.config["yolo_threads"])
        else:
            self.detector = None
        if verifier is not None:
            self.verifier = verifier
        elif self.config["verifier_backend"] == "qwen":
            self.verifier = QwenHttpVerifier(self.config["qwen_url"], timeout_s=self.config["verifier_timeout_s"])
        else:
            self.verifier = None
        self.full_image_fallback = full_image_fallback
        self.grounder = grounder  # proposes the boxes of things YOLO has no class for
        self._lock = threading.Lock()
        self.reset_stats()

    def reset_stats(self):
        with self._lock:
            self.stats = {
                "detector_calls": 0,
                "verifier_calls": 0,
                "verifier_skipped": 0,
                "fallback_calls": 0,
                "cancelled_drops": 0,
                "invalid_id_rejects": 0,
                "stale_drops": 0,
                "detector_errors": 0,
                "verifier_errors": 0,
                "verifier_timeouts": 0,
                "context_images_sent": 0,
                "detector_ms": [],
                "verifier_ms": [],
                "views": [],
            }

    def snapshot_stats(self) -> dict:
        with self._lock:
            return json.loads(json.dumps(self.stats))

    def _record_view(self, entry: dict):
        with self._lock:
            self.stats["views"].append(entry)

    def _take_fallback_slot(self, budget_left: int | None) -> bool:
        with self._lock:
            limit = self.config["max_fallback_calls"]
            if self.stats["fallback_calls"] >= limit:
                return False
            if budget_left is not None and budget_left <= 0:
                return False
            self.stats["fallback_calls"] += 1
            return True

    def _is_cancelled(self, cancel_event) -> bool:
        if cancel_event is None:
            return False
        if callable(cancel_event):
            return bool(cancel_event())
        return bool(cancel_event.is_set())

    def _cancelled_result(self, *, image_id: str, turn_id: str, parsed: ParsedQuery,
                          gate_status: str = "cancelled", detector_ms: float = 0.0,
                          verifier_ms: float = 0.0, verifier_called: bool = False) -> dict:
        with self._lock:
            self.stats["cancelled_drops"] += 1
        out = {
            "decision": "not_found",
            "cancelled": True,
            "gate_status": gate_status,
            "verifier_status": "cancelled",
            "verifier_called": verifier_called,
            "selected_id": None,
            "image_id": image_id,
            "turn_id": turn_id,
            "target_class": parsed.target_class,
            "class_supported": parsed.class_supported,
            "needs_context_image": parsed.needs_context_image,
            "scope": parsed.scope,
            "detector_ms": round(detector_ms, 3),
            "verifier_ms": round(verifier_ms, 3),
            "reason": "Mình dừng rồi.",
            "candidates": [],
        }
        self._record_view({k: out[k] for k in ("image_id", "turn_id", "gate_status", "verifier_status",
                                               "verifier_called", "selected_id", "decision", "detector_ms", "verifier_ms")})
        return out

    def evaluate_view(self, image_bgr, raw_query: str, *, image_id: str, turn_id: str,
                      action: str | None = None, scope: str | None = None,
                      cancel_event=None, fallback_budget: int | None = None, candidate_filter=None) -> dict:
        """Run the shared coarse-to-fine gate on a single frame. candidate_filter: which detections the verifier may see."""
        others = []

        def look(whole: bool) -> dict:
            return self._evaluate(image_bgr, raw_query, image_id=image_id, turn_id=turn_id, action=action, scope=scope,
                                  cancel_event=cancel_event, fallback_budget=fallback_budget, candidate_filter=candidate_filter,
                                  whole=whole, others=others)
        out = look(False)
        if others:
            out["lookalikes"] = others
            parsed = parse_query(raw_query, action=action)
            if (out["decision"] == "not_found" and out["verifier_status"] in ("skipped", "rejected") and not parsed.attributes
                    and not parsed.needs_context_image and any(_contains_phrase(_norm(raw_query), word) for word in LAPTOP_WILL_DO)):
                return {**self._selected(max(others, key=lambda c: c["score"]), parsed, others, out["quality"], image_id=image_id, turn_id=turn_id,
                                         detector_ms=out["detector_ms"], verifier_status=out["verifier_status"], verifier_called=out["verifier_called"],
                                         used_context_image=False, verifier_ms=out["verifier_ms"]), "second_best": True}
        if (self.grounder is None or getattr(self.detector, "open_vocabulary", False) or out["target_class"] not in SECOND_LOOK or out["decision"] != "not_found" or out.get("cancelled")
                or out["verifier_status"] not in ("skipped", "rejected") or out.get("fallback_reason") not in (None, "blurry_image")):
            return out
        again = look(True)
        return {**again, "second_look": True, "detector_ms": round(out["detector_ms"] + again["detector_ms"], 3),
                "verifier_ms": round(out["verifier_ms"] + again["verifier_ms"], 3)}

    def _sure(self, candidates: list[dict], parsed: ParsedQuery) -> dict | None:
        """The box that needs no verifier: YOLOE is sure, no other word fits it better and no word of TELLING or LOOKALIKES speaks against it. A colour or a place next to
        another thing still goes to the verifier, and so does a place that it refused earlier in this search; "bên phải" at the end only means the box furthest to that side."""
        limit = self.config["sure_score"]
        if limit is not None and getattr(self.detector, "open_vocabulary", False):
            # Chosen seconds ago, and the same word again in the same direction. Qwen refused the small dark extinguisher
            # here, and the robot searched a second time (2026-12-24).
            # Not for a person by the clothes: somebody else may stand that close, or walk there.
            same = None if parsed.wearing else next((c for c in candidates if c.get("same_place_deg", math.inf) <= SAME_PLACE_DEG and not c.get("doubt") and not c.get("lookalike") and not c.get("refused_before")), None)
            if same is not None:
                return same
        if limit is None or parsed.attributes or parsed.kind or not getattr(self.detector, "open_vocabulary", False):
            return None
        sure = [c for c in candidates if (c.get("score") or 0) >= limit and not c.get("rival") and not c.get("doubt") and not c.get("lookalike") and not c.get("refused_before")]
        if parsed.target_class in NEAREST_FIRST and not parsed.needs_context_image:
            whole = [c for c in sure if c["bbox_norm_1000"]["x_min"] > 2 and max(c["bbox_norm_1000"][k] for k in ("x_max", "y_max")) < 998]
            if whole:       # a corner at the edge of the picture may be anything
                return max(whole, key=lambda c: c["bbox_px"][3])
        if not sure or not parsed.needs_context_image:
            return max(sure, key=lambda c: c["score"], default=None)
        from search import named_side, seen_from_robot
        if not seen_from_robot(parsed.raw_query):
            return None
        side = named_side(parsed.raw_query)
        return min(sure, key=lambda c: (side * (c["bbox_px"][0] + c["bbox_px"][2]), -c["score"]))

    def _selected(self, chosen: dict, parsed: ParsedQuery, candidates: list[dict], quality: dict, *, image_id: str, turn_id: str,
                  detector_ms: float, reason: str | None = None, **verifier) -> dict:
        out = {
            "decision": "selected",
            "gate_status": "candidates",
            **verifier,
            "selected_id": chosen["candidate_id"],
            "selected_candidate": chosen,
            "bbox": _box_list_from_norm(chosen["bbox_norm_1000"]),
            "bbox_norm_1000": chosen["bbox_norm_1000"],
            "identity_key": f"{parsed.target_class}:{chosen['candidate_id']}",
            "label": parsed.raw_query,
            "image_id": image_id,
            "turn_id": turn_id,
            "target_class": parsed.target_class,
            "class_supported": True,
            "needs_context_image": parsed.needs_context_image,
            "scope": parsed.scope,
            "quality": quality,
            "detector_ms": round(detector_ms, 3),
            "candidate_count": len(candidates),
            "candidates": candidates,
            "reason": reason,
        }
        self._record_view({k: out[k] for k in ("image_id", "turn_id", "gate_status", "verifier_status",
                                               "verifier_called", "used_context_image", "selected_id",
                                               "decision", "detector_ms", "verifier_ms")})
        return out

    def _look_wider(self, image_bgr, parsed: ParsedQuery, candidates: list[dict], *, image_id: str, turn_id: str, cancel_event) -> str | None:
        """The verifier said no: ask once more about the boxes that YOLO has a reason for, with more of the room around them. The chosen
        id or None. Not for a colour or a place next to another thing: there the "no" is about something that YOLO knows nothing of."""
        def narrow(c):
            x0, y0, x1, y1 = c["bbox_px"]
            return y1 - y0 >= NARROW * (x1 - x0) and (c.get("score") or 0) >= WIDER_SCORE
        again = [c for c in candidates if not c.get("doubt") and not c.get("lookalike") and not c.get("remembered") and narrow(c)]
        if not again or parsed.attributes or parsed.needs_context_image or self.config["sure_score"] is None or not getattr(self.detector, "open_vocabulary", False):
            return None
        began = time.perf_counter()
        try:
            with self._lock:
                self.stats["verifier_calls"] += 1
            crops = build_crop_canvas(image_bgr, again, padding_fraction=WIDER_PADDING, tile_size=self.config["tile_size"],
                                      jpeg_quality=self.config["jpeg_quality"])
            reply = _run_cancellable(
                lambda: self.verifier(query=parsed.raw_query, crop_jpeg=crops, candidates=again, context_jpeg=None, image_id=image_id,
                                      turn_id=turn_id, timeout_s=self.config["verifier_timeout_s"], cancel_event=cancel_event),
                self.config["verifier_timeout_s"], cancel_event=cancel_event)
        except InterruptedError:
            raise
        except Exception:       # the first answer stands
            with self._lock:
                self.stats["verifier_errors"] += 1
            return None
        finally:
            with self._lock:
                self.stats["verifier_ms"].append(round((time.perf_counter() - began) * 1000.0, 3))
        ok, checked = validate_verifier_reply(reply, image_id=image_id, turn_id=turn_id, valid_ids={c["candidate_id"] for c in again})
        return checked["selected_id"] if ok and checked["verdict"] == "selected" else None

    def _evaluate(self, image_bgr, raw_query: str, *, image_id: str, turn_id: str, action: str | None, scope: str | None,
                  cancel_event, fallback_budget: int | None, candidate_filter, whole: bool, others: list[dict]) -> dict:
        """whole: Qwen proposes the boxes from the whole picture instead of YOLO. others: filled with the boxes that are a word of LOOKALIKES for sure."""
        parsed = parse_query(raw_query, action=action)
        if scope is not None:
            parsed = ParsedQuery(parsed.raw_query, parsed.target_class, parsed.class_supported,
                                 parsed.attributes, parsed.needs_context_image, scope,
                                 parsed.scene_description, parsed.unsupported_reason)
        if self._is_cancelled(cancel_event):
            return self._cancelled_result(image_id=image_id, turn_id=turn_id, parsed=parsed)

        # A thing without a COCO class that the open-vocabulary model knows goes the YOLO way too.
        word = None
        if not parsed.class_supported and not parsed.scene_description and getattr(self.detector, "open_vocabulary", False):
            word = vocabulary_word(raw_query)
            if word in self.detector.names:
                parsed = replace(parsed, target_class=word, class_supported=True, unsupported_reason=None)
            else:
                word = None

        quality = assess_image_quality(image_bgr, self.config)
        unassessable_reason = None
        if not quality["ok"]:
            unassessable_reason = quality["reason"]
        elif not parsed.class_supported and (self.grounder is None or parsed.scene_description):
            unassessable_reason = parsed.unsupported_reason or "unsupported_class"
        elif parsed.class_supported and self.detector is None:
            unassessable_reason = "detector_unavailable"

        by_yolo = parsed.class_supported and not whole
        detector_ms = 0.0
        candidates: list[dict] = []
        # A dark room with plain walls measures like a blurred picture. So look anyway: what is found counts once it is
        # verified, and only "nothing found" stays without a conclusion.
        blurry = unassessable_reason == "blurry_image" and not parsed.scene_description and (
            self.detector if by_yolo else self.grounder) is not None
        if unassessable_reason is None or blurry:
            t0 = time.perf_counter()
            try:
                with self._lock:
                    self.stats["detector_calls"] += 1
                if by_yolo:
                    candidates = self.detector.detect(
                        image_bgr, parsed.target_class, image_id=image_id, turn_id=turn_id,
                        score_threshold=self.config["score_threshold"]
                        if not getattr(self.detector, "open_vocabulary", False) else self.config["word_thresholds"].get(
                            parsed.target_class, self.config["open_score_threshold"]),
                        max_candidates=self.config["max_candidates"],
                    )
                    if word:  # the verifier needs the English name, not the Vietnamese request
                        name = " ".join([*(_ATTR_TO_EN.get(a, a) for a in parsed.attributes), word])
                        candidates = [{**candidate, "name_en": name} for candidate in candidates]
                else:
                    timeout_s = self.config["verifier_timeout_s"]
                    candidates = _run_cancellable(
                        lambda: self.grounder(image_bgr, parsed.raw_query, image_id=image_id, turn_id=turn_id, timeout_s=timeout_s),
                        timeout_s, cancel_event=cancel_event)
                if candidate_filter is not None:
                    candidates = candidate_filter(candidates)
                others.extend(c for c in candidates if c.get("is_lookalike"))
                candidates = [c for c in candidates if not c.get("is_lookalike")]
            except InterruptedError:
                return self._cancelled_result(image_id=image_id, turn_id=turn_id, parsed=parsed)
            except Exception as exc:
                unassessable_reason = (f"detector_error:{type(exc).__name__}" if by_yolo
                                       else "verifier_timeout" if isinstance(exc, TimeoutError) else f"verifier_error:{type(exc).__name__}")
                with self._lock:
                    self.stats["detector_errors"] += 1
            finally:
                detector_ms = (time.perf_counter() - t0) * 1000.0
                with self._lock:
                    self.stats["detector_ms"].append(round(detector_ms, 3))

        if self._is_cancelled(cancel_event):
            return self._cancelled_result(image_id=image_id, turn_id=turn_id, parsed=parsed,
                                          detector_ms=detector_ms)
        if blurry and candidates and unassessable_reason == "blurry_image":
            unassessable_reason = None

        # Case A: Clean image, supported class, zero detections -> SKIP verifier!
        if unassessable_reason is None and not candidates:
            with self._lock:
                self.stats["verifier_skipped"] += 1
            out = {
                "decision": "not_found",
                "gate_status": "no_candidate",
                "verifier_status": "skipped",
                "verifier_called": False,
                "verifier_skipped_reason": "no_candidate_clear_supported",
                "selected_id": None,
                "image_id": image_id,
                "turn_id": turn_id,
                "target_class": parsed.target_class,
                "class_supported": True,
                "needs_context_image": parsed.needs_context_image,
                "scope": parsed.scope,
                "quality": quality,
                "detector_ms": round(detector_ms, 3),
                "verifier_ms": 0.0,
                "candidate_count": 0,
                "candidates": [],
                "reason": ("Mình chưa thấy vật đó trong khung hình trước mặt."
                           if parsed.scope == "current_view" else None),
            }
            self._record_view({k: out[k] for k in ("image_id", "turn_id", "gate_status", "verifier_status",
                                                   "verifier_called", "selected_id", "decision", "detector_ms", "verifier_ms")})
            return out

        # Case B: Unassessable (blurry / bad image / unsupported class / detector error) -> bounded fallback.
        if unassessable_reason is not None:
            allow_fb = (
                (unassessable_reason in ("blurry_image", "too_dark", "too_bright") and self.config["fallback_on_blur"])
                or (unassessable_reason.startswith("unsupported") and self.config["fallback_on_unsupported"])
                or ((unassessable_reason.startswith("detector_error") or unassessable_reason == "detector_unavailable")
                    and self.config["fallback_on_detector_error"])
            )
            if allow_fb and self.full_image_fallback is not None and self._take_fallback_slot(fallback_budget):
                v0 = time.perf_counter()
                try:
                    with self._lock:
                        self.stats["verifier_calls"] += 1
                    fb_res = _run_cancellable(
                        lambda: self.full_image_fallback(
                            image_bgr=image_bgr, query=parsed.raw_query,
                            image_id=image_id, turn_id=turn_id,
                            timeout_s=self.config["verifier_timeout_s"],
                            cancel_event=cancel_event,
                        ),
                        self.config["verifier_timeout_s"],
                        cancel_event=cancel_event,
                    )
                    vms = (time.perf_counter() - v0) * 1000.0
                    with self._lock:
                        self.stats["verifier_ms"].append(round(vms, 3))
                    if self._is_cancelled(cancel_event):
                        return self._cancelled_result(image_id=image_id, turn_id=turn_id, parsed=parsed,
                                                      gate_status="unassessable", detector_ms=detector_ms,
                                                      verifier_ms=vms, verifier_called=True)
                    if isinstance(fb_res, dict) and fb_res.get("turn_id") == turn_id and fb_res.get("image_id") == image_id:
                        decision = fb_res.get("decision", "not_found")
                        if decision in ("selected", "ask", "not_found"):
                            out = {
                                **fb_res,
                                "decision": decision,
                                "gate_status": "unassessable",
                                "fallback_reason": unassessable_reason,
                                "fallback_used": True,
                                "verifier_status": "fallback_called",
                                "verifier_called": True,
                                "detector_ms": round(detector_ms, 3),
                                "verifier_ms": round(vms, 3),
                                "target_class": parsed.target_class,
                                "class_supported": parsed.class_supported,
                                "scope": parsed.scope,
                                "quality": quality,
                            }
                            self._record_view({"image_id": image_id, "turn_id": turn_id, "gate_status": "unassessable",
                                               "fallback_reason": unassessable_reason, "verifier_status": "fallback_called",
                                               "verifier_called": True, "selected_id": out.get("selected_id"),
                                               "decision": decision, "detector_ms": out["detector_ms"], "verifier_ms": out["verifier_ms"]})
                            return out
                    with self._lock:
                        self.stats["stale_drops"] += 1
                    unassessable_reason = "fallback_stale_or_invalid"
                except InterruptedError:
                    return self._cancelled_result(image_id=image_id, turn_id=turn_id, parsed=parsed,
                                                  gate_status="unassessable", detector_ms=detector_ms,
                                                  verifier_ms=(time.perf_counter() - v0) * 1000.0, verifier_called=True)
                except TimeoutError:
                    with self._lock:
                        self.stats["verifier_timeouts"] += 1
                    unassessable_reason = "verifier_timeout"
                except Exception as exc:
                    with self._lock:
                        self.stats["verifier_errors"] += 1
                    unassessable_reason = f"verifier_error:{type(exc).__name__}"

            human_reason = {
                "blurry_image": "Ảnh trước mặt chưa đủ rõ nên mình chưa kết luận được.",
                "bad_image": "Ảnh hiện tại bị lỗi nên mình chưa kiểm tra được.",
                "too_dark": "Khung hình hơi tối nên mình chưa nhìn rõ được.",
                "too_bright": "Khung hình bị chói sáng nên mình chưa nhìn rõ được.",
                "verifier_timeout": "Mình đợi kiểm tra hơi lâu nên chưa kết luận được.",
            }.get(unassessable_reason, "Mình chưa thể kiểm tra chắc chắn vật này trong ảnh hiện tại.")
            out = {
                "decision": "not_found",
                "gate_status": "unassessable",
                "fallback_reason": unassessable_reason,
                "fallback_used": False,
                "verifier_status": ("timeout" if unassessable_reason == "verifier_timeout"
                                    else "error" if str(unassessable_reason).startswith("verifier_error")
                                    else "skipped"),
                "verifier_called": False,
                "selected_id": None,
                "image_id": image_id,
                "turn_id": turn_id,
                "target_class": parsed.target_class,
                "class_supported": parsed.class_supported,
                "needs_context_image": parsed.needs_context_image,
                "scope": parsed.scope,
                "quality": quality,
                "detector_ms": round(detector_ms, 3),
                "verifier_ms": 0.0,
                "candidate_count": 0,
                "candidates": [],
                "reason": human_reason,
            }
            self._record_view({k: out[k] for k in ("image_id", "turn_id", "gate_status", "fallback_reason",
                                                   "verifier_status", "verifier_called", "selected_id",
                                                   "decision", "detector_ms", "verifier_ms")})
            return out

        sure = self._sure(candidates, parsed) if by_yolo else None
        if sure is not None:
            with self._lock:
                self.stats["verifier_skipped"] += 1
            return self._selected(sure, parsed, candidates, quality, image_id=image_id, turn_id=turn_id, detector_ms=detector_ms,
                                  verifier_status="skipped", verifier_called=False, verifier_skipped_reason="detector_sure",
                                  used_context_image=False, verifier_ms=0.0)

        if by_yolo:
            almost = self._sure([{**c, "lookalike": None} for c in candidates if c.get("lookalike")], parsed)
            candidates = [{**c, "sure_otherwise": True} if almost and c["candidate_id"] == almost["candidate_id"] else c for c in candidates]

        # Case C: Candidates found -> crop + optional context overview -> verify & validate ownership.
        if self.verifier is None:
            out = {
                "decision": "not_found",
                "gate_status": "candidates",
                "verifier_status": "unavailable",
                "verifier_called": False,
                "selected_id": None,
                "image_id": image_id,
                "turn_id": turn_id,
                "target_class": parsed.target_class,
                "class_supported": True,
                "needs_context_image": parsed.needs_context_image,
                "scope": parsed.scope,
                "quality": quality,
                "detector_ms": round(detector_ms, 3),
                "verifier_ms": 0.0,
                "candidate_count": len(candidates),
                "candidates": candidates,
                "reason": "Bộ xác minh đang chưa sẵn sàng nên mình chưa dám chọn vật.",
            }
            self._record_view({k: out[k] for k in ("image_id", "turn_id", "gate_status", "verifier_status",
                                                   "verifier_called", "selected_id", "decision", "detector_ms", "verifier_ms")})
            return out

        use_context = bool(parsed.needs_context_image or self.config["include_context_always"])
        crop_jpeg = build_crop_canvas(
            image_bgr, candidates,
            padding_fraction=self.config["crop_padding_fraction"],
            tile_size=self.config["tile_size"],
            jpeg_quality=self.config["jpeg_quality"],
        )
        context_jpeg = (
            build_context_overview(image_bgr, candidates, jpeg_quality=self.config["jpeg_quality"])
            if use_context else None
        )
        if use_context:
            with self._lock:
                self.stats["context_images_sent"] += 1

        by_id = {c["candidate_id"]: c for c in candidates}
        v0 = time.perf_counter()
        raw_reply = None
        verifier_status = "called"
        verifier_error = None
        try:
            with self._lock:
                self.stats["verifier_calls"] += 1
            raw_reply = _run_cancellable(
                lambda: self.verifier(
                    query=parsed.raw_query,
                    crop_jpeg=crop_jpeg,
                    candidates=candidates,
                    context_jpeg=context_jpeg,
                    image_id=image_id,
                    turn_id=turn_id,
                    timeout_s=self.config["verifier_timeout_s"],
                    cancel_event=cancel_event,
                ),
                self.config["verifier_timeout_s"],
                cancel_event=cancel_event,
            )
        except InterruptedError:
            return self._cancelled_result(image_id=image_id, turn_id=turn_id, parsed=parsed,
                                          gate_status="candidates", detector_ms=detector_ms,
                                          verifier_ms=(time.perf_counter() - v0) * 1000.0,
                                          verifier_called=True)
        except TimeoutError:
            verifier_status = "timeout"
            verifier_error = "verifier_timeout"
            with self._lock:
                self.stats["verifier_timeouts"] += 1
        except ConnectionError as exc:
            verifier_status = "unavailable"
            verifier_error = str(exc)
            with self._lock:
                self.stats["verifier_errors"] += 1
        except Exception as exc:
            verifier_status = "error"
            verifier_error = f"{type(exc).__name__}: {exc}"
            with self._lock:
                self.stats["verifier_errors"] += 1
        finally:
            verifier_ms = (time.perf_counter() - v0) * 1000.0
            with self._lock:
                self.stats["verifier_ms"].append(round(verifier_ms, 3))

        if self._is_cancelled(cancel_event):
            return self._cancelled_result(image_id=image_id, turn_id=turn_id, parsed=parsed,
                                          gate_status="candidates", detector_ms=detector_ms,
                                          verifier_ms=verifier_ms, verifier_called=True)

        if verifier_status != "called":
            out = {
                "decision": "not_found",
                "gate_status": "candidates",
                "verifier_status": verifier_status,
                "verifier_error": verifier_error,
                "verifier_called": True,
                "used_context_image": use_context,
                "selected_id": None,
                "image_id": image_id,
                "turn_id": turn_id,
                "target_class": parsed.target_class,
                "class_supported": True,
                "needs_context_image": parsed.needs_context_image,
                "scope": parsed.scope,
                "quality": quality,
                "detector_ms": round(detector_ms, 3),
                "verifier_ms": round(verifier_ms, 3),
                "candidate_count": len(candidates),
                "candidates": candidates,
                "reason": ("Mình đợi xác minh hơi lâu nên chưa dám chọn vật."
                           if verifier_status == "timeout"
                           else "Mình chưa kết nối được bộ xác minh nên chưa dám chọn vật."),
            }
            self._record_view({k: out[k] for k in ("image_id", "turn_id", "gate_status", "verifier_status",
                                                   "verifier_called", "used_context_image", "selected_id",
                                                   "decision", "detector_ms", "verifier_ms")})
            return out

        ok, checked = validate_verifier_reply(
            raw_reply, image_id=image_id, turn_id=turn_id,
            valid_ids=set(by_id), cancelled=self._is_cancelled(cancel_event),
        )
        if not ok:
            err = checked["error"]
            with self._lock:
                if err in ("turn_mismatch", "image_mismatch"):
                    self.stats["stale_drops"] += 1
                elif err == "cancelled":
                    self.stats["cancelled_drops"] += 1
                else:
                    self.stats["invalid_id_rejects"] += 1
            out = {
                "decision": "not_found",
                "gate_status": "candidates",
                "verifier_status": "stale_turn" if err in ("turn_mismatch", "image_mismatch") else err,
                "verifier_error": err,
                "verifier_called": True,
                "used_context_image": use_context,
                "selected_id": None,
                "image_id": image_id,
                "turn_id": turn_id,
                "target_class": parsed.target_class,
                "class_supported": True,
                "needs_context_image": parsed.needs_context_image,
                "scope": parsed.scope,
                "quality": quality,
                "detector_ms": round(detector_ms, 3),
                "verifier_ms": round(verifier_ms, 3),
                "candidate_count": len(candidates),
                "candidates": candidates,
                "reason": "Kết quả xác minh không khớp lượt hoặc vùng ảnh hiện tại nên mình bỏ qua.",
            }
            self._record_view({k: out[k] for k in ("image_id", "turn_id", "gate_status", "verifier_status",
                                                   "verifier_called", "used_context_image", "selected_id",
                                                   "decision", "detector_ms", "verifier_ms")})
            return out

        verdict = checked["verdict"]
        wider = None
        if verdict == "reject" and by_yolo:
            try:
                wider = self._look_wider(image_bgr, parsed, candidates, image_id=image_id, turn_id=turn_id, cancel_event=cancel_event)
            except InterruptedError:
                return self._cancelled_result(image_id=image_id, turn_id=turn_id, parsed=parsed, gate_status="candidates",
                                              detector_ms=detector_ms, verifier_ms=(time.perf_counter() - v0) * 1000.0, verifier_called=True)
            verifier_ms = (time.perf_counter() - v0) * 1000.0
        if wider is not None:
            return self._selected(by_id[wider], parsed, candidates, quality, image_id=image_id, turn_id=turn_id, detector_ms=detector_ms,
                                  verifier_status="selected", verifier_called=True, used_context_image=use_context,
                                  verifier_ms=round(verifier_ms, 3), wider_look=True)
        if verdict == "selected":
            return self._selected(by_id[checked["selected_id"]], parsed, candidates, quality, image_id=image_id, turn_id=turn_id,
                                  detector_ms=detector_ms, verifier_status="selected", verifier_called=True,
                                  used_context_image=use_context, verifier_ms=round(verifier_ms, 3), reason=checked.get("reason") or None)
        if verdict == "ask":
            chosen_cands = [
                {
                    "label": f"{by_id[cid]['class_name']} ({by_id[cid]['tag']})",
                    "candidate_id": cid,
                    "image_id": image_id,
                    "turn_id": turn_id,
                    "bbox": by_id[cid]["bbox_norm_1000"],
                }
                for cid in checked["candidate_ids"]
            ]
            out = {
                "decision": "ask",
                "gate_status": "candidates",
                "verifier_status": "ask",
                "verifier_called": True,
                "used_context_image": use_context,
                "selected_id": None,
                "clarification": checked["clarification"],
                "reason": checked["clarification"],
                "image_id": image_id,
                "turn_id": turn_id,
                "target_class": parsed.target_class,
                "class_supported": True,
                "needs_context_image": parsed.needs_context_image,
                "scope": parsed.scope,
                "quality": quality,
                "detector_ms": round(detector_ms, 3),
                "verifier_ms": round(verifier_ms, 3),
                "candidate_count": len(candidates),
                "candidates": chosen_cands,
            }
        else:
            out = {
                "decision": "not_found",
                "gate_status": "candidates",
                "verifier_status": "rejected",
                "verifier_called": True,
                "used_context_image": use_context,
                "selected_id": None,
                "image_id": image_id,
                "turn_id": turn_id,
                "target_class": parsed.target_class,
                "class_supported": True,
                "needs_context_image": parsed.needs_context_image,
                "scope": parsed.scope,
                "quality": quality,
                "detector_ms": round(detector_ms, 3),
                "verifier_ms": round(verifier_ms, 3),
                "candidate_count": len(candidates),
                "candidates": candidates,
                "similar": parsed.kind is not None and max(c.get("score") or 0 for c in candidates) >= SIMILAR_SCORE,
                "reason": ("Mình thấy có vật gần giống nhưng chưa đúng mô tả trong khung hình trước mặt."
                           if parsed.scope == "current_view" else checked.get("reason") or None),
            }
            if blurry:  # only a verified find counts in an unclear picture: "no" here says nothing about the room
                out.update(gate_status="unassessable", fallback_reason="blurry_image",
                           reason="Ảnh trước mặt chưa đủ rõ nên mình chưa kết luận được.")
        self._record_view({k: out[k] for k in ("image_id", "turn_id", "gate_status", "verifier_status",
                                               "verifier_called", "used_context_image", "selected_id",
                                               "decision", "detector_ms", "verifier_ms")})
        return out
