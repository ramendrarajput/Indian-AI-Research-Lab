import unittest

from ENGINEERING.KNOWLEDGE.conflict_analysis import analyze_evidence_conflicts


class TestConflictAnalysis(unittest.TestCase):
    def report(self, items):
        return {"subject_id": "claim-1", "items": items}

    def item(self, evidence_id, source_id, stance, trust="verified"):
        return {
            "evidence_id": evidence_id,
            "source_id": source_id,
            "stance": stance,
            "trust_level": trust,
        }

    def test_disagreement_across_sources_is_not_resolved(self):
        result = analyze_evidence_conflicts(self.report([
            self.item("e1", "source-a", "supports"),
            self.item("e2", "source-b", "refutes"),
        ]))
        self.assertEqual(result["conflict_type"], "cross_source_disagreement")
        self.assertEqual(result["evidence_state"], "disputed")
        self.assertFalse(result["conflict_resolved"])
        self.assertFalse(result["truth_determined"])

    def test_disagreement_within_one_source_is_identified(self):
        result = analyze_evidence_conflicts(self.report([
            self.item("e1", "source-a", "supports"),
            self.item("e2", "source-a", "refutes"),
        ]))
        self.assertEqual(result["conflict_type"], "within_source_disagreement")
        self.assertEqual(result["sources_with_internal_disagreement"], ["source-a"])
        self.assertIn("limited_source_diversity", result["metadata_flags"])

    def test_context_and_empty_evidence_are_not_overstated(self):
        context = analyze_evidence_conflicts(self.report([
            self.item("e1", "source-a", "context", "unverified"),
        ]))
        self.assertEqual(context["conflict_type"], "context_without_direction")
        self.assertIn("source_trust_not_established", context["metadata_flags"])
        empty = analyze_evidence_conflicts(self.report([]))
        self.assertEqual(empty["conflict_type"], "insufficient_evidence")

    def test_mixed_trust_labels_are_reported_as_metadata(self):
        result = analyze_evidence_conflicts(self.report([
            self.item("e1", "source-a", "supports", "verified"),
            self.item("e2", "source-b", "refutes", "unverified"),
        ]))
        self.assertIn("mixed_source_trust_labels", result["metadata_flags"])
        self.assertFalse(result["inference_performed"])


if __name__ == "__main__":
    unittest.main()
