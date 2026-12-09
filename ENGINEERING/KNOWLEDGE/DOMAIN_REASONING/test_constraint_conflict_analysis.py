import unittest

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.constraint_conflict_analysis import analyze_constraint_conflicts
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.dimensional_analysis import quantity


class TestConstraintConflictAnalysis(unittest.TestCase):
    def test_detects_contradictory_equalities_for_same_expression(self):
        result = analyze_constraint_conflicts(
            [
                {"constraint_id": "c1", "lhs": "x", "rhs": "y"},
                {"constraint_id": "c2", "lhs": "x", "rhs": "z"},
            ],
            {
                "x": quantity("1", "m"),
                "y": quantity("1", "m"),
                "z": quantity("2", "m"),
            },
        )
        self.assertEqual(result["status"], "conflicts_detected")
        self.assertEqual(result["conflict_count"], 1)
        self.assertEqual(result["conflicts"][0]["constraint_ids"], ["c1", "c2"])

    def test_equivalent_rhs_values_are_not_conflicts(self):
        result = analyze_constraint_conflicts(
            [
                {"constraint_id": "c1", "lhs": "x", "rhs": "y"},
                {"constraint_id": "c2", "lhs": "x", "rhs": "1*y"},
            ],
            {"x": quantity("2", "m"), "y": quantity("2", "m")},
        )
        self.assertEqual(result["status"], "no_conflicts_detected")

    def test_different_lhs_expressions_are_not_claimed_as_conflict(self):
        result = analyze_constraint_conflicts(
            [
                {"constraint_id": "c1", "lhs": "x", "rhs": "1"},
                {"constraint_id": "c2", "lhs": "y", "rhs": "2"},
            ],
            {"x": quantity("1", "m"), "y": quantity("2", "m")},
        )
        self.assertEqual(result["conflict_count"], 0)

    def test_duplicate_ids_rejected(self):
        with self.assertRaises(ValueError):
            analyze_constraint_conflicts(
                [
                    {"constraint_id": "same", "lhs": "x", "rhs": "1"},
                    {"constraint_id": "same", "lhs": "x", "rhs": "2"},
                ],
                {"x": quantity("1", "m")},
            )

    def test_invalid_or_unsafe_expression_fails_closed(self):
        with self.assertRaises(ValueError):
            analyze_constraint_conflicts(
                [{"constraint_id": "bad", "lhs": "__import__('os')", "rhs": "1"}],
                {},
            )


if __name__ == "__main__":
    unittest.main()
