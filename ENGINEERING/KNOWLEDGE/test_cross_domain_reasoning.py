import unittest

from ENGINEERING.KNOWLEDGE.cross_domain_reasoning import build_cross_domain_candidate


class TestCrossDomainReasoning(unittest.TestCase):
    def payload(self):
        return {
            "reasoning_id": "demo-math-physics-1",
            "premises": [
                {"premise_id": "p-math", "domain": "mathematics", "statement": "A mathematical model is supplied."},
                {"premise_id": "p-physics", "domain": "physics", "statement": "A physical observation is supplied."},
            ],
            "evidence_refs": [
                {"evidence_id": "e-math", "source_id": "source-math"},
                {"evidence_id": "e-physics", "source_id": "source-physics"},
            ],
            "bridges": [{
                "bridge_id": "bridge-1",
                "statement": "Explicitly supplied relationship between the model and observation.",
                "premise_refs": ["p-math", "p-physics"],
                "evidence_refs": ["e-math", "e-physics"],
            }],
            "assumptions": ["The supplied bridge statement is in scope."],
            "limitations": ["Independent domain-expert review has not been performed."],
            "uncertainty": "high",
        }

    def test_explicit_bridge_builds_valid_cross_domain_candidate(self):
        result = build_cross_domain_candidate(**self.payload())
        self.assertTrue(result["validated"])
        self.assertTrue(result["cross_domain"])
        self.assertEqual(result["candidate_type"], "explicit_cross_domain_bridge")
        self.assertFalse(result["bridge_discovery_performed"])
        self.assertFalse(result["inference_performed"])
        self.assertEqual(
            result["conclusions"][0]["evidence_refs"], ["e-math", "e-physics"]
        )

    def test_single_domain_input_is_rejected(self):
        data = self.payload()
        data["premises"][1]["domain"] = "mathematics"
        with self.assertRaises(ValueError):
            build_cross_domain_candidate(**data)

    def test_missing_bridge_evidence_is_rejected(self):
        data = self.payload()
        data["bridges"][0]["evidence_refs"] = []
        with self.assertRaises(ValueError):
            build_cross_domain_candidate(**data)

    def test_unknown_premise_reference_is_rejected_by_contract(self):
        data = self.payload()
        data["bridges"][0]["premise_refs"] = ["p-math", "missing"]
        with self.assertRaises(ValueError):
            build_cross_domain_candidate(**data)


if __name__ == "__main__":
    unittest.main()
