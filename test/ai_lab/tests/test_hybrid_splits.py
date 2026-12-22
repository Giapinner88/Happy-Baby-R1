"""T010: no cluster on both sides, a manifest without content, a second opening that shows."""
import copy
import json
import sys
from collections import Counter
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hybrid import splits  # noqa: E402

SALT = b"0123456789abcdef0123456789abcdef"
WORDS = "cam chanh bưởi xoài mận đào lê táo nho dừa mít ổi".split()


def case(id_, group="math", family=None, scene=None, person=None, text=None, **more):
    return {"id": id_, "group": group, "family": family, "scene": scene, "person": person,
            "text": text or "Câu hỏi về " + id_.replace("-", " "), **more}


def corpus():
    """Two groups, twelve families each, two cases per family. Ids are plain ASCII, the words are in the text."""
    return [case("%s-%d-%d" % (g, i, v), g, family="%s-%d" % (g, i), text="%s %s %s" % (g, w, ("một", "hai")[v]), answer="đáp án bí mật " + w)
            for g in ("math", "talk") for i, w in enumerate(WORDS) for v in (0, 1)]


def sides(manifest):
    return {row["id"]: side for side in ("dev", "sealed") for row in manifest[side]}


def test_no_cluster_on_both_sides_and_groups_are_balanced():
    manifest = splits.freeze(corpus(), 5, SALT)
    where = sides(manifest)
    assert len(where) == 48
    for family in {c["family"] for c in corpus()}:
        assert len({where[c["id"]] for c in corpus() if c["family"] == family}) == 1
    assert Counter((c["group"], where[c["id"]]) for c in corpus()) == {(g, s): 12 for g in ("math", "talk") for s in ("dev", "sealed")}


def test_scene_and_person_tie_families_together():
    cases = corpus() + [case("x1", family="math-0", scene="s1"), case("x2", family="math-1", scene="s1", person="p1"),
                        case("x3", "talk", family="talk-5", person="p1")]
    manifest = splits.freeze(cases, 5, SALT)
    where = sides(manifest)
    assert len({where[i] for i in ("x1", "x2", "x3", "math-0-0", "math-1-0", "talk-5-0")}) == 1
    assert splits.check(manifest, cases, SALT).problems == []


def test_deterministic_whatever_the_order_of_the_file():
    assert splits.freeze(corpus(), 5, SALT) == splits.freeze(corpus()[::-1], 5, SALT)
    assert sides(splits.freeze(corpus(), 5, SALT)) != sides(splits.freeze(corpus(), 6, SALT))


def test_a_group_that_cannot_be_split_is_an_error():
    with pytest.raises(ValueError, match="math"):
        splits.freeze([case("a", person="p", text="cam"), case("b", person="p", text="chanh")], 1, SALT)


@pytest.mark.parametrize("bad", [
    case("a b"), case("a", family="một câu hỏi"), case("a"), case("ok", family="f", text=" "), {**case("ok", family="f"), "group": ""},
])
def test_ids_cannot_carry_text_and_every_case_needs_a_cluster(bad):
    with pytest.raises(ValueError):
        splits.freeze(corpus() + [bad], 1, SALT)


def test_duplicate_id_weak_salt_and_empty_input():
    for cases, salt in ((corpus() + corpus()[:1], SALT), (corpus(), b"short"), ([], SALT)):
        with pytest.raises(ValueError):
            splits.freeze(cases, 1, salt)


def test_manifest_holds_no_question_no_answer_and_no_salt():
    text = json.dumps(splits.freeze(corpus(), 5, SALT), ensure_ascii=False)
    assert "bí mật" not in text and "math cam" not in text and SALT.decode() not in text and SALT.hex() not in text
    manifest = json.loads(text)
    assert set(manifest) == {"version", "seed", "sha256", "dev", "sealed"}
    assert all(set(row) == {"id", "group", "family", "scene", "person"} for side in ("dev", "sealed") for row in manifest[side])


def test_the_hash_depends_on_the_salt():
    assert splits.freeze(corpus(), 5, SALT)["sha256"] != splits.freeze(corpus(), 5, SALT[::-1])["sha256"]


def frozen():
    manifest, cases = splits.freeze(corpus(), 5, SALT), corpus()
    where = sides(manifest)
    return manifest, cases, lambda side: next(c for c in cases if where[c["id"]] == side)


def test_the_file_matches_its_manifest():
    manifest, cases, pick = frozen()
    assert splits.check(manifest, cases[::-1], SALT) == ([], [])
    pick("dev")["answer"] = "sửa trong lúc phát triển"  # development cases may change
    assert splits.check(manifest, cases, SALT).problems == []


@pytest.mark.parametrize("spoil,message", [
    (lambda m, c, p: p("sealed").update(answer="khác"), "sealed content"),
    (lambda m, c, p: p("sealed").update(text="khác hẳn"), "sealed content"),
    (lambda m, c, p: c.remove(p("sealed")), "missing"),
    (lambda m, c, p: c.append(case("new-one", family="f-new")), "unknown"),
    (lambda m, c, p: c.append(dict(p("dev"))), "duplicate"),
    (lambda m, c, p: p("dev").update(family="moved"), "changed"),
    (lambda m, c, p: p("dev").update(group="talk2"), "changed"),
])
def test_a_file_that_does_not_match_is_reported(spoil, message):
    manifest, cases, pick = frozen()
    spoil(manifest, cases, pick)
    assert any(message in p for p in splits.check(manifest, cases, SALT).problems)


def test_wrong_salt():
    manifest, cases, _ = frozen()
    assert any("sealed content" in p for p in splits.check(manifest, cases, SALT[::-1]).problems)


def test_a_cluster_on_both_sides_is_a_leak():
    manifest, cases, pick = frozen()
    leaked, dev, sealed = copy.deepcopy(manifest), pick("dev"), pick("sealed")
    next(r for r in leaked["dev"] if r["id"] == dev["id"])["family"] = sealed["family"]
    dev["family"] = sealed["family"]
    assert any("leak: family" in p for p in splits.check(leaked, cases, SALT).problems)


@pytest.mark.parametrize("copy_of", [lambda t: t, lambda t: t.upper() + " ?!", lambda t: "Số 12: " + t + " 7.",
                                     lambda t: t.replace("một", "mot").replace("hai", "hái")])
def test_near_duplicates_across_the_splits_are_found(copy_of):
    manifest, cases, pick = frozen()
    dev = pick("dev")
    sealed_text = "Số " + pick("sealed")["text"]
    for c in cases:
        if c["id"] == pick("sealed")["id"]:
            c["text"] = sealed_text
    dev["text"] = copy_of(sealed_text).replace("Số 12: ", "")
    assert any("near duplicate" in p for p in splits.check(manifest, cases, SALT).problems)


def test_near_duplicates_are_kept_on_one_side_when_frozen():
    cases = corpus() + [case("n1", family="n1", text="Thêm 3 người nữa thì sao?"), case("n2", family="n2", text="them 5 nguoi nua, thi sao")]
    manifest = splits.freeze(cases, 5, SALT)
    assert sides(manifest)["n1"] == sides(manifest)["n2"]
    assert splits.check(manifest, cases, SALT) == ([], [])


def test_digits_alone_are_not_all_the_same_sentence():
    assert splits.skeleton("12+7") != splits.skeleton("9:3") and splits.skeleton("Có 3 cốc") == splits.skeleton("co 15 coc!")


def test_one_question_about_different_scenes_is_noted_not_hidden():
    cases = [case("s%d" % i, "count", scene="scene%d" % i, text="Có mấy người?") for i in range(6)]
    manifest = splits.freeze(cases, 2, SALT)
    got = splits.check(manifest, cases, SALT)
    assert got.problems == [] and len(got.notes) == 9  # 3 dev x 3 sealed


def test_every_opening_leaves_a_line(tmp_path):
    manifest, cases, _ = frozen()
    log = tmp_path / "openings.log"
    first, n = splits.open_sealed(manifest, cases, SALT, log, "final run")
    assert n == 1 and sorted(c["id"] for c in first) == sorted(r["id"] for r in manifest["sealed"])
    assert splits.open_sealed(manifest, cases, SALT, log, "again")[1] == 2
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2 and all(manifest["sha256"] in line for line in lines) and "again" in lines[1]


def test_no_opening_without_a_match_or_a_reason(tmp_path):
    manifest, cases, pick = frozen()
    log = tmp_path / "openings.log"
    with pytest.raises(ValueError):
        splits.open_sealed(manifest, cases, SALT, log, "")
    pick("sealed")["answer"] = "khác"
    with pytest.raises(ValueError):
        splits.open_sealed(manifest, cases, SALT, log, "run")
    assert not log.exists()


def test_order_is_balanced():
    cases = [case("c%02d" % i, family="f%d" % i) for i in range(12)] + [case("t%02d" % i, "talk", family="g%d" % i) for i in range(6)]
    got = splits.orders(cases, 3)
    assert len(got) == 54 and got == splits.orders(cases[::-1], 3)
    for group, ids in (("math", ["c%02d" % i for i in range(12)]), ("talk", ["t%02d" % i for i in range(6)])):
        for repeat in range(3):  # within a repeat, all six orders come equally often
            assert set(Counter(got[(i, repeat)] for i in ids).values()) == {len(ids) // 6}, group
        for i in ids:  # one case sees every branch in every position
            for position in range(3):
                assert {got[(i, r)][position] for r in range(3)} == {"A", "B", "C"}


def test_cases_read_once_are_not_lost(tmp_path):
    manifest, cases, _ = frozen()
    assert len(splits.open_sealed(manifest, iter(cases), SALT, tmp_path / "log", "run")[0]) == 24
    assert splits.orders(iter(cases), 3) == splits.orders(cases, 3)
