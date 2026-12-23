"""KB002 V4.6 unit tests: price vs rules priority and multi-event / multi-fact RAG (synthetic events)."""
import json
from pathlib import Path
import tempfile
import unittest

from hybrid import knowledge as kb, rag_v4


def _make_lib(tmpdir: Path) -> kb.Library:
    ev_dir = tmpdir / "events"
    ev_dir.mkdir(exist_ok=True)
    events = [
        {
            "id": "hoi-bien",
            "name": "Hội Biển",
            "aliases": ["Chợ Biển"],
            "status": "approved",
            "version": 1,
            "starts": "2026-01-01T00:00:00+07:00",
            "ends": "2028-01-01T00:00:00+07:00",
            "facts": [
                {"key": "ten", "topic": "name", "questions": ["tên đầy đủ"], "text": "Tên chính thức là Hội Biển.", "source": "b1"},
                {"key": "gia", "topic": "price", "questions": ["giá vé"], "text": "Vé giá 40000 đồng.", "source": "b2"},
                {"key": "mien", "topic": "price", "questions": ["miễn vé"], "text": "Trẻ dưới 6 tuổi được miễn.", "source": "b3"},
                {"key": "mo-cua", "topic": "time", "questions": ["giờ mở"], "text": "Mở cửa lúc 08:00.", "source": "b4"},
                {"key": "dong-cua", "topic": "time", "questions": ["giờ đóng"], "text": "Đóng cửa lúc 17:00.", "source": "b5"},
                {"key": "dia-diem", "topic": "place", "questions": ["ở đâu"], "text": "Hội diễn ra tại Nhà Sóng.", "source": "b6"},
                {"key": "cong", "topic": "place", "questions": ["cổng vào"], "text": "Vào cổng Đông.", "source": "b7"},
                {"key": "to-chuc", "topic": "organizers", "questions": ["ai tổ chức"], "text": "Nhóm Cát tổ chức hội.", "source": "b8"},
                {"key": "san-pham", "topic": "products", "questions": ["bán gì"], "text": "Bán vỏ sò và nến thơm.", "source": "b9"},
                {"key": "loi-vao", "topic": "rules", "questions": ["xe lăn"], "text": "Người dùng xe lăn đi cổng B.", "source": "b10"},
            ],
        },
        {
            "id": "hoi-bien-dem",
            "name": "Hội Biển Đêm",
            "aliases": ["Biển Đêm"],
            "status": "approved",
            "version": 1,
            "starts": "2026-01-01T00:00:00+07:00",
            "ends": "2028-01-01T00:00:00+07:00",
            "facts": [
                {"key": "ten", "topic": "name", "questions": ["tên đầy đủ"], "text": "Tên chính thức là Hội Biển Đêm.", "source": "d1"},
                {"key": "uu-dai", "topic": "price", "questions": ["vé cặp"], "text": "Vé cặp trước 18:00 giá 70000 đồng.", "source": "d2"},
                {"key": "dia-diem", "topic": "place", "questions": ["ở đâu"], "text": "Hội diễn ra tại Bãi Đèn.", "source": "d3"},
                {"key": "to-chuc", "topic": "organizers", "questions": ["ai tổ chức"], "text": "CLB Hải Âu tổ chức hội.", "source": "d4"},
                {"key": "san-pham", "topic": "products", "questions": ["bán gì"], "text": "Bán đèn lồng và tranh cát.", "source": "d5"},
                {"key": "loi-vao", "topic": "rules", "questions": ["xe lăn"], "text": "Có lối dốc cạnh cổng chính.", "source": "d6"},
            ],
        },
    ]
    for ev in events:
        (ev_dir / f"{ev['id']}.json").write_text(json.dumps(ev, ensure_ascii=False), encoding="utf-8")
    return kb.Library([ev_dir])


class TestV46RagMulti(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.lib = _make_lib(Path(self._tmp.name))
        self.idx = self.lib.rag_index
        self.active = ["hoi-bien", "hoi-bien-dem"]

    def tearDown(self):
        self._tmp.cleanup()

    def test_price_beats_rules_for_exemption_and_price_rule(self):
        t1, _ = rag_v4.detect_requested_topics("Em cháu có được miễn theo diện trẻ nhỏ không?")
        self.assertIn("price", t1)
        self.assertNotIn("rules", t1)

        t2, _ = rag_v4.detect_requested_topics("Mua vé hai người sớm thì quy định giá và giờ thế nào?")
        self.assertIn("price", t2)
        self.assertNotIn("rules", t2)

        # True rule/accessibility still stays rules
        t3, _ = rag_v4.detect_requested_topics("Người đi xe lăn có quy định lối vào thế nào?")
        self.assertIn("rules", t3)

    def test_match_all_distinct_overlapping_names(self):
        hits = self.idx.match_all_distinct_events("Hội Biển với Hội Biển Đêm nằm ở đâu mỗi hội?", self.active)
        self.assertEqual([e for _, _, e in hits], ["hoi-bien", "hoi-bien-dem"])

        # Negated second event is NOT a multi-event query
        neg = self.idx.match_all_distinct_events("Hội Biển, không phải Hội Biển Đêm", self.active)
        self.assertEqual([e for _, _, e in neg], ["hoi-bien"])

    def test_multi_event_shared_and_elliptical_and_all_ref(self):
        r1 = rag_v4.retrieve_candidates(self.idx, "Hội Biển với Hội Biển Đêm nằm ở đâu mỗi hội?", self.active)
        self.assertEqual(r1.status, "multi_direct")
        self.assertEqual([(e, f.key) for e, f in r1.facts], [("hoi-bien", "dia-diem"), ("hoi-bien-dem", "dia-diem")])

        r2 = rag_v4.retrieve_candidates(self.idx, "Gian hàng Hội Biển bán gì, còn Hội Biển Đêm thì sao?", self.active)
        self.assertEqual(r2.status, "multi_direct")
        self.assertEqual([(e, f.key) for e, f in r2.facts], [("hoi-bien", "san-pham"), ("hoi-bien-dem", "san-pham")])

        r3 = rag_v4.retrieve_candidates(self.idx, "Cho tên chính thức của cả hai theo đúng thứ tự.", self.active, last_event_order=("hoi-bien-dem", "hoi-bien"))
        self.assertEqual(r3.status, "multi_direct")
        self.assertEqual([(e, f.key) for e, f in r3.facts], [("hoi-bien-dem", "ten"), ("hoi-bien", "ten")])

    def test_multi_fact_same_topic_time_pair_and_mixed_place_org(self):
        r_time = rag_v4.retrieve_candidates(self.idx, "Cho bác giờ mở và giờ đóng Hội Biển.", self.active)
        self.assertEqual(r_time.status, "multi_direct")
        self.assertEqual([(e, f.key) for e, f in r_time.facts], [("hoi-bien", "mo-cua"), ("hoi-bien", "dong-cua")])

        r_mix = rag_v4.retrieve_candidates(self.idx, "Nhắc chỗ diễn ra Hội Biển với tên bên tổ chức luôn.", self.active)
        self.assertEqual(r_mix.status, "multi_direct")
        self.assertEqual({(e, f.key) for e, f in r_mix.facts}, {("hoi-bien", "dia-diem"), ("hoi-bien", "to-chuc")})


if __name__ == "__main__":
    unittest.main()
