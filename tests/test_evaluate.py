import unittest

from scripts.evaluate import canonical, normalize_case


class EvaluationHarnessTests(unittest.TestCase):
    def test_normalizes_customer_turns_and_gold_fields(self):
        case = normalize_case({
            "awb_number": "AWB-123",
            "messages": [
                {"role": "assistant", "text": "What slot works?"},
                {"role": "customer", "text": "Kal shaam"},
            ],
            "gold_outcome": {"intent": "reschedule", "action": "reschedule", "resolution": "reattempt scheduled"},
            "language": "hinglish",
        })
        self.assertEqual("AWB-123", case["awb"])
        self.assertEqual(["Kal shaam"], case["messages"])
        self.assertEqual("reschedule", case["intent"])
        self.assertEqual("reschedule", case["action"])
        self.assertEqual("reattempt scheduled", case["outcome"])
        self.assertEqual("hinglish", case["language"])

    def test_canonical_outcome_aliases(self):
        self.assertEqual("rto_confirmed", canonical("refusal"))
        self.assertEqual("reattempt_scheduled", canonical("reschedule"))


if __name__ == "__main__":
    unittest.main()
