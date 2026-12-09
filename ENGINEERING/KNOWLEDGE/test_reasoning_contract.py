import unittest

from ENGINEERING.KNOWLEDGE.reasoning_contract import validate_reasoning_result


class TestReasoningContract(unittest.TestCase):
    def valid_result(self):
        return {
            "reasoning_id": "reason-1",
            "premises": [
                {"premise_id": "p-physics", "domain": "physics", "statement": "Example premise A"},
                {"premise_id": "p-math", "domain": "mathematics", "statement": "Example premise B"},
            ],
            "evidence_refs": [
                {"evidence_id": "e-1", "source_id": "source-1"},
                {"evidence_id": "e-2", "source_id": "source-2"},
            ],
            "conclusions": [{
                "conclusion_id": "c-1",
                "statement": "A proposed, not established, relationship.",
                "premise_refs": ["p-physics", "p-math"],
                "evidence_refs": ["e-1", "e-2"],
            }],
            "assumptions": ["The supplied premises are in scope."],
            "limitations": ["The relationship has not been independently verified."],
            "uncertainty": "high",
        }

    def test_valid_cross_domain_result_preserves_provenance_and_uncertainty(self):
        result = validate_reasoning_result(self.valid_result())
        self.assertTrue(result["validated"])
        self.assertTrue(result["cross_domain"])
        self.assertEqual(result["uncertainty"], "high")
        self.assertFalse(result["truth_determined"])
        self.assertFalse(result["inference_performed"])
        self.assertEqual(result["conclusions"][0]["evidence_refs"], ["e-1", "e-2"])

    def test_conclusion_without_evidence_is_rejected(self):
        result = self.valid_result()
        result["conclusions"][0]["evidence_refs"] = []
        with self.assertRaises(ValueError):
            validate_reasoning_result(result)

    def test_unknown_premise_or_evidence_reference_is_rejected(self):
        result = self.valid_result()
        result["conclusions"][0]["premise_refs"] = ["missing"]
        with self.assertRaises(ValueError):
            validate_reasoning_result(result)
        result = self.valid_result()
        result["conclusions"][0]["evidence_refs"] = ["missing"]
        with self.assertRaises(ValueError):
            validate_reasoning_result(result)

    def test_invalid_uncertainty_and_duplicate_ids_are_rejected(self):
        result = self.valid_result()
        result["uncertainty"] = "certain"
        with self.assertRaises(ValueError):
            validate_reasoning_result(result)
        result = self.valid_result()
        result["premises"].append(dict(result["premises"][0]))
        with self.assertRaises(ValueError):
            validate_reasoning_result(result)


if __name__ == "__main__":
    unittest.main()
