import unittest
import sys
from pathlib import Path
from unicodedata import normalize

LAB = Path(__file__).resolve().parents[1]
if str(LAB) not in sys.path:
    sys.path.insert(0, str(LAB))
from hybrid.gestures import CHOOSE, read  # noqa: E402
from hb_voice.sayings import WITH_GESTURE  # noqa: E402


REQUESTS = {
    "wave": (
        "vẫy tay chào em bé cái coi", "vẫy tay được không", "vẫy tay với cười đi",
        "VẪY TAY!", "ê, vẫy tay nè", "vẫy tay chào cả nhà đi con",
        "vẫy chào mọi người nhé", "robot ơi, vẫy tay đi",
        "vẫy tay dùm bà với", "vẫy tay được hông", "vẫy tay đi mô",
        "bạn vẫy tay giúp mình nhé", "vẫy tay và cười đi", "vẫy tay giùm ông",
        normalize("NFD", "VẪY TAY CHÀO BÉ NHÉ"),
        "chào em bé đi", "vẩy tay, chào các bé đi",
    ),
    "heart": (
        "bắn tim đi", "thả tim cho mẹ con đi", "làm trái tim nè",
        "làm hình trái tim nhé", "tạo hình trái tim đi con", "thả tim cái coi",
        "bạn ơi bắn tim cho bé được hông", "tạo trái tim cho cả nhà nào",
        "thả tim dùm ngoại", "làm trái tim bằng tay đi",
        "bắn tim cho ông với", "làm trái tim được không", "thả tim và cười nha",
    ),
    "handshake": (
        "bắt tay cái nào", "cho con bắt tay với", "bắt tay với mình được không",
        "cho mình bắt tay", "bắt tay với ông đi con", "bạn bắt tay với bé nha",
        "robot ơi bắt tay cái coi", "bắt tay dùm bà", "bắt tay được hông",
        "ê, bắt tay nè", "cho cháu bắt tay nhé", "bắt tay với tui đi",
        "nào bắt tay với ngoại", "bắt tay đi mô",
    ),
    "cool_pose": (
        "tạo dáng chụp hình đi", "làm dáng ngầu coi", "khoanh tay tạo dáng ngầu nào",
        "tạo dáng ngầu", "tạo dáng chụp ảnh nhé", "làm dáng ngầu được hông",
        "robot ơi tạo dáng cái coi", "tạo dáng cho bà chụp hình đi con",
        "tạo dáng ngầu dùm ông", "tạo dáng với bé nha", "ê tạo dáng nè",
        "tạo dáng ngầu và cười đi", "bạn tạo dáng chụp hình được không",
    ),
    "determined": (
        "cố lên giơ nắm đấm quyết tâm nào", "giơ nắm tay quyết tâm nào",
        "giơ nắm đấm đi", "thể hiện quyết tâm nhé", "làm động tác quyết tâm đi",
        "giơ nắm tay lên đi con", "giơ nắm đấm cái coi", "giơ nắm tay được hông",
        "robot ơi, giơ nắm đấm lên", "thể hiện quyết tâm dùm bà",
        "giơ nắm tay và reo vui đi", "giơ nắm đấm nè", "giơ nắm tay đi mô",
    ),
    "give_gift": (
        "tặng quà cho bé đi", "đưa quà cho bé đi", "tặng quà cái coi", "trao quà nào",
        "đưa quà cho con với", "robot ơi tặng quà nha", "tặng quà cho ông được hông",
        "đưa quà dùm bà", "tặng quà cho cả nhà nhé", "ê, đưa quà nè",
        "trao quà cho em bé đi con", "tặng quà và chúc mừng đi", "đưa quà được không",
    ),
}

OTHER = (
    "", "  ... ", "xin chào", "chào bạn", "chào cả nhà nha", "tạm biệt nhé",
    "hẹn gặp lại", "bạn dễ thương quá", "robot thông minh ghê", "giỏi quá con ơi",
    "bé đáng yêu quá", "cười đi", "cười chào bé đi", "chúc mừng sinh nhật bé",
    "cố lên nào", "chụp hình đi", "đứng lên đi", "đừng vẫy tay", "thôi khỏi bắt tay",
    "không cần thả tim", "chớ tạo dáng ngầu", "đừng đưa quà cho em bé",
    "đừng giơ nắm tay lên", "không được bắt tay", "chưa cần vẫy tay",
    "dừng vẫy tay", "hạ tay xuống", "ngừng bắt tay đi", "thôi tạo dáng đi",
    "bạn biết làm động tác gì", "bạn có biết bắt tay là gì không",
    "robot làm được những động tác nào", "bạn có biết vẫy tay không",
    "làm sao để tạo dáng ngầu", "vì sao bé thích thả tim",
    "có tặng quà không", "quà tặng gì vậy", "mua hai hộp được tặng quà gì",
    "nhận quà ở đâu", "tặng quà lúc mấy giờ", "ai đưa quà cho bé",
    "trái tim nằm ở đâu", "trái tim", "trái tim đập nhanh quá",
    "lúc nãy bạn vẫy tay hả", "vẫy tay xong chưa", "còn bắt tay không",
    "đang tạo dáng hả", "hôm qua bé tặng quà", "bắn tim rồi hả",
    "giơ nắm tay xong rồi", "khi nào bạn đưa quà",
    "bạn kia bảo vẫy tay", "bà dặn con bắt tay", "nó nói thả tim đi",
    "mẹ bảo tạo dáng đi", "kể chuyện chú gấu vẫy tay",
    "ngày xửa ngày xưa chú gấu vẫy tay", "kể chuyện về bạn robot tặng quà",
    "con vẫy tay nè", "mình vừa bắt tay bạn", "tui thả tim rồi",
    "bà tặng quà cho bé", "bé đang giơ nắm đấm", "mẹ tạo dáng chụp hình",
    "cháu làm trái tim nè", "để mình vẫy tay đi", "tôi muốn tự thả tim",
    "vay tay di", "vẫy tai đi", "vẫytay đi", "vẫy tayá", "bắt taynghen",
    "tạo dáng ngầu thật đấy", "vẫy tay là cách chào", "tặng quà thì vui",
    "thả tim nghĩa là gì", "bắt tay bằng tay nào", "vẫy tay hay lắm",
    "đừng vẫy tay và bắt tay", "dừng vẫy tay, bắt tay đi",
    "bạn kia nói: vẫy tay, thả tim đi", "con vẫy tay, mẹ thả tim",
    "đang vẫy tay và cười đi", "“vẫy tay đi”", "vẫy tay rồi sao",
    "vẫy tay vào ngày mai", "vẫy tay ôm em bé đi", "bắt tay không",
    "giơ tay lên xong chưa", "làm động tác gì", "bắt tay bà làm gì",
    "bắt tay bà", "bắt tay chụp hình nào", "thả tim bằng tay nào",
    "vẫy tay, cười, ai tặng quà", "đừng vẫy tay, và thả tim",
    "bạn kia bảo vẫy tay à không bắt tay đi", "vẫy tay rồi, sao vậy",
    "đừng vẫy tay thả tim", "đừng vẫy tay và đừng thả tim bắt tay đi",
)

CHOICES = (
    "làm động tác gì đi", "giơ tay lên", "giơ tay đi con", "đọ tay cái coi",
    "vẫy tay và bắt tay đi", "bắt tay hoặc thả tim nha",
    "vẫy tay, thả tim đi", "vẫy tay rồi bắt tay đi",
    "tặng quà cho bé với tạo dáng ngầu đi", "vẫy tay hay bắt tay",
    "vẫy tay nào, bắt tay đi",
)

ROUND_TWO_REQUESTS = {
    "wave": (
        "vẫy tay về phía hàng ghế đầu nhé", "vẫy tay qua ô cửa kính đi",
        "bạn vẫy tay chào đội múa lân nào", "vẫy chào lại với khách mới tới",
        "vẫy tay từ xa cho nhóm áo vàng", "vẫy tay nhẹ nhẹ cái",
        "vẫy tay chậm một chút được hông", "vẫy tay cao hơn xíu nha robot",
        "vẫy tay chậm một chút, đi con",
    ),
    "heart": (
        "làm trái tim ngay trước ống kính nhé", "bắn tim qua bên trái coi",
        "thả tim cho đội bưng quả", "tạo hình trái tim cao hơn chút nào",
        "làm tim to hơn xíu được không", "thả tim nhẹ nhàng giùm",
        "bắn tim lên phía ban công đi", "tạo trái tim cho cô dâu xem với",
        "thả tim về phía sân khấu đi, robot ơi",
    ),
    "handshake": (
        "bắt tay nhẹ một chút coi", "rô bốt bắt tay vị khách áo xanh đi",
        "bắt tay với trưởng nhóm bên trái", "cho em bắt tay ở giữa sân nhé",
        "mình bắt tay nhẹ nhẹ nha", "bắt tay lần nữa được hem",
        "bắt tay giúp chú rể", "robot bắt tay cụ cố một cái đi",
    ),
    "cool_pose": (
        "tạo dáng trước phông hoa giấy nào", "làm dáng kiểu người mẫu coi",
        "tạo dáng hơi nghiêng về bên trái đi", "khoanh tay tạo dáng thật chất nhé",
        "tạo dáng ngay cạnh cây thông giúp", "làm dáng cho đội nhiếp ảnh",
        "tạo dáng chụp ảnh kỷ niệm được hông", "tạo dáng giữa sân khấu nha",
    ),
    "determined": (
        "quyết tâm lên một lần nữa nhé", "giơ nắm đấm ngang vai coi",
        "giơ nắm tay thật dứt khoát nào", "thể hiện quyết tâm cho lớp lá",
        "làm động tác quyết tâm về phía máy quay đi", "giơ nắm đấm cao hơn được không",
        "giơ nắm tay thêm một nhịp nha", "giơ nắm đấm cổ vũ đội đỏ cái",
    ),
    "give_gift": (
        "trao quà cho tiết mục mở màn nhé", "tặng quà cho nhóm nhảy",
        "đưa quà cho cô mặc áo tím", "trao quà ở giữa sân đi",
        "tặng quà tận tay bạn lớp trưởng nha", "đưa quà sang hàng bên kia giùm",
        "trao quà cho khách mời xem nào", "tặng quà thêm lần nữa được khum",
    ),
}

ROUND_TWO_OTHER = (
    "vẫy tay kiểu gì vậy", "vẫy tay bao nhiêu lần đây", "vẫy tay lúc nào thế",
    "vẫy tay cho ai vậy", "vẫy tay tại sao lại vậy", "bắt tay bên nào nhỉ",
    "bắt tay có đau không", "bắt tay có cần cúi đầu không",
    "thả tim có ý nghĩa thế nào", "tặng quà cho khách nào vậy",
    "bạn mới vẫy tay hồi nãy", "thả tim khi nãy rồi mà",
    "bắt tay lúc sáng xong rồi", "robot sắp tạo dáng chụp hình phải không",
    "giơ nắm đấm ngày kia nhé", "tặng quà vào tuần sau nha",
    "tạo dáng vẫn chưa xong hả", "vẫy tay đang bị lỗi phải không",
    "bắt tay lại thôi đừng làm nữa", "tặng quà cho bé làm chi",
    "bắt tay làm chi rứa", "thả tim làm gì cho mệt",
    "vẫy tay đi theo lời mẹ dặn hôm qua", "vẫy tay là câu cô dặn em nói",
    "bắt tay nhé là lời dẫn chương trình", "thả tim theo lời bạn ấy bảo nha",
    "vẫy tay nếu bạn nghe thấy nhé", "bắt tay trừ khi trời mưa nha",
    "tạo dáng miễn là bé chịu đứng yên nhé", "nếu có khách thì tặng quà đi",
    "vẫy tay là đoạn kết của câu chuyện đấy",
    "bắt tay rồi chú thỏ chạy mất", "tạo dáng xong công chúa biến mất",
    "bạn nhỏ bắt tay con nhé", "chú rể thả tim cho cô dâu đi",
    "mình bắt tay bà hôm qua nhé", "con thả tim cho mẹ nè",
    "vẫy tay đẹp quá đi", "bắt tay mạnh ghê nha", "thả tim dễ thương quá nha",
    "tạo dáng khéo thật đấy", "giơ nắm đấm nhìn đáng sợ quá",
    "tặng quà hết bao nhiêu tiền vậy", "trao quà có mất phí không",
    "đưa quà đây đi", "đưa quà ra đây cho tôi coi",
    "vẫy tay qua bên đó đừng làm nữa", "tạo dáng ngầu là sở trường của bạn",
    "tạo dáng ngầu lắm nha", "đưa quà qua đây dùm",
    "vẫy tay cho bé và mẹ vỗ tay đi", "bắt tay bị đau được không",
)


CORRECTIONS = (
    ("vẫy tay à không bắt tay đi", "handshake"),
    ("đừng vẫy tay, thả tim đi", "heart"),
    ("đừng vẫy tay thả tim đi", "heart"),
    ("vẫy tay, à không, tạo dáng chụp ảnh đi", "cool_pose"),
    ("vẫy tay, không, bắt tay đi", "handshake"),
    ("vẫy tay, đừng bắt tay", "wave"),
    ("thả tim đi, thôi, bắt tay đi", "handshake"),
    ("vẫy tay và vẫy tay đi", "wave"),
    ("vẫy tay, à không", None),
    ("bạn đừng vẫy tay, bạn thả tim qua bên đó nhé", "heart"),
)


class GestureTests(unittest.TestCase):
    def test_round_two_requests(self):
        for gesture, sentences in ROUND_TWO_REQUESTS.items():
            for sentence in sentences:
                with self.subTest(sentence=sentence):
                    self.assertEqual(read(sentence), gesture)

    def test_round_two_other_speech(self):
        for sentence in ROUND_TWO_OTHER:
            with self.subTest(sentence=sentence):
                self.assertIsNone(read(sentence))


    def test_requests(self):
        for gesture, sentences in REQUESTS.items():
            for sentence in sentences:
                with self.subTest(sentence=sentence):
                    self.assertEqual(read(sentence), gesture)

    def test_other_speech(self):
        for sentence in OTHER:
            with self.subTest(sentence=sentence):
                self.assertIsNone(read(sentence))

    def test_choices(self):
        for sentence in CHOICES:
            with self.subTest(sentence=sentence):
                self.assertEqual(read(sentence), "choose")

    def test_corrections(self):
        for sentence, gesture in CORRECTIONS:
            with self.subTest(sentence=sentence):
                self.assertEqual(read(sentence), gesture)

    def test_spoken_responses(self):
        self.assertEqual({gesture: said[0] for gesture, said in WITH_GESTURE.items()}, {
            "wave": "Chào cả nhà nha!",
            "heart": "Tặng bạn một trái tim nè!",
            "handshake": "Rất vui được gặp bạn nha!",
            "cool_pose": "Chụp tấm hình nha!",
            "determined": "Cố lên nào!",
            "give_gift": "Một món quà dành cho bạn nè!",
        })
        self.assertTrue(CHOOSE.endswith("?"))


if __name__ == "__main__":
    unittest.main()


def test_natural_greeting_photo_pose_and_gift_requests():
    cases = [
        ("bắt tay làm quen đi", "handshake"),
        ("bắt tay làm quen nha", "handshake"),
        ("rất vui được gặp bạn, bắt tay đi", "handshake"),
        ("chụp ảnh nào, tạo dáng đi", "cool_pose"),
        ("chụp hình nha, thả tim đi", "heart"),
        ("tạo dáng để chụp ảnh đi", "cool_pose"),
        ("quyết tâm chụp ảnh đi", "determined"),
        ("quyết tâm để chụp hình nha", "determined"),
        ("đưa hộp quà đi", "give_gift"),
        ("tặng món quà cho bé đi", "give_gift"),
        ("bắt tay vào việc đi", None),
        ("bắt tay vào học đi", None),
        ("bắt tay làm bài đi", None),
        ("chụp ảnh nào", None),
        ("rất vui được gặp bạn", None),
    ]
    for text, expected in cases:
        assert read(text) == expected, text


def test_additional_everyday_gesture_phrasings():
    cases = [
        ("chào các bé đi bạn ơi!", "wave"),
        ("một hai ba chụp ảnh nào, làm dáng ngầu đi!", "cool_pose"),
        ("thôi đừng thả tim nữa, vẫy tay đi!", "wave"),
        ("thôi đừng thả tim nữa", None),
        ("một hai ba chụp ảnh nào", None),
    ]
    for text, expected in cases:
        assert read(text) == expected, text
