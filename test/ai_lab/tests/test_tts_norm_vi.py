"""Unit tests for pure-stdlib Vietnamese TTS text normalizer."""
import unittest

from hybrid.tts_norm_vi import normalize_vi_for_tts


class TestTtsNormVi(unittest.TestCase):
    def test_times_dates_and_timezone(self):
        raw = "Ngày Hội mở cửa từ 15h00 đến 22h00, từ 01/05/2030 đến 30/09/2030 (UTC+07:00)."
        out = normalize_vi_for_tts(raw)
        self.assertIn("15 giờ đến 22 giờ", out)
        self.assertIn("1 tháng 5 năm 2030", out)
        self.assertIn("30 tháng 9 năm 2030", out)
        self.assertNotIn("h00", out.lower())
        self.assertNotIn("UTC", out)

        self.assertEqual(normalize_vi_for_tts("Mở lúc 08:30, đóng lúc 17:00."), "Mở lúc 8 giờ 30 phút, đóng lúc 17 giờ.")

    def test_prices_and_abbreviations(self):
        self.assertEqual(
            normalize_vi_for_tts("Vé 35.000 đồng/người, HTX & CLB nhận mã QR."),
            "Vé 35 nghìn đồng một người, Hợp tác xã & Câu lạc bộ nhận mã quy rờ.",
        )
        self.assertEqual(normalize_vi_for_tts("Giá 50000 đồng."), "Giá 50 nghìn đồng.")
        self.assertEqual(normalize_vi_for_tts("Chào R1!"), "Chào Rờ một!")


if __name__ == "__main__":
    unittest.main()
