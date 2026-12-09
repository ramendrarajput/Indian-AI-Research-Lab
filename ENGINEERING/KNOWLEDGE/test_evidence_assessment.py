import unittest

from ENGINEERING.KNOWLEDGE.evidence_assessment import assess_evidence_report


class TestEvidenceAssessment(unittest.TestCase):
    def item(self, evidence_id, source_id, stance, trust="reviewed"):
        return {
            "evidence_id": evidence_id,
            "source_id": source_id,
            "stance": stance,
            "trust_level": trust,
        }

    def test_disagreement_is_reported_without_truth_verdict(self):
        result = assess_evidence_report({
            "subject_id": "claim-1",
            "items": [
                self.item("e1", "source-a", "supports"),
                self.item("e2", "source-b", "refutes"),
            ],
        })
        self.assertEqual(result["evidence_state"], "disputed")
        self.assertEqual(result["distinct_source_count"], 2)
        self.assertFalse(result["truth_determined"])
        self.assertFalse(result["inference_performed"])
        self.assertIn("supporting_and_refuting_evidence_coexist", result["limitations"])

    def test_empty_and_context_only_reports_are_not_overstated(self):
        empty = assess_evidence_report({"subject_id": "claim-2", "items": []})
        self.assertEqual(empty["evidence_state"], "insufficient_evidence")
        self.assertIn("no_evidence_records", empty["limitations"])
        context = assess_evidence_report({
            "subject_id": "claim-3",
            "items": [self.item("e3", "source-a", "context", "unverified")],
        })
        self.assertEqual(context["evidence_state"], "context_only")
        self.assertIn("context_does_not_establish_claim_direction", context["limitations"])
        self.assertIn("source_trust_not_established", context["limitations"])

    def test_support_only_and_refute_only_are_distinguished(self):
        support = assess_evidence_report({
            "subject_id": "claim-4",
            "items": [self.item("e4", "source-a", "supports", "verified")],
        })
        refute = assess_evidence_report({
            "subject_id": "claim-5",
            "items": [self.item("e5", "source-a", "refutes", "verified")],
        })
        self.assertEqual(support["evidence_state"], "supporting_evidence_only")
        self.assertEqual(refute["evidence_state"], "refuting_evidence_only")

    def test_malformed_or_missing_provenance_is_rejected(self):
        with self.assertRaises(ValueError):
            assess_evidence_report({"subject_id": "claim-6", "items": [{"stance": "supports"}]})
        with self.assertRaises(ValueError):
            assess_evidence_report({"subject_id": "claim-7", "items": [{"source_id": "s", "stance": "unknown"}]})


if __name__ == "__main__":
    unittest.main()
