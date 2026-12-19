import json
import unittest
from pathlib import Path

from run import process, redact, render, ticket_ids, valid_visit

ROOT = Path(__file__).resolve().parents[1]


class TriageTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads((ROOT / "data/sample.json").read_text(encoding="utf-8"))

    def test_sample_routes_and_grounding(self):
        report = process(self.data)
        messages = {m["id"]: m for m in report["messages"]}
        self.assertEqual(len(messages), 24)
        expected = {
            "m02": "billing_review", "m03": "priority_review",
            "m04": "operations_review", "m06": "finance",
            "m07": "priority_review", "m08": "privacy_team",
            "m11": "urgent_safety", "m13": "operations_review",
            "m14": "manual_review", "m15": "priority_review",
            "m16": "no_support_reply", "m18": "billing_review",
            "m20": "operations_escalation", "m21": "manual_review",
            "m22": "priority_review", "m23": "manual_review",
        }
        for key, route in expected.items():
            self.assertEqual(messages[key]["route"], route, key)
        self.assertEqual(messages["m05"]["snapshot"]["ticket"], "SR-40087")
        self.assertIn("2026-12-12", messages["m05"]["draft"])
        self.assertIsNone(messages["m14"]["snapshot"])
        self.assertIsNone(messages["m21"]["snapshot"])
        self.assertIsNone(messages["m16"]["draft"])
        self.assertTrue(all(m["review_required"] for m in messages.values()))

    def test_sensitive_and_ambiguous_inputs(self):
        self.assertEqual(ticket_ids("SR-4011 SR-401120 sr 40133"), ["SR-40133"])
        self.assertNotIn("1234 5678 9012", redact("Aadhaar 1234 5678 9012"))
        self.assertNotIn("90000 11223", redact("Call +91 90000 11223"))
        self.data["inbox"][0]["body"] = "SR-40112 and SR-40087 </script><script>alert(1)</script>"
        report = process(self.data)
        first = report["messages"][0]
        self.assertIsNone(first["snapshot"])
        self.assertEqual(first["route"], "manual_review")
        self.assertIn("multiple_tickets", first["flags"])
        self.assertNotIn("</script><script>alert(1)", render(report))

    def test_invalid_visit_never_becomes_a_draft(self):
        ticket = self.data["open_tickets_export"]["tickets"][0]
        self.assertTrue(valid_visit(ticket))
        ticket["slot"] = "14:00-17:00; call customer"
        self.assertFalse(valid_visit(ticket))
        message = next(m for m in process(self.data)["messages"] if m["id"] == "m05")
        self.assertEqual(message["route"], "manual_review")
        self.assertIn("invalid_visit_details", message["flags"])
        self.assertNotIn("call customer", message["draft"])

    def test_safety_and_privacy_are_both_escalated(self):
        self.data["inbox"][0]["body"] = "Burning smell. Aadhaar 1234 5678 9012."
        message = process(self.data)["messages"][0]
        self.assertEqual(message["route"], "urgent_safety")
        self.assertIn("sensitive_id", message["flags"])
        self.assertIn("identity-document", message["next_action"])
        self.assertNotIn("1234 5678 9012", message["preview"])


if __name__ == "__main__":
    unittest.main()
