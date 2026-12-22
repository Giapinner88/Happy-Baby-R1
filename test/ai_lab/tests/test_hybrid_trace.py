"""T013: parallel work is not added up, a missing mark stays missing, a clock never runs backwards."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hybrid import metrics, trace  # noqa: E402


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def make(**over):
    clock = Clock()
    return clock, trace.Trace("train/monotonic", clock, **over)


def play(t, clock, steps):
    for at, *what in steps:
        clock.now = at
        t.mark(*what) if len(what) == 1 else t.source(*what)


OVERLAP = [(0, "end_of_speech"), (0, "yolo", "queued"), (1, "yolo", "started"), (1, "calc", "queued"), (2, "calc", "started"),
           (4, "calc", "finished"), (5, "yolo", "finished"), (6, "first_pcm")]


def test_overlapping_sources_are_not_added():
    clock, t = make()
    play(t, clock, OVERLAP)
    got = t.report("end_of_speech", "first_pcm")
    assert got["sources"] == {"yolo": {"queue_s": 1, "work_s": 4}, "calc": {"queue_s": 1, "work_s": 2}}
    assert (got["parts_sum_s"], got["sources_wall_s"], got["end_to_end_s"]) == (8, 5, 6)
    assert (got["parts_minus_wall_s"], got["parts_minus_end_to_end_s"]) == (3, 2)


def test_sources_in_a_row_do_add():
    clock, t = make()
    play(t, clock, [(0, "a", "queued"), (0, "a", "started"), (2, "a", "finished"), (3, "b", "queued"), (3, "b", "started"), (4, "b", "finished")])
    got = t.report("end_of_speech", "first_pcm")
    assert (got["parts_sum_s"], got["sources_wall_s"], got["parts_minus_wall_s"]) == (3, 3, 0)
    assert got["end_to_end_s"] is None and got["parts_minus_end_to_end_s"] is None


def test_missing_marks_stay_missing_and_say_why():
    clock, t = make()
    play(t, clock, [(0, "end_of_speech"), (1, "yolo", "queued"), (2, "yolo", "started")])
    t.skip("claim_checked", "no number in the answer")
    got = t.report("end_of_speech", "first_useful_sound")
    assert got["marks"]["first_useful_sound"] is None and got["missing"]["first_useful_sound"].startswith("NOT_RUN")
    assert got["missing"]["claim_checked"] == "no number in the answer" and got["missing"]["commit"] == "not recorded"
    assert got["missing"]["yolo.finished"] == "not recorded"
    assert got["sources"]["yolo"] == {"queue_s": 1, "work_s": None}
    assert got["parts_sum_s"] is None and got["sources_wall_s"] is None and got["end_to_end_s"] is None
    assert set(got["marks"]) == {*trace.MARKS, "yolo.queued", "yolo.started", "yolo.finished"}


@pytest.mark.parametrize("steps", [
    [(2, "end_of_speech"), (1, "commit")],                  # the clock itself ran backwards
    [(1, "commit"), (1, "commit")],                         # twice
    [(1, "a", "queued"), (2, "a", "queued")],
    [(1, "shout")],
    [(1, "a", "paused")],
    [(1, "first_useful_sound")],                            # no loudspeaker is measured in the lab
])
def test_bad_marks_are_errors(steps):
    clock, t = make()
    with pytest.raises(ValueError):
        play(t, clock, steps)


@pytest.mark.parametrize("first,second", [
    (("commit", 5.0), ("final_transcript", 4.0)), (("final_transcript", 4.0), ("commit", 5.0)),
    (("first_text", 3.0), ("claim_checked", 2.0)), (("first_pcm", 3.0), ("end_of_answer", 2.0)),
])
def test_marks_that_arrive_late_cannot_run_backwards(first, second):
    _, t = make()
    t.mark(first[0], first[1], "train/monotonic")
    with pytest.raises(ValueError, match="backwards"):
        t.mark(second[0], second[1], "train/monotonic")


def test_source_steps_keep_their_order():
    _, t = make()
    t.source("a", "started", 2.0, "train/monotonic")
    for step, at in (("queued", 3.0), ("finished", 1.0)):
        with pytest.raises(ValueError, match="backwards"):
            t.source("a", step, at, "train/monotonic")
    t.source("a", "queued", 1.0, "train/monotonic")  # reported late, but in order


def test_an_early_commit_is_recorded_not_hidden():
    clock, t = make()
    play(t, clock, [(1, "commit"), (2, "first_pcm")])
    t.mark("end_of_speech", 3.0, "train/monotonic")  # the person was still speaking
    assert t.run_marks()["end_of_speech"] == 3.0
    with pytest.raises(ValueError, match="backwards"):
        t.report("end_of_speech", "first_pcm")


def test_another_clock_is_refused():
    _, t = make()
    for at, name in ((1.0, "laptop/monotonic"), (1.0, None), (float("nan"), "train/monotonic")):
        with pytest.raises(ValueError):
            t.mark("commit", at, name)
    t.mark("commit", 1.0, "train/monotonic")


def test_a_measured_loudspeaker_may_be_marked():
    clock, t = make(speaker_measured=True)
    play(t, clock, [(0, "end_of_speech"), (1, "first_pcm"), (2, "first_useful_sound")])
    assert t.report("end_of_speech", "first_useful_sound")["end_to_end_s"] == 2
    assert t.report("end_of_speech", "first_pcm")["missing"]["end_of_answer"] == "not recorded"


def test_unknown_report_mark_is_refused():
    _, t = make()
    with pytest.raises(ValueError):
        t.report("end_of_speech", "frist_pcm")


def test_marks_go_into_a_run():
    clock, t = make()
    play(t, clock, OVERLAP)
    marks = t.run_marks()
    assert marks["yolo.started"] == 1 and "commit" not in marks
    run = metrics.Run(case="c1", group="g", cluster="c1", branch="A", seed=1, repeat=0, sha="abc", dirty=False, config="cfg", order=0,
                      verdict="PASS", reason="", clock=t.clock_name, marks=marks)
    row = metrics.summary([run], [metrics.Planned("g", "c1", "A", 1, 0)], {"first": metrics.Interval("end_of_speech", "first_pcm")})
    assert row[("g", "A")]["times"]["first"]["p50"] == 6


def test_a_broken_reading_does_not_switch_off_the_clock_check():
    clock, t = make()
    play(t, clock, [(5, "end_of_speech")])
    with pytest.raises(ValueError):
        play(t, clock, [(float("nan"), "commit")])
    with pytest.raises(ValueError, match="backwards"):
        play(t, clock, [(1, "commit")])
