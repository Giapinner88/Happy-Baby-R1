"""KB002 V4.4 architectural RAG tests (synthetic events, zero holdout strings)."""
import json
from pathlib import Path
import tempfile
import unittest

from hybrid import knowledge as kb, rag_v4, stage2


def _make_lib(tmpdir: Path) -> kb.Library:
    ev_dir = tmpdir / "events"
    ev_dir.mkdir(exist_ok=True)
    events = [
        {
            "id": "hoi-sao",
            "name": "Hội Sao",
            "aliases": ["Sao", "Ngày Sao"],
            "status": "approved",
            "version": 1,
            "starts": "2026-01-01T00:00:00+07:00",
            "ends": "2028-01-01T00:00:00+07:00",
            "facts": [
                {"key": "ten", "topic": "name", "questions": ["tên đầy đủ", "tên chính thức"], "text": "Tên chính thức là Hội Sao.", "source": "s1"},
                {"key": "ve-lon", "topic": "price", "questions": ["vé người lớn"], "text": "Vé người lớn giá 40000 đồng.", "source": "s2"},
                {"key": "ve-nho", "topic": "price", "questions": ["vé trẻ em"], "text": "Trẻ dưới 6 tuổi miễn vé.", "source": "s3"},
                {"key": "dia-diem", "topic": "place", "questions": ["ở đâu", "vị trí"], "text": "Hội diễn ra tại Nhà Tròn, Khu Đông.", "source": "s4"},
                {"key": "cong", "topic": "place", "questions": ["cổng nào", "lối vào"], "text": "Khách vào từ Cổng Bắc.", "source": "s5"},
                {"key": "mo-cua", "topic": "time", "questions": ["mấy giờ mở cửa"], "text": "Mở cửa lúc 08:00.", "source": "s6"},
                {"key": "dong-cua", "topic": "time", "questions": ["mấy giờ đóng cửa"], "text": "Đóng cửa lúc 17:00.", "source": "s7"},
                {"key": "btc", "topic": "organizers", "questions": ["đơn vị tổ chức"], "text": "Đơn vị tổ chức là Nhóm Ánh Sao.", "source": "s8"},
                {"key": "show", "topic": "programme", "questions": ["biểu diễn đèn"], "text": "Biểu diễn đèn lúc 19:00 tại Sân Bắc.", "source": "s9"},
                {"key": "mua", "topic": "rules", "questions": ["nếu trời mưa"], "text": "Khi mưa, khách vào Cửa Phụ 1.", "source": "s10"},
                {"key": "anh", "topic": "rules", "questions": ["chụp ảnh"], "text": "Được chụp không flash.", "source": "s11"},
            ],
        },
        {
            "id": "hoi-sao-moi",
            "name": "Hội Sao Mới",
            "aliases": ["Sao Mới", "Hội S Mới"],
            "status": "approved",
            "version": 1,
            "starts": "2026-01-01T00:00:00+07:00",
            "ends": "2028-01-01T00:00:00+07:00",
            "facts": [
                {"key": "ten", "topic": "name", "questions": ["tên đầy đủ"], "text": "Tên chính thức là Hội Sao Mới.", "source": "m1"},
                {"key": "ve-lon", "topic": "price", "questions": ["vé người lớn"], "text": "Vé người lớn giá 60000 đồng.", "source": "m2"},
                {"key": "ve-nho", "topic": "price", "questions": ["vé trẻ em"], "text": "Vé trẻ em giá 20000 đồng.", "source": "m3"},
            ],
        },
        {
            "id": "hoi-sao-dem",
            "name": "Hội Sao Đêm",
            "aliases": ["Sao Đêm"],
            "status": "approved",
            "version": 1,
            "starts": "2026-01-01T00:00:00+07:00",
            "ends": "2028-01-01T00:00:00+07:00",
            "facts": [
                {"key": "ten", "topic": "name", "questions": ["tên đầy đủ"], "text": "Tên chính thức là Hội Sao Đêm.", "source": "d1"},
                {"key": "ve-lon", "topic": "price", "questions": ["vé người lớn"], "text": "Vé người lớn giá 55000 đồng.", "source": "d2"},
            ],
        },
    ]
    for ev in events:
        (ev_dir / f"{ev['id']}.json").write_text(json.dumps(ev, ensure_ascii=False), encoding="utf-8")
    return kb.Library([ev_dir])


class TestV44RagArch(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.lib = _make_lib(Path(self._tmp.name))
        self.idx = self.lib.rag_index
        self.active = list(self.lib.events.keys())

    def tearDown(self):
        self._tmp.cleanup()

    def test_self_correction_markers(self):
        cases = [
            ("Hội Sao Mới à à tôi hỏi Hội Sao thôi", ["hoi-sao"]),
            ("Chị hỏi Hội Sao Đêm... chị nhầm, Hội Sao.", ["hoi-sao"]),
            ("Hội Sao Đêm mở mấy giờ... khoan, Hội Sao Mới mới đúng.", ["hoi-sao-moi"]),
            ("Hội Sao Mới à khoan, Hội Sao Đêm", ["hoi-sao-dem"]),
            ("Anh hỏi Hội Sao Đêm anh lộn Hội Sao", ["hoi-sao"]),
        ]
        for q, expected in cases:
            self.assertTrue(stage2.has_self_correction(q), q)
            hits, _ = self.idx.match_events(q, self.active)
            self.assertEqual(hits, expected, q)

    def test_negated_event_exclusion(self):
        hits, _ = self.idx.match_events("Hội có chữ Đêm, không phải chữ Mới. Vé bao nhiêu?", self.active)
        self.assertEqual(hits, ["hoi-sao-dem"])
        hits2, _ = self.idx.match_events("Tôi hỏi Hội Sao, chứ không phải Hội Sao Mới", self.active)
        self.assertEqual(hits2, ["hoi-sao"])

    def test_common_lowercase_modifier_does_not_hijack_active_event(self):
        # "mới" as adverb must NOT switch away from active hoi-sao
        res = rag_v4.retrieve_candidates(
            self.idx,
            "Cháu bác mới năm tuổi. Bác dắt cháu đi có mất vé không?",
            self.active,
            active_event_id="hoi-sao",
        )
        self.assertEqual(res.event_ids, ("hoi-sao",))
        # Explicit capitalized / marker reference DOES switch
        hits, _ = self.idx.match_events("Ở hội Mới thì giá vé bao nhiêu?", self.active)
        self.assertEqual(hits, ["hoi-sao-moi"])

    def test_gate_vs_price_and_organizer_and_name_topics(self):
        t_gate, _ = rag_v4.detect_requested_topics("Hội Sao vào cổng nào nhỉ?")
        self.assertIn("place", t_gate)
        self.assertNotIn("price", t_gate)

        t_fee, _ = rag_v4.detect_requested_topics("Vào cửa miễn phí hả?")
        self.assertIn("price", t_fee)

        t_org, _ = rag_v4.detect_requested_topics("Xin tên bên tổ chức của hội mình vừa hỏi vé.")
        self.assertEqual(t_org, ["organizers"])

        t_name, _ = rag_v4.detect_requested_topics("Trên lịch biệt danh Hội Sao ghi tên chính thức thế nào?")
        self.assertEqual(t_name, ["name"])

        t_rain, _ = rag_v4.detect_requested_topics("Nếu trời mưa thì vào cửa nào thay cổng thường?")
        self.assertEqual(t_rain, ["rules"])

        t_prog, _ = rag_v4.detect_requested_topics("Biểu diễn đèn ở sân nào, mấy giờ?")
        self.assertEqual(t_prog, ["programme"])

        t_pos, _ = rag_v4.detect_requested_topics("Cho tôi vị trí chính xác của hội.")
        self.assertIn("place", t_pos)

    def test_multi_topic_with_ambiguous_subtopic_never_silently_drops(self):
        res = rag_v4.retrieve_candidates(
            self.idx,
            "Đọc tên đầy đủ cạnh vị trí của hội giúp mình.",
            self.active,
            active_event_id="hoi-sao",
        )
        self.assertEqual(res.status, "ambiguous")
        keys = {f.key for _, f in res.facts}
        self.assertIn("ten", keys)
        self.assertTrue(keys & {"dia-diem", "cong"})


if __name__ == "__main__":
    unittest.main()
