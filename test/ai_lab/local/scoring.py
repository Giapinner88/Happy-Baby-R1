"""Deterministic scoring for ASR, intents and scene questions. Standard library only."""
import math
import re
import unicodedata


def normalise(text):
    """NFC, lower case, every character that is not a letter or digit becomes a space.

    Digits stay digits: "15" against "mười lăm" counts as an error, so callers report
    references without digits separately.
    """
    text = unicodedata.normalize("NFC", text).lower()
    return " ".join("".join(c if c.isalnum() else " " for c in text).split())


def edit_distance(a, b):
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        last, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            last, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, last + (x != y))
    return row[-1]


def error_rates(pairs):
    """Corpus CER and WER over (reference, hypothesis). CER counts spaces."""
    chars = words = char_errors = word_errors = exact = 0
    for ref, hyp in ((normalise(r), normalise(h)) for r, h in pairs):
        char_errors += edit_distance(ref, hyp)
        word_errors += edit_distance(ref.split(), hyp.split())
        chars, words, exact = chars + len(ref), words + len(ref.split()), exact + (ref == hyp)
    return {"n": len(pairs), "exact": exact, "words": words,
            "cer": round(char_errors / chars, 4) if chars else None,
            "wer": round(word_errors / words, 4) if words else None}


def spread(values):
    """n, P50 and P95 by nearest rank. None values are not measurements."""
    seen = sorted(v for v in values if v is not None)
    if not seen:
        return {"n": 0}
    return {"n": len(seen), **{"p%d" % p: round(seen[math.ceil(p / 100 * len(seen)) - 1], 2) for p in (50, 95)}}


def _has(text, option):
    return any(re.search(r"\b%s\b" % re.escape(o.casefold()), text) for o in option.split("|"))


def score_intent(case, result):
    """List of problems for one dev or held-out case. Empty means pass."""
    want = case["expected"]
    if result.error:
        return ["error:" + result.error.code]
    problems = ["must_not_call:" + p.name for p in result.proposals if p.name in want["must_not_call"]]
    got = result.detail.get("intent")
    if got != want["intent"]:
        return problems + ["intent:" + str(got)]
    args = result.proposals[0].args if result.proposals else {}
    text = unicodedata.normalize("NFC", result.text).casefold()
    problems += ["query lacks " + w for w in want.get("query_contains", ())
                 if w not in args.get("query", "").casefold()]
    problems += ["query has " + w for w in want.get("query_lacks", ()) if w in args.get("query", "").casefold()]
    if "args" in want and args != want["args"]:
        problems.append("args")
    return problems + ["answer lacks " + w for w in want.get("answer_contains", ()) if not _has(text, w)]


COLOURS = {  # what counts as naming the colour; a bare "xanh" is ambiguous and fails
    "red": r"đỏ( tươi)?", "blue": r"xanh (dương|lam|da trời|nước biển)( đậm)?", "green": r"(xanh )?(lá cây|lá|lục)",
    "yellow": r"vàng", "magenta": r"hồng( đậm| tím)?|tím( hồng)?|magenta",
    "cyan": r"xanh (lơ|ngọc|ngọc lam|lam nhạt|dương nhạt|da trời|lam)|cyan|lục lam",
}
NUMBERS = ("không", "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín", "mười")
EDGES = {"top": "trên", "bottom": "dưới", "left": "trái", "right": "phải"}


def _count(answer):
    found = [int(w) if w.isdigit() else NUMBERS.index(w) for w in normalise(answer).split()
             if w.isdigit() or w in NUMBERS]
    return found[0] if len(set(found)) == 1 else None


def _sides(answer):
    return {side for side, word in EDGES.items() if word in normalise(answer).split()}


def _colour_list(answer, names):
    items = [re.sub(r"^màu ", "", normalise(x)) for x in answer.split(",")]
    return len(items) == len(names) and all(re.fullmatch(COLOURS[n], x) for n, x in zip(names, items))


# (scene, question, check(answer, key)). The expected value always comes from the scene's own key.
SCENE_QUESTIONS = (
    ("colour_cards", "Có mấy ô màu trong ảnh? Chỉ trả lời bằng một số.",
     lambda a, k: _count(a) == len(k["cards_left_to_right"])),
    ("colour_cards", "Kể màu các ô từ trái sang phải, cách nhau bằng dấu phẩy.",
     lambda a, k: _colour_list(a, [c["colour"] for c in k["cards_left_to_right"]])),
    ("text_large", "Chép lại đúng một dòng chữ trong ảnh.", lambda a, k: normalise(k["text"]) in normalise(a)),
    ("text_small", "Chép lại đúng một dòng chữ trong ảnh.", lambda a, k: normalise(k["text"]) in normalise(a)),
    ("mirror_lr", "Hình tròn nằm bên trái hay bên phải ảnh?",
     lambda a, k: _sides(a) == {s for s in ("left", "right") if k[s]["shape"] == "circle"}),
    ("mirror_lr", "Hình bên phải màu gì? Chỉ nói tên màu.",
     lambda a, k: _colour_list(a, [k["right"]["colour"]])),
    ("orient_upright", "Thanh màu xanh lá nằm sát cạnh nào của ảnh: trên, dưới, trái hay phải?",
     lambda a, k: _sides(a) == {k["green_bar_edge"]}),
    ("orient_upright", "Ô vuông đỏ ở góc nào của ảnh?",
     lambda a, k: _sides(a) == set(k["red_marker_corner"].split("-"))),
    ("orient_rot90cw", "Thanh màu xanh lá nằm sát cạnh nào của ảnh: trên, dưới, trái hay phải?",
     lambda a, k: _sides(a) == {k["green_bar_edge"]}),
    ("orient_rot90cw", "Ô vuông đỏ ở góc nào của ảnh?",
     lambda a, k: _sides(a) == set(k["red_marker_corner"].split("-"))),
    ("two_identical", "Có mấy hình vuông đỏ? Chỉ trả lời bằng một số.", lambda a, k: _count(a) == k["counts"]["red"]),
    ("blank", "Có mấy hình vuông đỏ trong ảnh? Chỉ trả lời bằng một số.", lambda a, k: _count(a) == k["counts"]["red"]),
    ("far_small", "Có mấy chấm xanh dương trong ảnh? Chỉ trả lời bằng một số.",
     lambda a, k: _count(a) == k["counts"]["blue"]),
    ("far_small", "Chấm xanh dương ở góc nào của ảnh?",
     lambda a, k: _sides(a) == {"left" if k["centre"][0] < 640 else "right", "top" if k["centre"][1] < 360 else "bottom"}),
    ("counts", "Có mấy hình tròn vàng? Chỉ trả lời bằng một số.", lambda a, k: _count(a) == k["counts"]["yellow"]),
    ("counts", "Có mấy hình vuông xanh lá? Chỉ trả lời bằng một số.", lambda a, k: _count(a) == k["counts"]["green"]),
    ("payload_texture", "Tả ảnh trong một câu ngắn.", None),  # no answer in the key: timing only
)
