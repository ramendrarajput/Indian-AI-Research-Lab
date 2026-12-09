import unittest

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.dimensional_analysis import quantity
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_model_validation import validate_scientific_model


class TestScientificModelValidation(unittest.TestCase):
    def test_consistent_model_and_dependency_graph(self):
        result = validate_scientific_model({
            "model_id": "newtons-second-law",
            "variables": {
                "mass": quantity("2", "kg"),
                "acceleration": quantity("9.8", "m*s^-2"),
                "force": quantity("19.6", "N"),
            },
            "equations": [
                {"equation_id": "force-law", "lhs": "mass * acceleration", "rhs": "force"}
            ],
        })
        self.assertEqual(result["status"], "consistent_for_supplied_values")
        self.assertEqual(result["dependency_graph"]["force-law"], ["acceleration", "force", "mass"])
        self.assertFalse(result["physical_truth_determined"])

    def test_numerical_inconsistency_is_reported(self):
        result = validate_scientific_model({
            "model_id": "bad-assignment",
            "variables": {"x": quantity("2", "m"), "y": quantity("3", "m")},
            "equations": [{"equation_id": "same-length", "lhs": "x", "rhs": "y"}],
        })
        self.assertEqual(result["status"], "inconsistent_for_supplied_values")
        self.assertEqual(result["failed_record_ids"], ["same-length"])

    def test_undeclared_variable_fails_closed(self):
        with self.assertRaises(ValueError):
            validate_scientific_model({
                "model_id": "missing-variable",
                "variables": {"x": quantity("1", "m")},
                "equations": [{"equation_id": "e1", "lhs": "x", "rhs": "y"}],
            })

    def test_duplicate_record_ids_are_rejected(self):
        with self.assertRaises(ValueError):
            validate_scientific_model({
                "model_id": "duplicate",
                "variables": {"x": quantity("1", "m")},
                "equations": [{"equation_id": "same", "lhs": "x", "rhs": "x"}],
                "constraints": [{"constraint_id": "same", "lhs": "x", "rhs": "x"}],
            })

    def test_invalid_variable_type_is_rejected(self):
        with self.assertRaises(TypeError):
            validate_scientific_model({
                "model_id": "bad-variable",
                "variables": {"x": 1},
                "equations": [{"equation_id": "e1", "lhs": "x", "rhs": "x"}],
            })

    def test_model_and_equation_requirements(self):
        with self.assertRaises(ValueError):
            validate_scientific_model({"model_id": "", "variables": {}, "equations": []})

    def test_explicit_dependency_graph_and_topological_order(self):
        result = validate_scientific_model({
            "model_id": "chain",
            "variables": {
                "x": quantity("1", "m"),
                "y": quantity("1", "m"),
                "z": quantity("1", "m"),
            },
            "equations": [
                {"equation_id": "derive-y", "produces": "y", "lhs": "y", "rhs": "x"},
                {"equation_id": "derive-z", "produces": "z", "lhs": "z", "rhs": "y"},
            ],
        })
        self.assertEqual(result["equation_dependency_graph"]["derive-z"], ["derive-y"])
        self.assertEqual(result["topological_order"], ["derive-y", "derive-z"])
        self.assertEqual(result["status"], "consistent_for_supplied_values")

    def test_circular_dependencies_are_detected(self):
        result = validate_scientific_model({
            "model_id": "cycle",
            "variables": {"x": quantity("1", "m"), "y": quantity("1", "m")},
            "equations": [
                {"equation_id": "derive-x", "produces": "x", "lhs": "x", "rhs": "y"},
                {"equation_id": "derive-y", "produces": "y", "lhs": "y", "rhs": "x"},
            ],
        })
        self.assertEqual(result["status"], "dependency_cycle")
        self.assertTrue(result["dependency_cycles"])
        self.assertEqual(result["topological_order"], [])

    def test_duplicate_producers_are_rejected(self):
        with self.assertRaises(ValueError):
            validate_scientific_model({
                "model_id": "duplicate-producer",
                "variables": {"x": quantity("1", "m"), "y": quantity("1", "m")},
                "equations": [
                    {"equation_id": "one", "produces": "y", "lhs": "y", "rhs": "x"},
                    {"equation_id": "two", "produces": "y", "lhs": "y", "rhs": "x"},
                ],
            })

    def test_producer_lhs_must_be_declared_output(self):
        with self.assertRaises(ValueError):
            validate_scientific_model({
                "model_id": "wrong-output",
                "variables": {"x": quantity("1", "m"), "y": quantity("1", "m")},
                "equations": [
                    {"equation_id": "derive-y", "produces": "y", "lhs": "x", "rhs": "x"}
                ],
            })


if __name__ == "__main__":
    unittest.main()
