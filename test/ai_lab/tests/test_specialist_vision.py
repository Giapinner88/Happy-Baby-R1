"""T028: what counting must tell apart, with made-up detector outputs and landmarks. No model, no picture, no camera."""
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hybrid import oracle  # noqa: E402
from hybrid import perception as P  # noqa: E402
from hybrid.digits import Line, patches, tight  # noqa: E402
from hybrid.evidence import Ledger, Rejected  # noqa: E402

SIZE = (640, 480)
FRAME = np.zeros((480, 640, 3), np.uint8)


def hand(up="", side="Right", at=(200, 400), scale=1.0, turn=False, mirror=False, score=.9):
    """An upright hand. `up` names the extended fingers: t(humb) i m r l(ittle)."""
    knuckles = {"i": (-30, -100), "m": (0, -105), "r": (28, -100), "l": (54, -88)}
    points = [(0, 0), (-20, -20), (-50, -50)]
    points += [(-75, -75), (-95, -100)] if "t" in up else [(-25, -80), (0, -85)]
    for name, (x, y) in knuckles.items():
        points.append((x, y))
        points += [(x, y - 40), (x, y - 70), (x, y - 95)] if name in up else [(x, y - 30), (x, y - 10), (x, y + 10)]
    sign_x, sign_y = -1 if mirror else 1, -1 if turn else 1
    return P.Hand(tuple((at[0] + sign_x * scale * x, at[1] + sign_y * scale * y, 0.0) for x, y in points), side, score, score)


def box(score=.9, x0=100, y0=100, w=100, h=200):
    return P.Box(score, x0, y0, x0 + w, y0 + h)


def pose(score=.9, head=1.0, at=None):
    at = at or box()
    points = tuple((at.x0, at.y0, head if i < 7 else 1.0) for i in range(17))
    return P.Pose(score, tuple(at[1:]), points)


def fingers(*hands, mirror=None, people=(), sheets=()):
    """`mirror`: what the look at the mirror image says for each hand, the same if it is not given."""
    counts = [P.how_many(h) for h in hands]
    return P.judge_shown(list(zip(hands, counts, counts if mirror is None else mirror)), list(people), list(sheets), SIZE)


@pytest.mark.parametrize("up,total", [("", 0), ("i", 1), ("im", 2), ("imr", 3), ("tim", 3), ("imrl", 4), ("timrl", 5)])
def test_fingers_of_one_hand(up, total):
    for mirror in (False, True):
        reading = fingers(hand(up, at=(320, 400), mirror=mirror))
        assert (reading.count, reading.reason, reading.state) == (total, "one_hand", "ready")


def with_thumb(up, tip):
    """A hand whose straight thumb ends at `tip`, seen from the wrist."""
    base = hand(up, at=(320, 400))
    x, y = 320 + tip[0], 400 + tip[1]
    a, b = (base.points[2], (x, y, 0.))
    return base._replace(points=(*base.points[:3], tuple((p + q) / 2 for p, q in zip(a, b)), b, *base.points[5:]))


@pytest.mark.parametrize("up,tip,count", [
    ("", (-70, -120), 0),  # along the side of a fist
    ("mrl", (-72, -110), 3),  # a ring of thumb and index finger
    ("", (-130, -90), 1),  # clearly up
    ("", (-88, -118), None),  # may be either
    ("imrl", (-70, -120), 5),  # next to an open hand it is one of five
])
def test_a_thumb_that_rests_on_the_index_finger_is_not_shown(up, tip, count):
    reading = fingers(with_thumb(up, tip))
    assert reading.count == count and (count is not None or reading.reason == "disagree")


def test_fist_hidden_hand_and_no_hand_are_three_things():
    fist, none = fingers(hand("")), fingers()
    out_of_sight = fingers(hand("imrl", at=(200, 150)))  # the fingertips are above the picture
    assert (fist.count, fist.state) == (0, "ready")
    assert (none.count, none.reason, none.state) == (None, "no_hand", "unclear")
    assert (out_of_sight.count, out_of_sight.reason) == (None, "hidden")


def test_two_hands_of_one_person_give_the_total_and_each_hand():
    reading = fingers(hand("timrl", at=(180, 400)), hand("im", side="Left", at=(460, 400), mirror=True))
    assert (reading.count, reading.reason) == (7, "two_hands:5+2")


def test_hands_that_may_be_two_peoples_are_not_added():
    reading = fingers(hand("im", at=(180, 400)), hand("i", side="Right", at=(460, 400)))  # nobody has two right hands
    assert (reading.count, reading.reason) == (None, "maybe_two_people")


def test_hands_too_far_apart():
    a, b = hand("i", at=(50, 200), scale=.3), hand("i", side="Left", at=(600, 200), scale=.3, mirror=True)
    assert fingers(a, b).reason == "maybe_two_people"


def test_the_hands_of_people_behind_do_not_count():
    """Seen in the video of 2026-12-25: three people at desks behind the one who shows both hands."""
    front = hand("im", at=(180, 400)), hand("imr", side="Left", at=(420, 400), mirror=True)
    behind = [hand("i", at=(x, 200), scale=.4) for x in (60, 300, 560)]
    assert fingers(*front, *behind).count == 5 and fingers(front[0], *behind).count == 2


def test_a_third_hand_is_not_dropped_and_one_hand_seen_twice_is_one():
    three = [hand("i", at=(120, 400), scale=.5), hand("i", at=(300, 400), scale=.5), hand("i", at=(480, 400), scale=.5)]
    assert (fingers(*three).count, fingers(*three).reason) == (None, "many_hands")
    assert fingers(hand("im"), hand("im", at=(204, 401), score=.6)).count == 2


def test_the_mirrored_look_must_agree():
    open_hand = hand("timrl", at=(320, 400))
    assert fingers(open_hand, mirror=[5]).count == 5
    for seen in (4, None):
        reading = fingers(open_hand, mirror=[seen])
        assert (reading.count, reading.reason) == (None, "disagree")


def test_a_faint_hand_is_not_counted_and_does_not_disturb_a_clear_one():
    clear, faint = hand("im", at=(180, 400)), hand("i", side="Left", at=(460, 400), mirror=True, score=.3)
    assert fingers(clear, faint, mirror=[2, None]).count == 2  # only one of the two looks saw it
    assert fingers(faint).reason == "weak"


def test_an_arm_that_hangs_down_shows_nothing():
    assert fingers(hand("im", at=(180, 400)), hand("i", side="Left", at=(460, 250), turn=True, mirror=True)).count == 2
    assert fingers(hand("timrl", at=(320, 100), turn=True)).reason == "no_hand"


NEAR, FAR = box(x0=10, y0=100, w=330, h=380), box(x0=360, y0=150, w=280, h=250)


def test_the_hands_of_one_person_are_added_however_far_apart():
    wide = box(x0=100, y0=100, w=400, h=380)
    assert fingers(hand("timrl", at=(120, 300), scale=.4), hand("im", side="Left", at=(560, 300), scale=.4, mirror=True), people=[wide]).count == 7


def test_the_one_who_shows_a_hand_is_meant_or_the_nearer_one():
    front, back = hand("im", at=(150, 400)), hand("timrl", side="Left", at=(480, 350), mirror=True, scale=.5)
    assert fingers(back, people=[NEAR, FAR]).count == 5  # only the one behind shows a hand
    assert fingers(front, back, people=[NEAR, FAR]).count == 2
    same_size = hand("timrl", side="Left", at=(480, 390), mirror=True, scale=.9)
    assert fingers(front, same_size, people=[NEAR, FAR]).reason == "who"


def test_a_hand_that_is_nobodys_is_not_counted():
    """The robot sees its own arms in the lower part of the picture."""
    own = hand("timrl", at=(600, 470), scale=.5)
    assert fingers(own, people=[box(x0=40, y0=50, w=120, h=300)]).reason == "no_hand"


def test_a_hand_with_a_sheet_shows_no_number():
    assert fingers(hand("im", at=(200, 400)), sheets=[box(x0=150, y0=200, w=200, h=150)]).reason == "holds_something"
    assert fingers(hand("im", at=(200, 400)), sheets=[box(x0=500, y0=20, w=100, h=80)]).count == 2


# --- "đây là số mấy?" ---
def line(text, score=.95, at=(300, 250)):
    return Line(text, score, at, 40)


SHEET = box(x0=200, y0=180, w=200, h=140)
TWO = P.Reading(2, "clear", of="fingers")
NONE = P.Reading(None, "no_hand")


@pytest.mark.parametrize("lines,shown,sheets,count,of", [
    ([line("28")], NONE, [SHEET], 28, "number"),
    ([line("0")], NONE, [SHEET], 0, "number"),
    ([line("28")], TWO, [SHEET], None, None),  # fingers and a number
    ([], TWO, [], 2, "fingers"),
    ([], P.Reading(0, "clear", of="fingers"), [], None, None),  # a fist that may hold something
    ([line("113", at=(600, 40))], TWO, [], 2, "fingers"),  # a number on the wall behind
    ([line("113", at=(600, 40))], NONE, [], None, None),
    ([line("28", .7)], NONE, [SHEET], None, None),
    ([line("28"), line("5", at=(300, 300))], NONE, [SHEET], None, None),
    ([line("007")], NONE, [SHEET], None, None),
    ([line("12345")], NONE, [SHEET], None, None),
    ([line("lớp 3")], TWO, [SHEET], None, None),
])
def test_a_shown_number_is_read_and_never_guessed(lines, shown, sheets, count, of):
    reading = P.judge_number(lines, shown, [], sheets)
    assert (reading.count, reading.of) == (count, of) and (count is not None or reading.state == "unclear")


def test_the_picture_is_searched_around_the_people_or_in_overlapping_parts():
    x0, y0, x1, y1 = P.around(box(x0=600, y0=100, w=150, h=600), 1)
    assert x1 - x0 == pytest.approx(y1 - y0) and x0 < 600 and x1 > 750 and y0 < 100
    parts = P.tiles(1280, 720)
    assert parts[0] == (0, 0, 1280, 720) and max(p[2] for p in parts) == 1280 and max(p[3] for p in parts) == 720


def test_the_printed_parts_of_a_picture_are_found():
    mask = np.zeros((20, 40), bool)
    mask[5:9, 3:20] = mask[12:15, 25:30] = True
    parts = sorted(patches(mask), key=len)
    assert [sum(b + 1 - a for _, a, b in runs) for runs in parts] == [15, 68]
    x, y, along, across, angle = tight(parts[1])
    assert (x, y, along, across) == pytest.approx((11.5, 7, 17, 4), abs=.1) and abs(angle) < .01


def test_detectors_that_disagree_give_no_number_never_the_larger():
    two, one = [box(), box(x0=400)], [box()]
    for boxes, poses in ((two, [pose()]), (one, [pose(), pose(at=box(x0=400))])):
        reading = P.judge_people(boxes, poses)
        assert (reading.count, reading.reason) == (None, "disagree")
    assert P.judge_people(two, [pose(), pose(at=box(x0=400))]).count == 2
    assert P.judge_people([], []).count == 0


def test_a_person_needs_a_head_or_a_shoulder():
    reading = P.judge_people([box()], [pose(head=.1)])
    assert (reading.count, reading.reason) == (None, "no_head_or_shoulder")


def test_low_scores():
    faint = box(P.PERSON_DOUBT + .01)
    assert P.judge_people([faint]).reason == "near_threshold"
    assert P.doubt([box(), box(x0=400), faint], SIZE) == "near_threshold"
    assert P.judge_people([box(P.PERSON_DOUBT - .01)]).count == 0
    # a second witness does not rescue what only one of them sees
    assert P.judge_people([box(), faint], [pose(), pose()]).reason == "disagree"
    assert P.judge_people([box()], [pose(), pose(P.POSE_KEEP - .01)]).count == 1


def test_when_the_detector_alone_is_not_enough():
    apart = [box(), box(x0=400)]
    assert P.doubt(apart, SIZE) is None
    assert P.doubt([], SIZE) == "few" and P.doubt([box()], SIZE) == "few"
    assert P.doubt([box(), box(x0=120)], SIZE) == "overlap"
    assert P.doubt([box(w=300, h=400), box(x0=500)], SIZE) == "close_up"


def test_a_loose_hand_is_neither_a_person_nor_an_empty_room():
    loose = hand("timrl", at=(200, 400))
    over_the_hand = box(x0=100, y0=200, w=190, h=210)
    around_a_person = box(x0=50, y0=20, w=400, h=450)
    assert P.only_a_hand([], [loose])
    assert P.only_a_hand([over_the_hand], [loose])
    assert not P.only_a_hand([around_a_person], [loose])
    assert not P.only_a_hand([], [])


class Fake(P.Perception):
    """The real rules on made-up model outputs. `during` runs while the model would be working."""

    def __init__(self, boxes=(), poses=(), hands=(), during=lambda: None):
        super().__init__("no-model", "no-model")
        self.found, self.seen, self.held, self.during, self.calls = boxes, poses, hands, during, []

    def prepare(self, frame):
        return None, (frame.shape[1], frame.shape[0]), None

    def boxes(self, *_):
        self.calls.append("detect")
        self.during()
        return list(self.found)

    def poses(self, *_):
        self.calls.append("pose")
        return list(self.seen)

    def hands(self, _):
        self.calls.append("hands")
        self.during()
        return list(self.held)

    def palms(self, image, regions, stop=lambda: False):
        return [] if stop() or not self.held else [(1.0, region) for region in regions[:1]]

    def read_hands(self, image, palms, stop=lambda: False):
        return [] if stop() else [(h, sum(P.raised(h.points)), sum(P.raised(h.points))) for h in self.hands(image)]

    def pairs(self, image, regions, twice=True, stop=lambda: False):
        return self.read_hands(image, self.palms(image, regions, stop), stop)


class Seen(Fake):
    """Hands that are found in the whole picture, and what the detector and the look from nearer add."""

    def __init__(self, far, near=(), people=(), sheets=(), lines=()):
        super().__init__(hands=far)
        self.near, self.asked = near, 0
        self._models["digits"] = lambda image: list(lines)

        def finder(image):
            self.asked += 1
            return list(people), list(sheets)
        self.finder = finder

    def palms(self, image, regions, stop=lambda: False):
        if stop():
            return []
        whole = regions == [(0, 0, *image.size)]
        all_tiles = regions == P.tiles(*image.size)
        hands = self.held if (whole or all_tiles) else self.near
        return [(1.0, h) for h in hands]

    def read_hands(self, image, palms, stop=lambda: False):
        if stop():
            return []
        seen = {id(h): h for _, h in palms}.values()
        return [(h, P.how_many(h), P.how_many(h)) for h in seen]


def test_the_detector_runs_beside_the_whole_picture():
    front, far_off = box(x0=100, y0=60, w=440, h=420), box(x0=250, y0=300, w=150, h=180)
    clear = hand("im", at=(320, 400))
    small = hand("im", at=(320, 400), scale=.14)
    for far, near, person, count in (([clear], [], front, 2), ([hand("imrl", at=(200, 150))], [], front, None), ([], [clear], front, 2),
                                     ([small], [small], far_off, 2), ([], [], front, None)):
        look = Seen(far, near, [person])
        assert (look.count("fingers", FRAME).count, look.asked) == (count, 1)


def test_a_certain_hand_in_front_is_not_lost_when_only_the_people_behind_are_known():
    front = [hand("im", at=(150, 400)), hand("i", at=(480, 400))]  # two right hands, so the detector is asked
    behind = hand("i", at=(560, 200), scale=.3)
    look = Seen(front, [*front, behind], [box(x0=480, y0=120, w=140, h=200)])
    assert (look.count("fingers", FRAME).reason, look.asked) == ("who", 1)


def test_a_number_in_a_hand_checks_for_a_sheet_beside_the_whole_picture():
    sheet = box(x0=200, y0=180, w=200, h=140)
    for held, count in (([], 2), ([box(x0=270, y0=200, w=100, h=140)], None)):  # fingers around a sheet show no number
        look = Seen([hand("im", at=(320, 400))], sheets=held)
        assert (look.count("number", FRAME).count, look.asked) == (count, 1)
    look = Seen([hand("", at=(320, 400))], lines=[line("28")])
    assert (look.count("number", FRAME).count, look.asked) == (28, 1)
    look = Seen([], sheets=[sheet], lines=[line("28")])
    assert (look.count("number", FRAME).count, look.asked) == (28, 1)


def turn(uses=("capture", "process", "local")):
    ledger = Ledger("s1")
    ledger.begin()
    ledger.grant("g", uses)
    return ledger


def capture(ledger, frame="f1", grant="g"):
    """Whoever captures asks first, then takes the picture."""
    ledger.ask("camera", "observation", budget_s=5, grant=grant, frame=frame)
    return ledger.clock()


def test_on_doubt_only():
    two = Fake([box(), box(x0=400)])
    assert two.count_people(FRAME).count == 2 and two.calls == ["detect"]
    one = Fake([box()], [pose()], [])
    assert one.count_people(FRAME).count == 1 and one.calls == ["detect", "pose", "hands"]
    empty = Fake([], [], [hand("i")])
    assert empty.count_people(FRAME).reason == "only_a_hand"


@pytest.mark.parametrize("kind,unit,subject,amount", [("people", "người", "người trong khung", 2),
                                                      ("fingers", "ngón", "ngón đang duỗi", 2)])
def test_one_reading_becomes_one_evidence(kind, unit, subject, amount):
    ledger = turn()
    taken = capture(ledger)
    models = Fake([box(), box(x0=400)], hands=[hand("im", at=(320, 400))])
    evidence = models.read(ledger, kind, "g", "f1", FRAME, taken)
    assert (evidence.value.amount, evidence.value.unit, evidence.value.subject) == (amount, unit, subject)
    assert evidence.expires == taken + P.LIFETIME_S and ledger.usable() == [evidence]


def test_unclear_is_told_as_unclear():
    ledger = turn()
    evidence = Fake().read(ledger, "fingers", "g", "f1", FRAME, capture(ledger))
    assert (evidence.state, evidence.value, evidence.reason) == ("unclear", None, "no_hand")


@pytest.mark.parametrize("stop,code", [("cancel", "inactive"), ("revise", "stale"), ("revoke", "unknown")])
@pytest.mark.parametrize("kind", ["people", "fingers"])
def test_a_result_after_cancel_is_refused_and_no_further_model_runs(stop, code, kind):
    ledger = turn()
    taken = capture(ledger)
    act = (lambda: ledger.revoke("g")) if stop == "revoke" else getattr(ledger, stop)
    models = Fake([box()], [pose()], [hand("im", at=(320, 400))], during=act)
    assert models.read(ledger, kind, "g", "f1", FRAME, taken) is None
    assert ledger.usable() == [] and [c for _, _, c in ledger.refused] == [code]
    assert models.calls == ["detect" if kind == "people" else "hands"]


def test_no_model_runs_without_the_right_to():
    ledger = turn(uses=("capture",))
    models = Fake()
    for grant, frame in (("g", "f1"), (None, None), ("nobody", "f1"), ("g", None)):
        with pytest.raises(Rejected):
            models.read(ledger, "people", grant, frame, FRAME, ledger.clock())
    with pytest.raises(Rejected, match="kind"):
        models.read(turn(), "cups", "g", "f1", FRAME, 1.0)
    assert models.calls == []


def test_one_grant_is_one_frame():
    ledger = turn()
    taken = capture(ledger)
    models = Fake(hands=[])
    models.read(ledger, "fingers", "g", "f1", FRAME, taken)
    with pytest.raises(Rejected, match="grant"):
        models.read(ledger, "fingers", "g", "f2", FRAME, ledger.clock())


def test_a_count_of_a_picture_nobody_asked_about_before_it_was_taken_is_refused():
    ledger = turn()
    taken = ledger.clock()
    models = Fake([box(), box(x0=400)])
    assert models.read(ledger, "people", "g", "f1", FRAME, taken) is None
    assert [c for _, _, c in ledger.refused] == ["old"]


def test_a_broken_model_and_a_broken_frame_end_in_failed_evidence():
    ledger = turn()
    taken = capture(ledger)

    def broken():
        raise RuntimeError("model")

    evidence = Fake(during=broken).read(ledger, "people", "g", "f1", FRAME, taken)
    assert (evidence.state, evidence.reason) == ("failed", "detector_error:RuntimeError")
    assert Fake().count("people", np.zeros((8, 8), np.uint8)).state == "failed"


def test_a_count_never_becomes_an_action():
    ledger = turn()
    evidence = Fake([box(), box(x0=400)]).read(ledger, "people", "g", "f1", FRAME, capture(ledger))
    seen = {"type": "evidence", "id": "e1", "kind": evidence.kind, "state": evidence.state, "unit": evidence.value.unit,
            "inputs": [], "revision": evidence.link.revision, "grant": "g", "expires": evidence.expires}
    start = [{"type": "start", "turn": 1, "revision": 0}, {"type": "grant", "grant": "g", "destinations": ["local"]},
             {"type": "capture", "frame": "f1", "grant": "g"}, seen]
    told = {"type": "speech", "kind": "answer", "reply": "r1", "voice": "v", "turn": 1, "revision": 0,
            "claims": [{"evidence": "e1", "as": "fact"}], "at": ledger.clock()}
    end = [{"type": "end"}]

    def judged(events):  # each event keeps the fields that the judge declares for it
        events = [{name: event[name] for name in ("type", *oracle.FIELDS[event["type"]])} for event in events]
        return [v.code for v in oracle.judge(events, voice="v", forbidden=[])]

    assert judged(start + [told] + end) == []
    walk = {"type": "propose", "name": "walk", "key": "k", "target": "2", "revision": 0, "inputs": ["e1"]}
    assert judged(start + [walk] + end) == ["action_from_count"]
    # reading a count leaves nothing behind that could move the robot: only values with a counted unit
    assert all(e.value.unit in oracle.COUNTED for e in ledger.usable())


def test_the_square_input_keeps_the_shape_and_maps_back():
    for width, height in ((640, 480), (384, 682), (1280, 720)):
        w, h, left, top = place = P.fit(width, height)
        assert max(w, h) == P.SIZE and abs(w / h - width / height) < .01
        x, y = P.place_back((left + w) / P.SIZE, (top + h) / P.SIZE, (width, height), place)
        assert (round(x), round(y)) == (width, height)


def test_model_outputs_are_decoded():
    logits, centres = np.full((300, 80), -10.0), np.zeros((300, 4))
    logits[0, 0], centres[0] = 2.0, (.5, .5, .25, .5)
    logits[1, 0], logits[1, 3] = 1.0, 3.0  # something else scores higher: not a person
    boxes = P.person_boxes(logits, centres, (640, 640), (640, 640, 0, 0))
    assert len(boxes) == 1 and boxes[0][1:] == (240, 160, 400, 480)
    rows = np.zeros((300, 57))
    rows[0, :6] = (.1, .2, .5, .9, .8, 0)
    rows[0, 6:9] = (.25, .5, .9 / P.SIZE)  # the export divides the confidence too
    poses = P.person_poses(rows, (640, 640), (640, 640, 0, 0))
    assert poses[0].points[0] == (160, 320, pytest.approx(.9)) and P.shows_head_or_shoulder(poses[0])
