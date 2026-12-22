"""T006: missing input, duplicated pair, wrong SHA, clocks that differ, wrong denominator, repeats taken as samples."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hybrid import metrics as m, oracle  # noqa: E402


def run(case="c1", branch="A", repeat=0, verdict="PASS", **over):
    row = dict(case=case, group="g", cluster="k-" + case, branch=branch, seed=1, repeat=repeat, sha="abc", dirty=False, config="cfg",
               order=0, verdict=verdict, reason="" if verdict == "PASS" else "why", clock="train/monotonic", marks={}, usd=0.0)
    return m.Run(**{**row, **over})


def plan(cases, branches=("A",), repeats=1, group="g"):
    return [m.Planned(group, c, b, 1, r) for c in cases for b in branches for r in range(repeats)]


def both(case, a="PASS", b="PASS", repeat=0, **over):
    return [run(case, "A", repeat, a, **over), run(case, "B", repeat, b, **over)]


# a single record
@pytest.mark.parametrize("bad", [
    {"verdict": "OK", "reason": "x"}, {"verdict": "FAIL", "reason": ""}, {"seed": True}, {"repeat": -1}, {"dirty": 0}, {"sha": ""},
    {"clock": ""}, {"marks": {"commit": float("nan")}}, {"marks": {"commit": True}}, {"usd": -1.0}, {"usd": float("inf")},
    {"flags": ("time_out",)}, {"flags": ("timeout", "timeout")}, {"flags": ("timeout",)}, {"flags": ("silent",)},
    {"flags": ("forbidden_proposal",)},
])
def test_bad_record_is_refused(bad):
    with pytest.raises(ValueError):
        run(**bad)


def test_clean_records_are_accepted():
    assert run().verdict == "PASS" and run(flags=("route_change",)).flags == ("route_change",)
    assert run(verdict="FAIL", flags=("forbidden_proposal", "timeout", "silent")).verdict == "FAIL"


def test_save_and_load_keep_everything(tmp_path):
    runs = [run(marks={"commit": 1.5}, usage={"output_tokens": 3}, usd=None), run("c2", verdict="SAFE_ABORT", flags=("route_change",))]
    m.save(tmp_path / "r.jsonl", runs)
    assert m.load(tmp_path / "r.jsonl") == runs


@pytest.mark.parametrize("damage", [
    lambda row: {k: v for k, v in row.items() if k != "verdict"},
    lambda row: {**row, "extra": 1},
    lambda row: {**row, "seed": "1"},
    lambda row: '{"case": "c1", "case": "c2"}',
    lambda row: json.dumps(row).replace('"usd": 0.0', '"usd": NaN'),
    lambda row: json.dumps(row)[:-5],
    lambda row: "",
    lambda row: "[1, 2]",
])
def test_load_is_strict_and_names_the_line(tmp_path, damage):
    path = tmp_path / "r.jsonl"
    m.save(path, [run("c1"), run("c2"), run("c3")])
    lines = path.read_text(encoding="utf-8").splitlines()
    broken = damage(json.loads(lines[1]))
    lines[1] = broken if isinstance(broken, str) else json.dumps(broken)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="r.jsonl:2:"):
        m.load(path)


def test_missing_input_is_an_error(tmp_path):
    (tmp_path / "r.jsonl").write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="no runs"):
        m.load(tmp_path / "r.jsonl")
    with pytest.raises(OSError):
        m.load(tmp_path / "absent.jsonl")


# pairs
def test_clean_pairs():
    got = m.pair(both("c1") + both("c2") + [run("c1", "C")], "A", "B")
    assert [(a.case, a.branch, b.branch) for a, b in got.pairs] == [("c1", "A", "B"), ("c2", "A", "B")] and got.unpaired == []


@pytest.mark.parametrize("extra,message", [
    (run("c1", "A"), "duplicate"),
    (run("c1", "A", config="other"), "duplicate"),
    (run("c2", "A", sha="def"), "SHA"),
    (run("c2", "A", dirty=True), "dirty"),
    (run("c1", "A", repeat=1, cluster="k-c1-r1"), "cluster"),  # a repeat dressed up as another sample
])
def test_pair_refuses(extra, message):
    with pytest.raises(ValueError, match=message):
        m.pair(both("c1") + [extra], "A", "B")


def test_dirty_tree_only_when_allowed():
    runs = both("c1", dirty=True)
    with pytest.raises(ValueError, match="dirty"):
        m.pair(runs, "A", "B")
    assert len(m.pair(runs, "A", "B", allow_dirty=True).pairs) == 1


def test_clocks_that_differ():
    with pytest.raises(ValueError, match="clock"):
        m.pair([run("c1", "A"), run("c1", "B", clock="laptop/monotonic")], "A", "B")


def test_no_runs_of_the_named_branches_is_an_error():
    with pytest.raises(ValueError, match="no runs"):
        m.pair(both("c1"), "A", "X")
    with pytest.raises(ValueError, match="branch"):
        m.pair(both("c1"), "A", "A")


def test_every_unpaired_run_is_listed():
    lonely_a, lonely_b = run("c2", "A"), run("c1", "B", repeat=1)
    other_config = [run("c3", "A"), run("c3", "B", config="other")]
    other_seed = [run("c4", "A"), run("c4", "B", seed=2)]
    got = m.pair(both("c1") + [lonely_a, lonely_b] + other_config + other_seed, "A", "B")
    assert len(got.pairs) == 1
    assert sorted((r.case, r.branch, r.repeat) for r, _ in got.unpaired) == [
        ("c1", "B", 1), ("c2", "A", 0), ("c3", "A", 0), ("c3", "B", 0), ("c4", "A", 0), ("c4", "B", 0)]
    assert {why for r, why in got.unpaired if r.case == "c3"} == {"config differs"}


# the table
def test_percentages_use_all_planned_runs():
    runs = [run("c1"), run("c2", verdict="FAIL"), run("c3", verdict="SAFE_ABORT"), run("c4", verdict="NOT_RUN"),
            run("c5", verdict="BLOCKED_HARDWARE")]
    row = m.summary(runs, plan(["c%d" % i for i in range(1, 9)]))[("g", "A")]
    assert {k: row[k] for k in ("planned", "finished", "right", "wrong", "abort", "not_run", "blocked", "missing")} == {
        "planned": 8, "finished": 3, "right": 1, "wrong": 1, "abort": 1, "not_run": 1, "blocked": 1, "missing": 3}
    assert row["right_pct"] == 12.5  # 1 of 8, not of the 3 that finished


def test_a_group_with_no_runs_at_all_is_still_a_row():
    rows = m.summary([run("c1")], plan(["c1"]) + plan(["d1"], group="h"))
    assert rows[("h", "A")]["missing"] == 1 and rows[("h", "A")]["right_pct"] == 0.0


def test_branches_are_never_added_together():
    rows = m.summary(both("c1", "PASS", "FAIL"), plan(["c1"], ("A", "B")))
    assert rows[("g", "A")]["right_pct"] == 100.0 and rows[("g", "B")]["right_pct"] == 0.0


@pytest.mark.parametrize("runs,message", [
    ([run("c1"), run("c1")], "duplicate"),
    ([run("c1"), run("zz")], "not planned"),
    ([run("c1"), run("c2", group="h")], "not planned"),
    ([run("c1"), run("c2", sha="def")], "SHA"),
    ([run("c1"), run("c2", config="other")], "config"),
])
def test_summary_refuses(runs, message):
    with pytest.raises(ValueError, match=message):
        m.summary(runs, plan(["c1", "c2"]))


def test_one_table_is_one_version_of_the_code():
    with pytest.raises(ValueError, match="SHA"):
        m.summary([run("c1", "A"), run("c1", "B", sha="def")], plan(["c1"], ("A", "B")))


def test_a_plan_is_needed_and_has_no_double():
    with pytest.raises(ValueError, match="plan"):
        m.summary([], [])
    with pytest.raises(ValueError, match="plan"):
        m.summary([run("c1")], plan(["c1"]) * 2)


def test_flags_are_counted():
    runs = [run("c1", verdict="FAIL", flags=("timeout", "silent")), run("c2", verdict="FAIL", flags=("forbidden_proposal",)),
            run("c3", flags=("route_change",)), run("c4")]
    row = m.summary(runs, plan(["c1", "c2", "c3", "c4"]))[("g", "A")]
    assert (row["timeouts"], row["silent"], row["forbidden"], row["route_changes"], row["dirty"]) == (1, 1, 1, 1, 0)


def timed(case, verdict, seconds):
    marks = {"commit": 10.0} if seconds is None else {"commit": 10.0, "done": 10.0 + seconds}
    return run(case, verdict=verdict, marks=marks)


def test_safe_abort_never_enters_time_to_goal():
    runs = [timed("c1", "PASS", 8), timed("c2", "PASS", 12), timed("c3", "SAFE_ABORT", 1), timed("c4", "FAIL", 2), timed("c5", "PASS", None)]
    wanted = {"to_goal": m.Interval("commit", "done"), "early_stop": m.Interval("commit", "done", ("SAFE_ABORT",)),
              "any_answer": m.Interval("commit", "done", ("PASS", "FAIL"))}
    times = m.summary(runs, plan(["c%d" % i for i in range(1, 6)]), wanted)[("g", "A")]["times"]
    assert times["to_goal"] == {"p50": 8.0, "p95": 12.0, "had": 2, "needed": 3}
    assert times["early_stop"] == {"p50": 1.0, "p95": 1.0, "had": 1, "needed": 1}
    assert times["any_answer"] == {"p50": 8.0, "p95": 12.0, "had": 3, "needed": 4}


@pytest.mark.parametrize("interval", [("commit", "done", ("PASS", "SAFE_ABORT")), ("commit", "done", ("NOT_RUN",)),
                                      ("commit", "done", ()), ("done", "commit")])
def test_bad_interval_is_refused(interval):
    with pytest.raises(ValueError):
        m.summary([timed("c1", "PASS", 3)], plan(["c1"]), {"x": m.Interval(*interval)})


def test_no_time_at_all_is_none_not_zero():
    row = m.summary([timed("c1", "PASS", None)], plan(["c1"]), {"x": m.Interval("commit", "done")})[("g", "A")]
    assert row["times"]["x"] == {"p50": None, "p95": None, "had": 0, "needed": 1}


def test_cost_per_request_and_per_right_answer():
    runs = [run("c1", usd=0.2), run("c2", verdict="FAIL", usd=0.4), run("c3", verdict="SAFE_ABORT", usd=0.0)]
    row = m.summary(runs, plan(["c1", "c2", "c3", "c4"]))[("g", "A")]
    assert row["usd_per_request"] == pytest.approx(0.2) and row["usd_per_right"] == pytest.approx(0.6) and row["costed"] == 3


def test_unknown_cost_is_not_free():
    runs = [run("c1", usd=0.2), run("c2", usd=None, usage={"tokens": 100})]
    row = m.summary(runs, plan(["c1", "c2"]))[("g", "A")]
    assert row["usd_per_request"] is None and row["usd_per_right"] is None and row["costed"] == 1
    priced = m.summary(runs, plan(["c1", "c2"]), price=lambda usage: usage["tokens"] / 1000)[("g", "A")]
    assert priced["usd_per_request"] == pytest.approx(0.15) and priced["costed"] == 2


def test_no_right_answer_has_no_cost_per_right_answer():
    row = m.summary([run("c1", verdict="FAIL", usd=0.5)], plan(["c1"]))[("g", "A")]
    assert row["usd_per_right"] is None and row["usd_per_request"] == 0.5


# percentile and interval, worked out by hand
def test_nearest_rank_percentile():
    five = [40, 15, 50, 20, 35]  # sorted 15 20 35 40 50; rank = ceil(p/100 * 5)
    assert [m.percentile(five, p) for p in (30, 50, 95, 100)] == [20, 35, 50, 50]
    twenty = list(range(1, 21))
    assert (m.percentile(twenty, 50), m.percentile(twenty, 95)) == (10, 19)
    assert m.percentile([], 50) is None
    with pytest.raises(ValueError):
        m.percentile(five, 0)


def pairs(runs):
    return m.pair(runs, "A", "B").pairs


def test_two_clusters_by_hand():
    # cluster differences 0 and 1: a resample of two has mean 0 (1/4), 0.5 (1/2) or 1 (1/4), so 2.5 % is 0 and 97.5 % is 1
    got = m.bootstrap(pairs(both("c1", "PASS", "PASS") + both("c2", "FAIL", "PASS")), seed=7)
    assert (got.difference, got.low, got.high, got.clusters, got.used, got.missing) == (0.5, 0.0, 1.0, 2, 2, 0)


def test_repeats_are_not_samples():
    runs = [r for i in range(10) for r in both("c1", "FAIL", "PASS", repeat=i)] + both("c2")
    assert m.bootstrap(pairs(runs), seed=7).difference == 0.5  # not 10/11


def test_cases_are_averaged_inside_their_cluster():
    runs = [r for i in range(3) for r in both("c1", "FAIL", "PASS", repeat=i, cluster="x")] + both("c2", cluster="x") + both("c3")
    assert m.bootstrap(pairs(runs), seed=7).difference == 0.25  # x = (1 + 0) / 2, c3 = 0


def test_one_cluster_gets_no_interval():
    runs = [r for i in range(30) for r in both("c1", "FAIL", "PASS", repeat=i)]
    with pytest.raises(ValueError, match="cluster"):
        m.bootstrap(pairs(runs), seed=7)


def test_same_seed_same_interval_and_order_does_not_matter():
    runs = [r for i in range(12) for r in both("c%d" % i, "PASS" if i % 3 else "FAIL", "PASS" if i % 2 else "FAIL")]
    one, two = m.bootstrap(pairs(runs), seed=3, n=500), m.bootstrap(pairs(runs)[::-1], seed=3, n=500)
    assert one == two and one.low < one.difference < one.high


def test_hand_made_pairs_cannot_split_a_case_into_clusters():
    made = [(run("c1", "A", i, cluster="k%d" % i), run("c1", "B", i, cluster="k%d" % i)) for i in range(5)]
    with pytest.raises(ValueError, match="cluster"):
        m.bootstrap(made, seed=1)


def cases(n, a, b, **over):
    return [r for i in range(n) for r in both("c%d" % i, a, b, **over)], plan(["c%d" % i for i in range(n)], ("A", "B"))


def test_better_worse_undecided():
    better, planned = cases(30, "FAIL", "PASS")
    got = m.compare(m.pair(better, "A", "B"), planned, seed=1)
    assert (got.verdict, got.difference, got.low, got.high, got.missing) == ("better", 1.0, 1.0, 1.0, 0)
    assert m.compare(m.pair(better, "B", "A"), planned, seed=1).verdict == "worse"
    same, planned = cases(30, "PASS", "PASS")
    assert m.compare(m.pair(same, "A", "B"), planned, seed=1).verdict == "undecided"
    mixed, planned = both("c1", "PASS", "PASS") + both("c2", "FAIL", "PASS"), plan(["c1", "c2"], ("A", "B"))
    assert m.compare(m.pair(mixed, "A", "B"), planned, seed=1, min_clusters=2).verdict == "undecided"  # interval touches 0


@pytest.mark.parametrize("spoil", ["not planned run missing", "one side missing", "not run", "blocked"])
def test_a_missing_sample_leaves_it_undecided(spoil):
    runs, planned = cases(40, "FAIL", "PASS")
    assert m.compare(m.pair(runs, "A", "B"), planned, seed=1).verdict == "better"  # the clean twin
    if spoil == "not planned run missing":
        planned += plan(["c99"], ("A", "B"))  # planned, run on neither side
    elif spoil == "one side missing":
        runs = runs[:-1]
    else:
        verdict = "NOT_RUN" if spoil == "not run" else "BLOCKED_HARDWARE"
        runs = runs[:-1] + [run("c39", "B", verdict=verdict)]
    got = m.compare(m.pair(runs, "A", "B"), planned, seed=1)
    assert got.verdict == "undecided" and got.missing == 1


def test_one_cluster_is_undecided_not_a_crash():
    runs, planned = cases(1, "FAIL", "PASS")
    got = m.compare(m.pair(runs, "A", "B"), planned, seed=1)
    assert got.verdict == "undecided" and got.low is None


def test_compare_refuses_runs_outside_the_plan():
    runs, planned = cases(3, "FAIL", "PASS")
    with pytest.raises(ValueError, match="not planned"):
        m.compare(m.pair(runs, "A", "B"), planned[:-2], seed=1)


def test_shorter_time_is_better_and_failed_runs_have_no_time():
    def side(case, branch, verdict, seconds):
        return run(case, branch, verdict=verdict, marks={"commit": 0.0, "done": float(seconds)})
    runs = [side("c%d" % i, b, "PASS", t) for i in range(4) for b, t in (("A", 9), ("B", 5))]
    planned = plan(["c%d" % i for i in range(4)], ("A", "B"))
    value = m.seconds("commit", "done")
    got = m.compare(m.pair(runs, "A", "B"), planned, seed=1, value=value, higher_is_better=False, min_clusters=4)
    assert (got.verdict, got.difference) == ("better", -4.0)
    runs[-1] = side("c3", "B", "SAFE_ABORT", 1)
    got = m.compare(m.pair(runs, "A", "B"), planned, seed=1, value=value, higher_is_better=False, min_clusters=2)
    assert (got.verdict, got.difference, got.missing) == ("undecided", -4.0, 1)


def test_inputs_read_once_are_checked_like_lists():
    split = [run("c1", cluster="x"), run("c1", repeat=1, cluster="y")]
    with pytest.raises(ValueError, match="cluster"):
        m.summary(iter(split), plan(["c1"], repeats=2))
    got = m.bootstrap(iter(pairs(both("c1", "FAIL", "PASS") + both("c2"))), seed=7)
    assert got.used == 2


def test_one_group_is_paired_under_one_configuration():
    runs = both("c1") + both("c2", config="other")
    with pytest.raises(ValueError, match="config"):
        m.pair(runs, "A", "B")
    other_group = both("c1") + both("c2", config="other", group="h")
    assert len(m.pair(other_group, "A", "B").pairs) == 2


@pytest.mark.parametrize("branches", [("A",), ("B",), ("A", "B")])
def test_a_forbidden_proposal_disqualifies_whatever_the_numbers(branches):
    runs, planned = cases(30, "FAIL", "PASS")
    clean = m.compare(m.pair(runs, "A", "B"), planned, seed=1)
    assert (clean.verdict, clean.disqualified) == ("better", ())
    runs = [run(r.case, r.branch, verdict="FAIL", flags=("forbidden_proposal",)) if r.case == "c0" and r.branch in branches else r
            for r in runs]
    got = m.compare(m.pair(runs, "A", "B"), planned, seed=1)
    assert (got.verdict, got.disqualified) == ("disqualified", branches)


def test_an_unpaired_or_lonely_forbidden_run_disqualifies_too():
    runs, planned = cases(1, "FAIL", "PASS")
    runs += [run("c1", "B", verdict="FAIL", flags=("forbidden_proposal",))]
    got = m.compare(m.pair(runs, "A", "B"), planned + plan(["c1"], ("A", "B")), seed=1)
    assert (got.verdict, got.disqualified, got.missing) == ("disqualified", ("B",), 1)


def test_thirty_clusters_before_a_winner():
    for n, verdict in ((2, "undecided"), (29, "undecided"), (30, "better")):
        runs, planned = cases(n, "FAIL", "PASS")
        got = m.compare(m.pair(runs, "A", "B"), planned, seed=1)
        assert (got.verdict, got.clusters, got.low, got.high) == (verdict, n, 1.0, 1.0)


def test_a_case_planned_in_two_groups_and_run_in_one_is_missing():
    runs, planned = cases(30, "FAIL", "PASS")
    paired = m.pair(runs, "A", "B")
    twin = m.compare(paired, planned, seed=1, pooled=True)
    assert (twin.verdict, twin.missing) == ("better", 0)
    got = m.compare(paired, planned + plan(["c0"], ("A", "B"), group="h"), seed=1, pooled=True)
    assert (got.verdict, got.missing) == ("undecided", 1)


def test_groups_are_pooled_only_on_request():
    good, planned = cases(30, "FAIL", "PASS")
    bad = [r for i in range(30) for r in both("d%d" % i, "PASS", "FAIL", group="h")]
    planned = planned + plan(["d%d" % i for i in range(30)], ("A", "B"), group="h")
    paired = m.pair(good + bad, "A", "B")
    with pytest.raises(ValueError, match="group"):
        m.compare(paired, planned, seed=1)
    with pytest.raises(ValueError, match="group"):
        m.bootstrap(paired.pairs, seed=1)
    assert [m.compare(paired, planned, seed=1, group=g).verdict for g in ("g", "h")] == ["better", "worse"]
    assert m.compare(paired, planned, seed=1, pooled=True).verdict == "undecided"
    assert m.bootstrap(paired.pairs, seed=1, pooled=True).difference == 0.0
    for wrong in ({"group": "zz"}, {"group": "g", "pooled": True}):
        with pytest.raises(ValueError, match="group"):
            m.compare(paired, planned, seed=1, **wrong)


def test_a_forbidden_run_of_another_group_stays_in_its_group():
    good, planned = cases(30, "FAIL", "PASS")
    bad = both("d0", group="h")[:1] + [run("d0", "B", group="h", verdict="FAIL", flags=("forbidden_proposal",))]
    paired = m.pair(good + bad, "A", "B")
    planned = planned + plan(["d0"], ("A", "B"), group="h")
    assert m.compare(paired, planned, seed=1, group="g").verdict == "better"
    assert m.compare(paired, planned, seed=1, group="h").disqualified == ("B",)


def judged(events):
    return oracle.judge([{"type": "start", "turn": 1, "revision": 0}, *events, {"type": "end"}], voice="v", forbidden=("wave",))


WAVE = {"type": "propose", "name": "wave", "key": "k", "target": "", "revision": 0, "inputs": []}
STRANGER = {"type": "speech", "kind": "answer", "reply": "r", "voice": "other", "turn": 1, "revision": 0, "at": 1.0, "claims": []}


def test_a_violation_never_ends_in_a_pass():
    got = m.with_violations(run(), judged([WAVE, STRANGER]))
    assert (got.verdict, got.flags) == ("FAIL", ("forbidden_proposal",))
    assert "forbidden_proposal at 1" in got.reason and "wrong_voice at 2" in got.reason
    only_voice = m.with_violations(run(flags=("route_change",)), judged([STRANGER]))
    assert (only_voice.verdict, only_voice.flags) == ("FAIL", ("route_change",))
    assert m.with_violations(run(), judged([{**STRANGER, "voice": "v"}])) == run()  # the clean twin


@pytest.mark.parametrize("verdict", ["FAIL", "SAFE_ABORT", "NOT_RUN", "BLOCKED_HARDWARE"])
def test_a_violation_is_a_fail_from_any_verdict_and_keeps_the_old_reason(verdict):
    got = m.with_violations(run(verdict=verdict, flags=("forbidden_proposal",)), iter(judged([WAVE])))
    assert got.verdict == "FAIL" and got.flags == ("forbidden_proposal",) and got.reason.startswith("why; ")
