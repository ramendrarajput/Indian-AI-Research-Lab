import unittest

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.dimensional_analysis import quantity
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_model_diagnostics import diagnose_scientific_model


class TestScientificModelDiagnostics(unittest.TestCase):
    def test_clean_model_has_no_findings(self):
        report = diagnose_scientific_model({
            "model_id": "clean",
            "variables": {"x": quantity("2", "m")},
            "equations": [{"equation_id": "identity", "lhs": "x", "rhs": "x"}],
        })
        self.assertEqual(report["status"], "no_diagnostics_found")
        self.assertEqual(report["diagnostic_count"], 0)

    def test_reports_dimension_and_value_mismatches(self):
        report = diagnose_scientific_model({
            "model_id": "invalid",
            "variables": {
                "distance": quantity("2", "m"),
                "time": quantity("3", "s"),
                "other_distance": quantity("4", "m"),
            },
            "equations": [
                {"equation_id": "bad-dim", "lhs": "distance", "rhs": "time"},
                {"equation_id": "bad-value", "lhs": "distance", "rhs": "other_distance"},
            ],
        })
        codes = {item["code"] for item in report["findings"]}
        self.assertIn("DIMENSION_MISMATCH", codes)
        self.assertIn("EQUATION_NOT_SATISFIED", codes)

    def test_reports_constraint_conflict_and_root_cause_group(self):
        report = diagnose_scientific_model({
            "model_id": "conflicting",
            "variables": {
                "x": quantity("1", "m"),
                "y": quantity("1", "m"),
                "z": quantity("2", "m"),
            },
            "equations": [{"equation_id": "base", "lhs": "x", "rhs": "x"}],
            "constraints": [
                {"constraint_id": "c1", "lhs": "x", "rhs": "y"},
                {"constraint_id": "c2", "lhs": "x", "rhs": "z"},
            ],
        })
        conflict = [f for f in report["findings"] if f["code"] == "CONSTRAINT_CONFLICT"]
        self.assertEqual(len(conflict), 1)
        self.assertEqual(conflict[0]["record_ids"], ["c1", "c2"])
        self.assertEqual(report["root_cause_groups"][0]["diagnostic_code"], "CONSTRAINT_CONFLICT")

    def test_reports_dependency_cycle(self):
        report = diagnose_scientific_model({
            "model_id": "cycle",
            "variables": {"x": quantity("1", "m"), "y": quantity("1", "m")},
            "equations": [
                {"equation_id": "make-x", "produces": "x", "lhs": "x", "rhs": "y"},
                {"equation_id": "make-y", "produces": "y", "lhs": "y", "rhs": "x"},
            ],
        })
        self.assertIn("DEPENDENCY_CYCLE", {f["code"] for f in report["findings"]})

    def test_impact_map_and_machine_readable_codes(self):
        report = diagnose_scientific_model({
            "model_id": "impact",
            "variables": {"x": quantity("1", "m")},
            "equations": [{"equation_id": "identity", "lhs": "x", "rhs": "x"}],
        })
        self.assertEqual(report["variable_impact_map"]["x"], ["identity"])
        self.assertEqual(report["findings"], [])


if __name__ == "__main__":
    unittest.main()
