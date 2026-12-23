"""Unit tests for V4.11 response diversification, anti-repeat, and spoken gesture accompaniment."""
import unittest
from hybrid import dialogue, v3
from hybrid.evidence import Evidence, Ledger, Value
from test_evidence_dispatch import PEOPLE


class TestV411Diversity(unittest.TestCase):
    def test_count_and_past_and_gesture_pools_are_varied(self):
        led = Ledger("div", lambda: 100.0)
        led.begin()
        link = led.ask("people", "observation", budget_s=2)
        ev = Evidence(link, "observation", "ready", "fake", Value(3, "người", PEOPLE), 100.0, 101.0)
        outs = [dialogue.count(ev, turn=t) for t in range(1, 10)]
        self.assertGreaterEqual(len(set(outs)), 8)

        drops = [dialogue.count(Evidence(link, "observation", "ready", "fake", Value(2, "người", PEOPLE), 100.0, 101.0), turn=t, previous=4) for t in range(1, 6)]
        self.assertEqual(len(set(drops)), 5)

        gifts = [dialogue.gesture_say("give_gift", "cô", "con", t) for t in range(5)]
        self.assertEqual(len(set(gifts)), 5)
        self.assertTrue(all("cô" in g.lower() for g in gifts))

        # No back-to-back repeat in safe_chat_fallback
        st = v3.DialogueState()
        chat_outs = [v3.safe_chat_fallback("chat", st, turn=t) for t in range(1, 10)]
        for a, b in zip(chat_outs, chat_outs[1:]):
            self.assertNotEqual(a, b)
        self.assertGreaterEqual(len(set(chat_outs)), 7)


if __name__ == "__main__":
    unittest.main()
