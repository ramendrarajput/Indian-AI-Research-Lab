import unittest

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.dimensional_analysis import quantity
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_model_orchestrator import (
    orchestrate_scientific_model_validation,
)


class TestScientificModelOrchestrator(unittest.TestCase):
    def test_clean_model_completes_all_stages(self):
        report = orchestrate_scientific_model_validation({
            "model_id": "clean",
            "variables": {"x": quantity("2", "m")},
            "equations": [{"equation_id": "identity", "lhs": "x", "rhs": "x"}],
        })
        self.assertEqual(report["status"], "validated_for_supplied_values")
        self.assertEqual(report["pipeline_status"], "completed")
        self.assertEqual([s["status"] for s in report["stages"]], ["completed"] * 3)

    def test_conflicting_constraints_are_in_unified_result(self):
        report = orchestrate_scientific_model_validation({
            "model_id": "conflict",
            "variables": {
                "x": quantity("1", "m"),
                "y": quantity("1", "m"),
                "z": quantity("2", "m"),
            },
            "equations": [{"equation_id": "identity", "lhs": "x", "rhs": "x"}],
            "constraints": [
                {"constraint_id": "c1", "lhs": "x", "rhs": "y"},
                {"constraint_id": "c2", "lhs": "x", "rhs": "z"},
            ],
        })
        self.assertEqual(report["status"], "validation_findings")
        self.assertEqual(report["summary"]["constraint_conflicts"], 1)
        self.assertIsNotNone(report["diagnostics"])

    def test_invalid_contract_fails_closed(self):
        report = orchestrate_scientific_model_validation({
            "model_id": "invalid", "variables": {}, "equations": [],
        })
        self.assertEqual(report["status"], "validation_failed")
        self.assertEqual(report["pipeline_status"], "failed")
        self.assertEqual(report["stages"][0]["stage"], "scientific_model_validation")
        self.assertIsNone(report["constraint_analysis"])

    def test_dimension_mismatch_is_not_marked_valid(self):
        report = orchestrate_scientific_model_validation({
            "model_id": "dimensions",
            "variables": {
                "distance": quantity("2", "m"),
                "time": quantity("3", "s"),
            },
            "equations": [{"equation_id": "bad", "lhs": "distance", "rhs": "time"}],
        })
        self.assertEqual(report["status"], "validation_findings")
        self.assertGreater(report["summary"]["diagnostic_count"], 0)

    def test_non_mapping_input_is_rejected(self):
        with self.assertRaises(TypeError):
            orchestrate_scientific_model_validation([])


if __name__ == "__main__":
    unittest.main()
