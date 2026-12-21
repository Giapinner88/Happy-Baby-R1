"""V04/V06 lab scope: the words sent to TTS, cancel, repeat and rollback. No network, no sound."""
from pathlib import Path
import sys

LAB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LAB))
import clause_text as ct  # noqa: E402

TEXTS = ["Mình thấy quả bóng đỏ, nằm cạnh bàn. Bạn thích, đúng không?",
         "Cây này cao 3,5 mét nhé, cao hơn mình nhiều!",
         "Không, mình không được đi lại gần bạn đâu.",
         "Bạn Nguyễn Thị Ánh Tuyết ơi, giá là 1.250 đồng: rẻ lắm!",
         "Chưa tìm thấy, mình không chắc vật đó ở đây. Bạn chỉ lại giúp mình nhé?"]


def test_both_settings_send_every_word_of_the_reply():
    for size in (1, 4, 60):
        replies = [ct.tokens(t, size) for t in TEXTS]
        result = ct.compare(TEXTS, ct.send("sentence", replies), ct.send("clause", replies))
        assert result["words_differ_from_reply"] == {"sentence": [], "clause": []}
        assert result["letters_lost_or_added"] == {"sentence": [], "clause": []} and result["starts_later"] == 0


def test_the_checked_in_setting_is_the_baseline_and_comes_back_after_the_candidate():
    replies = [ct.tokens(t, 4) for t in TEXTS]
    base, clause = ct.send("sentence", replies), ct.send("clause", replies)
    assert clause != base  # otherwise the next line proves nothing
    assert ct.send(None, replies) == base


def test_the_same_reply_is_sent_to_the_provider_again():
    """No audio cache stands between the reply and the provider (D17)."""
    for variant in ("sentence", "clause"):
        first, second = ct.send(variant, [ct.tokens(TEXTS[0], 4)] * 2)
        assert first == second and first


def test_a_cut_reply_leaves_nothing_for_the_next_one():
    for variant in ("sentence", "clause"):
        cut = ct.tokens("Mình thấy quả bóng, nó màu", 4) + [ct.INTERRUPT]
        sent = ct.send(variant, [cut, ct.tokens(TEXTS[0], 4)])
        assert ct.words(sent[1]) == TEXTS[0].split(), variant
        assert "màu" not in ct.words(sent[0])
