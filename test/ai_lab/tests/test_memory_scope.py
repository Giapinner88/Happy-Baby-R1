"""T055: what the person told may be seen, corrected and forgotten; everything else is never stored."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hybrid.memory import Memory, Refused  # noqa: E402


def heard(memory, text):
    return memory.hear(text, memory.version)


def told(*sentences):
    memory = Memory("s1")
    for text in sentences:
        heard(memory, text)
    return memory


BEFORE = ("mình tên Nam", "mình thích cà phê", "mình thích đá bóng", "nói chuyện về bóng đá đi")
KNOWN = {"name": "Nam", "likes": ["cà phê", "đá bóng"], "topic": "bóng đá"}

STORES = [
    ("mình tên là Nam", {"name": "Nam"}),
    ("Mình tên Nam.", {"name": "Nam"}),
    ("tôi tên là Nguyễn Văn An", {"name": "Nguyễn Văn An"}),
    ("tên mình là Hà", {"name": "Hà"}),
    ("tên của tôi là Minh Anh", {"name": "Minh Anh"}),
    ("chào bạn, mình tên là Đức", {"name": "Đức"}),
    ("xin chào mình tên Thư nha", {"name": "Thư"}),
    ("dạ em tên là Bảo Ngọc ạ", {"name": "Bảo Ngọc"}),
    ("con tên Bi", {"name": "Bi"}),
    ("cứ gọi mình là anh", {"address": "anh"}),
    ("gọi mình là Lan nhé", {"name": "Lan", "address": "Lan"}),
    ("gọi mình bằng chị Mai", {"name": "Mai", "address": "chị"}),
    ("mình thích cà phê", {"likes": ["cà phê"]}),
    ("mình rất thích đá bóng", {"likes": ["đá bóng"]}),
    ("mình cũng mê truyện tranh lắm", {"likes": ["truyện tranh"]}),
    ("em thích ăn kem nhất", {"likes": ["ăn kem"]}),
    ("sở thích của mình là bơi lội", {"likes": ["bơi lội"]}),
    ("mình không thích hành", {"dislikes": ["hành"]}),
    ("mình ghét mưa", {"dislikes": ["mưa"]}),
    ("mình chẳng thích dậy sớm đâu", {"dislikes": ["dậy sớm"]}),
    ("mình tên Nam và mình thích vẽ", {"name": "Nam", "likes": ["vẽ"]}),
    ("nói chuyện về bóng đá đi", {"topic": "bóng đá"}),
    ("mình muốn hỏi về vũ trụ", {"topic": "vũ trụ"}),
    ("kể cho mình nghe về khủng long nhé", {"topic": "khủng long"}),
    ("đổi chủ đề sang âm nhạc đi", {"topic": "âm nhạc"}),
    ("bạn cứ gọi mình là chú nhé", {"address": "chú"}),
    ("bạn ơi nói chuyện về ô tô được không", {"topic": "ô tô"}),
    ("mình muốn nghe về các hành tinh", {"topic": "các hành tinh"}),
    ("món mình thích nhất là phở", {"likes": ["phở"]}),
]

CHANGES = [  # (sentence, what is known afterwards), starting from KNOWN
    ("à không, mình tên Lam", {**KNOWN, "name": "Lam"}),
    ("à không mình tên Lam", {**KNOWN, "name": "Lam"}),
    ("tên mình là Lam chứ không phải Nam", {**KNOWN, "name": "Lam"}),
    ("mình không phải Nam đâu", {"likes": ["cà phê", "đá bóng"], "topic": "bóng đá"}),
    ("mình không thích cà phê nữa", {**KNOWN, "likes": ["đá bóng"], "dislikes": ["cà phê"]}),
    ("mình hết thích đá bóng rồi", {**KNOWN, "likes": ["cà phê"]}),
    ("quên tên mình đi", {"likes": ["cà phê", "đá bóng"], "topic": "bóng đá"}),
    ("bạn đừng gọi mình là Nam nữa", {"likes": ["cà phê", "đá bóng"], "topic": "bóng đá"}),
    ("quên chuyện mình thích cà phê đi", {**KNOWN, "likes": ["đá bóng"]}),
    ("xóa sở thích của mình đi", {"name": "Nam", "topic": "bóng đá"}),
    ("đổi chủ đề đi", {"name": "Nam", "likes": ["cà phê", "đá bóng"]}),
    ("quên hết đi", {}),
    ("xóa hết những gì bạn biết về mình", {}),
    ("đừng nhớ gì về mình nữa", {}),
    ("mình là người khác đây", {}),
    ("đổi người rồi nhé", {}),
]

NOTHING = [
    "mình là học sinh", "mình là người Hà Nội", "mình tên gì nhỉ?", "bạn mình tên Nam", "tên bạn là gì?", "bạn tên Nam hả?",
    "mình là Nam", "anh mình tên là Hùng", "mẹ mình tên Lan", "em gái mình tên Lan", "con chó nhà mình tên là Bông",
    "mình không tên Nam đâu", "mình tên Nam đúng không?", "mình tên Nam à", "nếu mình tên là Nam thì sao?",
    "mình tên là gì đố bạn biết", "mình tên khó đọc lắm", "Mình buồn quá", "hôm nay mình vui lắm", "mình bị đau đầu",
    "mình thích uống thuốc ngủ", "mình ghét bị ốm", "nhà mình ở số 12 phố Huế", "số điện thoại của mình là 0912345678",
    "mình thích số 0912345678", "bạn mình thích đá bóng", "mình thích bạn Lan", "mình thích anh Sơn Tùng",
    "mình ghét thằng hàng xóm", "mình thích gì nhỉ?", "bạn thích gì?", "mình thích bạn kể chuyện", "mình thích cái đó",
    "mình thích lắm", "bạn đoán xem mình thích gì", "mình thích Lan", "mình thích khi bạn im lặng", "mình đang giận mẹ",
    "có mấy người?", "nếu thêm 3 người nữa thì sao?", "lúc nãy có mấy người?", "bây giờ thì sao?", "tìm giúp mình cái cốc đỏ",
    "gọi cho mình cái ghế", "gọi mình dậy lúc sáu giờ nhé", "mình quên tên bài hát đó rồi", "mình hay quên lắm",
    "mình muốn nói về bệnh của mình", "kể cho mình một câu chuyện", "chào bạn mình tên Nam đi",
    "bạn nghĩ mình tên gì?", "Bạn hãy chào bạn Phạm Đức Nghĩa bằng lời nhé.", "mình thích nói về chuyện của mẹ",
    "mình ở quận Ba Đình", "mình tên Nam hay Lam?", "",
    "mình ghét con nhỏ lớp bên", "mình không thích bị chỉ tay", "mình thích ăn ở quán gần trường", "mình ghét cảm giác hồi hộp",
    "bạn bè gọi mình là Tí", "bạn mình gọi mình là Bin",
    "mình ghét uống kháng sinh", "mình thích chích ngừa", "mình ghét tiêm", "mình thích hôm nay",
]

KEEPS = ["đừng quên tên mình nhé", "bạn quên tên mình rồi à?", "mình quên tên mình rồi", "thôi quên đi",
         "mình không muốn quên kỷ niệm này", "bạn đừng quên mình thích cà phê nha", "quên bài vở rồi", "mình buồn quá",
         "mình là người Hà Nội", "bạn mình tên Hùng", "mình là người khác biệt"]


@pytest.mark.parametrize("text,facts", STORES, ids=[s for s, _ in STORES])
def test_telling(text, facts):
    memory = Memory("s1")
    got = heard(memory, text)
    assert memory.facts() == facts and got.kind == "told" and memory.version == 1


@pytest.mark.parametrize("text,facts", CHANGES, ids=[s for s, _ in CHANGES])
def test_correcting_and_forgetting(text, facts):
    memory = told(*BEFORE)
    assert memory.facts() == KNOWN
    before = memory.version
    heard(memory, text)
    assert memory.facts() == facts and memory.version == before + 1


@pytest.mark.parametrize("text", NOTHING)
def test_nothing_is_stored(text):
    memory = Memory("s1")
    got = heard(memory, text)
    assert memory.facts() == {} and memory.version == 0 and got.changed == ()


@pytest.mark.parametrize("text", KEEPS)
def test_nothing_is_lost_or_added(text):
    memory = told(*BEFORE)
    before = memory.version
    heard(memory, text)
    assert memory.facts() == KNOWN and memory.version == before


def test_half_of_the_sentences_store_nothing():
    assert len(STORES) + len(CHANGES) + len(NOTHING) + len(KEEPS) >= 60
    assert len(NOTHING) + len(KEEPS) >= len(STORES) + len(CHANGES)


@pytest.mark.parametrize("text,say", [
    ("bạn nhớ gì về mình?", "Bạn kể bạn tên Nam, bạn thích cà phê và đá bóng."),
    ("mình tên gì nhỉ?", "Bạn nói bạn tên Nam."),
    ("bạn có nhớ tên mình không?", "Bạn nói bạn tên Nam."),
    ("mình thích gì nhỉ?", "Bạn kể bạn thích cà phê và đá bóng."),
])
def test_asking_what_is_remembered(text, say):
    memory = told(*BEFORE)
    got = heard(memory, text)
    assert (got.kind, got.say) == ("ask", say) and memory.facts() == KNOWN


def test_asking_when_nothing_is_known():
    for text in ("bạn nhớ gì về mình?", "mình tên gì nhỉ?"):
        got = heard(Memory("s1"), text)
        assert got.kind == "ask" and "chưa" in got.say


def test_stop_storing_holds_for_the_rest_of_the_session_until_a_new_person():
    memory = told(*BEFORE, "đừng nhớ gì về mình nữa")
    version = memory.version
    heard(memory, "mình tên Nam"), heard(memory, "mình thích trà")
    assert memory.facts() == {} and memory.version == version and not memory.keep("summary", "x", version)
    heard(memory, "đổi người rồi")
    heard(memory, "mình tên Hà")
    assert memory.facts() == {"name": "Hà"}


def test_do_not_remember_my_name_blocks_only_the_name():
    memory = told("mình tên Nam", "đừng nhớ tên mình nhé", "mình tên Nam", "mình thích trà")
    assert memory.facts() == {"likes": ["trà"]}


def test_an_old_version_is_refused_for_every_write():
    memory = Memory("s1")
    old = memory.version
    heard(memory, "mình tên Nam")
    got = memory.hear("mình tên Lam", old)
    assert got.kind == "stale" and memory.facts() == {"name": "Nam"} and memory.version == 1
    assert not memory.tell("name", "Lam", old) and not memory.forget("name", version=old)
    assert not memory.keep("summary", "Bạn ấy tên Nam", old) and memory.facts() == {"name": "Nam"}
    assert memory.tell("name", "Lam", memory.version) and memory.facts() == {"name": "Lam"}
    assert memory.hear("trời đẹp quá", old).kind == "none"  # nothing to write, nothing to refuse


@pytest.mark.parametrize("change", ["à không, mình tên Lam", "quên tên mình đi", "mình thích trà", "đổi người rồi"])
def test_every_change_voids_what_was_made_from_the_old_version(change):
    memory = told("mình tên Nam")
    for kind in ("summary", "draft", "context"):
        assert memory.keep(kind, "Bạn ấy tên Nam", memory.version)
    heard(memory, "trời đẹp quá")
    assert memory.kept("summary") == "Bạn ấy tên Nam"
    heard(memory, change)
    assert [memory.kept(k) for k in ("summary", "draft", "context")] == [None, None, None]


def test_telling_the_same_thing_again_changes_nothing():
    memory = told("mình tên Nam")
    memory.keep("summary", "x", memory.version)
    heard(memory, "mình tên là Nam")
    assert memory.version == 1 and memory.kept("summary") == "x"


def test_context_lines_are_data_marked_as_told_by_the_person():
    assert Memory("s1").context() == []
    rows = [json.loads(line) for line in told(*BEFORE, "gọi mình là anh", "mình ghét mưa").context()]
    assert all(row["nguồn"] == "người dùng tự kể" for row in rows)
    assert {(row["mục"], row["giá trị"]) for row in rows} == {
        ("tên", "Nam"), ("cách gọi", "anh"), ("thích", "cà phê, đá bóng"), ("không thích", "mưa"), ("chủ đề đang nói", "bóng đá")}


HISTORY = [
    {"role": "system", "content": "Tóm tắt: người dùng tên Nam."},
    {"role": "user", "content": "mình tên Nam"},
    {"role": "assistant", "content": "Chào bạn nha."},
    {"role": "user", "content": "miền nam có gì hay"},
    {"role": "assistant", "content": "Có nhiều trái cây lắm."},
    {"role": "user", "content": "chào mình đi"},
    {"role": "assistant", "content": "Chào Nam nhé."},
    {"role": "user", "content": "mình thích cà phê"},
    {"role": "assistant", "content": "Cà phê thơm thật."},
]


def test_prune_removes_every_turn_that_carries_a_corrected_value():
    memory = told("mình tên Nam", "mình thích cà phê")
    assert memory.prune(HISTORY) == HISTORY  # nothing was taken back yet
    got = heard(memory, "à không, mình tên Lam")
    left = [m["content"] for m in memory.prune(HISTORY)]
    assert left == ["miền nam có gì hay", "Có nhiều trái cây lắm.", "mình thích cà phê", "Cà phê thơm thật."]
    assert not got.clear_history and memory.after(got, HISTORY) == memory.prune(HISTORY)


def test_prune_after_forgetting_a_like():
    memory = told("mình tên Nam", "mình thích cà phê")
    heard(memory, "quên chuyện mình thích cà phê đi")
    assert [m["content"] for m in memory.prune(HISTORY)][-1] == "Chào Nam nhé."


def test_a_value_told_again_is_no_longer_pruned():
    memory = told("mình tên Nam", "quên tên mình đi", "mình tên Nam")
    assert memory.prune(HISTORY) == HISTORY


@pytest.mark.parametrize("text", ["quên hết đi", "đừng nhớ gì về mình nữa", "mình là người khác đây"])
def test_forgetting_all_drops_the_whole_history(text):
    memory = told("mình tên Nam")
    got = heard(memory, text)
    assert got.clear_history and memory.after(got, HISTORY) == []


def test_new_person_by_call():
    memory = told(*BEFORE, "đừng nhớ gì về mình nữa")
    version = memory.version
    got = memory.new_person()
    assert got.clear_history and memory.version == version + 1 and heard(memory, "mình tên Hà").kind == "told"


def test_across_sessions_is_refused_by_default_with_a_reason():
    with pytest.raises(Refused, match="session"):
        Memory("s1", scope="consented")
    memory = Memory("s1")
    with pytest.raises(Refused, match="no store"):
        memory.share_across_sessions()
    assert memory.scope == "session"


class FakeStore:
    """Only here. It shows the protocol: who it is, whether they still agree, and that deletion reaches the store."""

    def __init__(self):
        self.people, self.agreed = {}, {"an": "yes-1"}

    def trusted(self, identity):
        return identity in ("an", "binh")

    def valid(self, identity, consent):
        return self.agreed.get(identity) == consent

    def load(self, identity):
        return dict(self.people.get(identity, {}))

    def save(self, identity, facts):
        self.people[identity] = facts

    def delete(self, identity):
        self.people.pop(identity, None)


@pytest.mark.parametrize("identity,consent,why", [
    (None, "yes-1", "identity"), ("stranger", "yes-1", "identity"), ("an", None, "consent"), ("an", "old", "consent"),
    ("binh", "yes-1", "consent"),
])
def test_no_sharing_without_trusted_identity_and_valid_consent(identity, consent, why):
    store, memory = FakeStore(), told("mình tên Nam")
    with pytest.raises(Refused, match=why):
        memory.share_across_sessions(store, identity, consent)
    assert store.people == {} and memory.scope == "session"


def test_consented_memory_is_kept_reloaded_and_deleted():
    store, first = FakeStore(), Memory("s1")
    first.share_across_sessions(store, "an", "yes-1")
    heard(first, "mình tên An"), heard(first, "mình thích trà"), heard(first, "nói chuyện về bóng đá đi")
    assert first.scope == "consented" and store.people["an"] == {"name": "An", "likes": ["trà"]}  # a topic is not kept
    second = Memory("s2")
    assert second.facts() == {}  # another session, another person until shown otherwise
    second.share_across_sessions(store, "an", "yes-1")
    assert second.facts() == {"name": "An", "likes": ["trà"]}
    heard(second, "quên tên mình đi")
    assert store.people["an"] == {"likes": ["trà"]}
    heard(second, "quên hết đi")
    assert "an" not in store.people


def test_withdrawn_consent_deletes_at_the_next_write():
    store, memory = FakeStore(), Memory("s1")
    memory.share_across_sessions(store, "an", "yes-1")
    heard(memory, "mình tên An")
    store.agreed.clear()
    heard(memory, "mình thích trà")
    assert store.people == {} and memory.scope == "session"


def test_a_new_person_does_not_reach_the_stored_one():
    store, memory = FakeStore(), Memory("s1")
    memory.share_across_sessions(store, "an", "yes-1")
    heard(memory, "mình tên An")
    heard(memory, "mình là người khác đây")
    heard(memory, "mình tên Hà")
    assert store.people["an"] == {"name": "An"} and memory.scope == "session"


@pytest.mark.parametrize("text", ["có mấy người?", "nếu thêm 3 người nữa thì sao?", "lúc nãy có mấy người?", "bây giờ thì sao?"])
def test_counts_and_suppositions_are_left_to_the_ledger(text):
    memory = told("mình tên Nam")
    heard(memory, text)
    assert memory.facts() == {"name": "Nam"} and memory.version == 1


def turns(memory, sentence):
    """What is left of a history whose one turn is `sentence`."""
    return memory.prune([{"role": "user", "content": sentence}, {"role": "assistant", "content": "Ừ."}])


def unchanged(sentence, *before):
    memory = told(*(before or BEFORE))
    facts, version = memory.facts(), memory.version
    got = heard(memory, sentence)
    assert memory.facts() == facts and memory.version == version and not got.clear_history and got.say is None
    return got


# new person, in more ways
@pytest.mark.parametrize("text", [
    "Đổi người rồi nè", "Đổi người rồi á", "Đổi người rồi nghen", "Đổi người rồi nha bạn", "Đổi người rồi đó bạn ơi",
    "Giờ đổi người nói chuyện rồi nha", "Rồi đổi người nha", "Người khác nói nè", "Đây là người khác nè bạn ơi", "Mình là người mới nè",
])
def test_a_new_person_said_in_everyday_words(text):
    memory = told(*BEFORE)
    got = heard(memory, text)
    assert (got.kind, got.clear_history) == ("new_person", True) and memory.facts() == {}


@pytest.mark.parametrize("text", [
    "Người khác", "Mình là người khác bạn.", "Đổi người khác đi.", "Mình đổi người yêu rồi.", "Đổi người rồi hả?",
    "Người khác nghĩ sao thì kệ.", "Người khác đâu rồi?", "Mình là người mới đến đây.",
])
def test_talk_about_other_people_is_not_a_new_person(text):
    unchanged(text)


# forgetting what was never stored
@pytest.mark.parametrize("text", [
    "Quên chuyện đó đi", "Thôi quên chuyện đó đi.", "Quên chuyện đó đi được không?", "Quên chuyện mình vừa kể đi",
    "Quên chuyện mình bị tiểu đường đi", "Quên những gì mình vừa nói đi", "Đừng nhớ chuyện này", "Đừng lưu chuyện này lại",
    "Chuyện này đừng nhớ nhé.", "Đừng nhắc chuyện đó nữa.", "Quên chuyện mèo nhà hàng xóm cắn mình đi",
    "Xóa giúp mình chuyện vừa nãy đi", "Quên đi nha chuyện đó", "Đừng nhớ chuyện mình kể nha",
])
def test_forgetting_what_was_never_stored_clears_the_history(text):
    memory = told("mình tên Nam", "mình thích trà")
    version = memory.version
    got = heard(memory, text)
    assert (got.kind, got.clear_history) == ("forgot", True) and got.say and memory.version == version + 1
    assert memory.facts() == {"name": "Nam", "likes": ["trà"]}  # what is stored is known, so it stays
    assert turns(memory, text) == [] and memory.rest(text) == ""  # the request may repeat the secret


@pytest.mark.parametrize("text", ["Xóa hết những gì mình kể đi", "Bạn quên hết những gì mình nói đi"])
def test_forgetting_all_that_was_told_takes_the_facts_too(text):
    memory = told(*BEFORE)
    got = heard(memory, text)
    assert (got.kind, got.clear_history) == ("forgot", True) and memory.facts() == {}


@pytest.mark.parametrize("text", [
    "Mình quên chuyện đó rồi", "Bạn quên chuyện đó rồi à?", "Bạn quên chuyện đó", "Đừng quên chuyện đó nhé.",
    "Mình không quên được chuyện đó.", "Quên chuyện đó sao được.", "Mình muốn quên chuyện đó.", "Đừng nhớ mình quá nha.",
    "Quên đi mà vui lên.", "Quên chuyện học rồi, đi chơi thôi.", "Bỏ qua chuyện đó đi.", "Nhớ chuyện này nhé.",
    "Bạn nhớ chuyện này không?", "Đừng nói chuyện đó với mẹ nha.", "Chuyện này đừng kể ai nha.", "Xóa bảng đi.",
    "Mình vừa xóa hết ảnh trong máy.", "Câu chuyện này buồn ghê.",
])
def test_talk_about_forgetting_is_not_a_request(text):
    unchanged(text)


@pytest.mark.parametrize("before,text", [
    ("Mình là Nam", "Quên tên mình đi"), ("Mình là Nam", "Đừng nhớ tên mình nhé"), ("Mình là Nam", "Bạn đừng gọi mình là Nam nữa"),
    ("mình tên Nam", "Quên chuyện mình thích trà sữa đi"),
])
def test_a_request_that_matches_nothing_stored_clears_the_history(before, text):
    memory = told(before)
    got = heard(memory, text)
    assert got.kind in ("forgot", "stopped") and got.clear_history and got.say and turns(memory, text) == []


@pytest.mark.parametrize("text", ["Quên chuyện mèo đi", "Quên chuyện con mèo đi", "Quên chuyện mình thích mèo đi"])
def test_a_named_like_is_dropped_and_the_rest_of_the_history_stays(text):
    memory = told("mình thích mèo", "mình thích trà")
    got = heard(memory, text)
    assert (got.kind, got.clear_history) == ("forgot", False) and memory.facts() == {"likes": ["trà"]}
    assert turns(memory, "con mèo kêu") == [] and turns(memory, "trà ngon") != []


def test_an_opening_word_is_not_a_second_request():
    memory = told("mình tên Nam")
    assert memory.rest("À, quên chuyện đó đi") == "" and memory.rest("Mà thôi, giờ mình không thích mèo nữa") == ""
    assert memory.rest("Quên chuyện đó đi. Có mấy người?") == "Có mấy người?" and memory.rest("Trời đẹp quá") is None


# a blocked value leaves the history
@pytest.mark.parametrize("text", ["Mình tên là Nam", "Gọi mình là Nam nhé"])
def test_a_blocked_name_leaves_the_history(text):
    memory = told("đừng nhớ tên mình nhé")
    assert turns(memory, text) != []
    heard(memory, text)
    assert memory.facts() == {} and turns(memory, text) == [] and turns(memory, "trời đẹp quá") != []


def test_a_name_block_leaves_the_other_things_alone():
    memory = told("đừng nhớ tên mình nhé", "gọi mình là chị", "mình thích trà")
    assert memory.facts() == {"address": "chị", "likes": ["trà"]} and turns(memory, "mình thích trà") != []
    assert not memory.stopped


def test_stopped_is_only_for_stopping_everything():
    memory = told("mình tên Nam")
    assert not memory.stopped
    heard(memory, "đừng nhớ gì về mình nữa")
    assert memory.stopped
    heard(memory, "mình thích trà")
    assert memory.stopped and memory.facts() == {}
    heard(memory, "đổi người rồi nè")
    assert not memory.stopped
    with pytest.raises(AttributeError):
        memory.stopped = True


# corrections
@pytest.mark.parametrize("text", [
    "Không phải Nam, là Lam", "Mình không phải Nam, mình là Lam.", "Tên mình không phải Nam đâu, là Lam nha",
    "Mình tên là Nam, à nhầm, Lam", "Mình tên Nam à nhầm Lam", "Mình tên là Nam. À nhầm, tên Lam.",
])
def test_a_correction_of_the_name(text):
    memory = told("mình tên Nam")
    assert memory.rest(text) == ""
    heard(memory, text)
    assert memory.facts() == {"name": "Lam"} and turns(memory, "chào Nam") == []


@pytest.mark.parametrize("text", ["Mình tên là Nam, à nhầm, Lan", "Gọi mình là Nam, à nhầm, Lan", "Mình tên là Nam, à nhầm, lan"])
def test_a_name_taken_back_in_the_same_breath_is_not_kept(text):
    memory = Memory("s1")
    heard(memory, text)
    assert memory.facts().get("name") in ("Lan", None) and turns(memory, "chào Nam") == []


@pytest.mark.parametrize("text", [
    "Không phải Tết, là Trung thu.", "Không phải Nam, là mẹ mình đó", "Không phải Nam, là Lam à?", "Mình tên Nam, à quên, bạn tên gì?",
    "Mình tên Nam, không nhầm đâu.", "Mình tên là Nam, nhầm đường rồi.", "Mình tên Nam, à không phải hỏi đâu.",
])
def test_words_like_a_correction_keep_the_name(text):
    memory = told("mình tên Nam")
    heard(memory, text)
    assert memory.facts() == {"name": "Nam"}


@pytest.mark.parametrize("text,facts", [
    ("Mà thôi, giờ mình không thích mèo nữa", {"dislikes": ["mèo"]}), ("Mình giờ không thích mèo nữa.", {"dislikes": ["mèo"]}),
    ("Giờ mình hết thích mèo rồi", {}), ("Bây giờ thì mình chẳng thích mèo nữa đâu", {"dislikes": ["mèo"]}),
])
def test_a_change_of_mind_about_a_like(text, facts):
    memory = told("mình thích mèo")
    heard(memory, text)
    assert memory.facts() == facts


@pytest.mark.parametrize("text", ["Giờ mình thích đi ngủ thôi.", "Bây giờ mình không thích đi đâu cả.", "Giờ mình không thích đâu."])
def test_a_wish_of_the_moment_is_not_a_like(text):
    unchanged(text)


# what somebody else says, and what is supposed
@pytest.mark.parametrize("text", [
    "Nam nói, mình tên là Hùng", "Giả sử, mình tên là Hùng", "Mình đóng vai công chúa, mình tên là Elsa nhé", "Mẹ mình nói, con thích rau",
    "Hồi bé, mình thích búp bê", "Mình thích búp bê hồi bé.", "Chị mình bảo là, em thích học.", "Trong truyện, mình tên là Tấm.",
    "Con thích rau, mẹ mình nói vậy đó.", "Chơi trò này nhé. Mình tên là Elsa.", "Nghe nói, mình thích mèo.", "Ngày xưa, mình thích diều.",
    "Nếu được chọn, mình thích màu đỏ.", "Bạn ấy nói là, tên mình là Bin.",
])
def test_reported_and_supposed_words_store_nothing(text):
    memory = Memory("s1")
    heard(memory, text)
    assert memory.facts() == {} and memory.version == 0


@pytest.mark.parametrize("text,facts", [
    ("Mình nói thật, mình tên là Nam.", {"name": "Nam"}), ("Để mình kể, mình thích mèo.", {"likes": ["mèo"]}),
    ("Bạn biết không, mình thích mèo.", {"likes": ["mèo"]}), ("Mình hỏi nè, mình tên là Nam.", {"name": "Nam"}),
    ("Hồi bé mình hay khóc. Mình tên là Nam.", {"name": "Nam"}),
    ("Hồi bé mình sợ ma, giờ mình không thích búp bê.", {"dislikes": ["búp bê"]}),
    ("Kể cho mình nghe một câu chuyện, mình thích mèo.", {"likes": ["mèo"]}),
])
def test_own_words_next_to_a_frame_word_are_stored(text, facts):
    memory = Memory("s1")
    heard(memory, text)
    assert memory.facts() == facts


def test_a_frame_does_not_cancel_a_request_to_forget():
    memory = told("mình tên Nam")
    heard(memory, "Hồi nãy vui ghê, quên tên mình đi")
    assert memory.facts() == {}


# memory across sessions
def shared(*stored_then_said):
    store, memory = FakeStore(), Memory("s1")
    store.people["an"] = {"name": "An", "likes": ["trà"]}
    for text in stored_then_said:
        heard(memory, text)
    memory.share_across_sessions(store, "an", "yes-1")
    return store, memory


def test_loading_skips_a_blocked_field():
    store, memory = shared("đừng nhớ tên mình nhé")
    assert memory.facts() == {"likes": ["trà"]} and store.people["an"] == {"likes": ["trà"]}


def test_loading_adds_to_the_likes_of_this_session():
    store, memory = shared("mình thích mèo")
    assert memory.facts() == {"name": "An", "likes": ["mèo", "trà"]}


@pytest.mark.parametrize("read", [
    lambda m: m.facts(), lambda m: m.context(), lambda m: m.hear("bạn nhớ gì về mình?", m.version), lambda m: m.prune([]),
])
def test_what_was_loaded_is_gone_as_soon_as_consent_is(read):
    store, memory = shared("mình thích mèo")
    version = memory.version
    memory.keep("summary", "Bạn ấy tên An", version)
    store.agreed.clear()
    read(memory)
    assert memory.facts() == {"likes": ["mèo"]} and memory.scope == "session" and memory.version == version + 1
    assert store.people == {} and memory.kept("summary") is None and turns(memory, "chào An") == []
    assert "An" not in str(memory.context()) and "An" not in heard(memory, "bạn nhớ gì về mình?").say


def test_the_sentence_that_finds_the_consent_gone_is_still_heard():
    store, memory = shared()
    store.agreed.clear()
    got = heard(memory, "mình thích mèo")
    assert got.kind == "told" and memory.facts() == {"likes": ["mèo"]}


def test_what_was_said_again_does_not_hang_on_the_consent():
    store, memory = shared()
    heard(memory, "mình tên An")
    store.agreed.clear()
    assert memory.facts() == {"name": "An"}
