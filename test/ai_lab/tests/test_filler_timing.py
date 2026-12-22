"""T057: a filler never overlaps the answer, never repeats, and stops at once when it must."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hybrid import filler as f  # noqa: E402

SAMPLES = {"number": [3.0] * 20, "chat": [0.6] * 20, "look": [2.0] * 10 + [8.0] * 10, "rare": [9.0] * 3}
QUESTION = "một trăm hai mươi ba cộng bốn mươi là mấy"


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def make(policy, group="number", question=QUESTION, **over):
    clock = Clock()
    return clock, f.Filler(policy, group, question, clock, samples=SAMPLES, **over)


def wait(clock, filler, until):
    """What a caller does: sleep to the next point of decision, as long as it comes before the answer."""
    said = []
    while filler.due() is not None and filler.due() < until:
        clock.now = filler.due()
        text = filler.tick()
        if text:
            said.append((clock.now, text))
    clock.now = until
    return said


def test_silent_says_nothing():
    clock, filler = make(f.SILENT)
    assert filler.due() is None and wait(clock, filler, 10) == [] and filler.answer_queued() == 10


def test_fixed_speaks_once_at_1_2_seconds():
    clock, filler = make(f.FIXED)
    said = wait(clock, filler, 10)
    assert [at for at, _ in said] == [1.2] and said[0][1] == f.TEXT["number"] and filler.tick() is None


def test_fixed_drops_the_filler_when_the_answer_is_queued_first():
    clock, filler = make(f.FIXED)
    assert wait(clock, filler, 1.0) == []
    assert filler.answer_queued() == 1.0 and filler.due() is None and filler.added_delay == 0
    clock.now = 1.5
    assert filler.tick() is None


def test_answer_during_the_filler_follows_it_directly_and_the_delay_is_measured():
    clock, filler = make(f.FIXED)
    wait(clock, filler, 1.5)
    end = 1.2 + f.duration(f.TEXT["number"])
    assert filler.answer_queued() == pytest.approx(end) and filler.added_delay == pytest.approx(end - 1.5)


def test_answer_after_the_filler_is_not_delayed():
    clock, filler = make(f.FIXED)
    wait(clock, filler, 9.0)
    assert filler.answer_queued() == 9.0 and filler.added_delay == 0


@pytest.mark.parametrize("stop", ["interrupt", "emergency_stop"])
def test_an_interruption_ends_it_at_once(stop):
    clock, filler = make(f.FIXED)
    wait(clock, filler, 1.5)
    getattr(filler, stop)()
    assert filler.spoken == (1.2, 1.5) and filler.due() is None and filler.answer_queued() is None and filler.added_delay == 0


@pytest.mark.parametrize("stop", ["interrupt", "emergency_stop"])
def test_an_interruption_before_the_filler_means_no_filler(stop):
    clock, filler = make(f.FIXED)
    clock.now = 0.5
    getattr(filler, stop)()
    clock.now = 3.0
    assert filler.tick() is None and filler.spoken is None


@pytest.mark.parametrize("group,question,over", [
    ("stop", QUESTION, {}), ("refusal", QUESTION, {}), ("thanks", "cảm ơn bạn nhiều nhiều nhé", {}), ("empty", "", {}),
    ("number", "mấy giờ rồi", {}), ("number", QUESTION, {"error": True}), ("number", QUESTION, {"permission": True}),
])
@pytest.mark.parametrize("policy", [f.FIXED, f.ADAPTIVE])
def test_never_for_these(policy, group, question, over):
    clock, filler = make(policy, group, question, **over)
    assert filler.due() is None and wait(clock, filler, 10) == []


def test_an_error_or_permission_question_found_later_drops_it():
    clock, filler = make(f.FIXED)
    clock.now = 0.4
    filler.drop("error")
    assert filler.due() is None and filler.answer_queued() == 0.4


def test_adaptive_speaks_early_when_the_wait_will_be_long_enough():
    clock, filler = make(f.ADAPTIVE)
    said = wait(clock, filler, 3.0)
    assert [at for at, _ in said] == [pytest.approx(f.ONSET_S)]


def test_adaptive_stays_quiet_when_the_filler_cannot_finish():
    clock, filler = make(f.ADAPTIVE, "chat", "hôm nay bạn thấy trong người thế nào")
    assert wait(clock, filler, 0.6) == []


def test_adaptive_waits_until_the_long_tail_is_what_is_left():
    # half the looks take 2 s, half 8 s: the median left at 0.3 s is already long enough
    clock, filler = make(f.ADAPTIVE, "look", "bạn nhìn xem đây là cái gì")
    assert len(wait(clock, filler, 8.0)) == 1


@pytest.mark.parametrize("group", ["rare", "unheard"])
def test_adaptive_without_enough_development_samples_says_nothing(group):
    clock, filler = make(f.ADAPTIVE, group)
    assert wait(clock, filler, 30) == []


def test_no_sentence_describes_machinery():
    for text in [*f.TEXT.values(), f.DEFAULT]:
        lowered = text.casefold()
        assert not any(word in lowered for word in ("xử lý", "chụp", "camera", "hệ thống", "máy", "model", "mạng", "tải", "dữ liệu"))
        assert "mình" in lowered and f.duration(text) > 0


@pytest.mark.parametrize("policy", [f.SILENT, f.FIXED, f.ADAPTIVE])
def test_the_simulation_never_overlaps(policy):
    turns = [("number", QUESTION, x / 10) for x in range(1, 100)]
    got = f.simulate(policy, turns, SAMPLES)
    assert got["turns"] == 99 and got["overlaps"] == 0


def test_the_simulation_by_hand():
    turns = [("number", QUESTION, 1.0), ("number", QUESTION, 1.5), ("number", QUESTION, 9.0), ("number", QUESTION, 9.0)]
    long = f.duration(f.TEXT["number"])
    got = f.simulate(f.FIXED, turns, SAMPLES)
    assert got["with_filler"] == 0.75
    assert got["first_sound_p50"] == 1.2 and got["first_sound_p95"] == 1.2
    assert got["added_delay_mean"] == pytest.approx((1.2 + long - 1.5) / 4)
    assert got["long_silence"] == 0.5  # the two turns that wait 9 s are silent again after the filler
    silent = f.simulate(f.SILENT, turns, SAMPLES)
    assert (silent["with_filler"], silent["first_sound_p50"], silent["long_silence"], silent["added_delay_mean"]) == (0, 1.5, 0.75, 0)


def test_the_overlap_count_does_not_trust_the_policy(monkeypatch):
    monkeypatch.setattr(f.Filler, "answer_queued", lambda self: self.clock())  # a queue that does not wait
    assert f.simulate(f.FIXED, [("number", QUESTION, 1.5)], SAMPLES)["overlaps"] == 1
