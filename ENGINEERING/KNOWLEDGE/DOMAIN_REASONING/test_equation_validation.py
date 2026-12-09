import unittest

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.dimensional_analysis import quantity
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.equation_validation import validate_equation


class TestEquationValidation(unittest.TestCase):
    def test_newtons_second_law_for_supplied_values(self):
        result = validate_equation(
            "mass * acceleration",
            "force",
            {
                "mass": quantity("2", "kg"),
                "acceleration": quantity("9.8", "m*s^-2"),
                "force": quantity("19.6", "N"),
            },
        )
        self.assertEqual(result["status"], "satisfied_for_supplied_values")
        self.assertTrue(result["dimensionally_consistent"])
        self.assertTrue(result["numerically_equal_for_supplied_values"])
        self.assertFalse(result["physical_truth_determined"])

    def test_dimension_mismatch_is_reported_without_numeric_comparison(self):
        result = validate_equation(
            "mass", "distance",
            {"mass": quantity("1", "kg"), "distance": quantity("1", "m")},
        )
        self.assertEqual(result["status"], "dimension_mismatch")
        self.assertIsNone(result["numerically_equal_for_supplied_values"])

    def test_dimensionally_valid_but_numerically_unsatisfied(self):
        result = validate_equation(
            "mass * acceleration", "force",
            {
                "mass": quantity("2", "kg"),
                "acceleration": quantity("10", "m*s^-2"),
                "force": quantity("19", "N"),
            },
        )
        self.assertEqual(result["status"], "not_satisfied_for_supplied_values")
        self.assertTrue(result["dimensionally_consistent"])
        self.assertFalse(result["numerically_equal_for_supplied_values"])

    def test_restricted_expression_security_is_inherited(self):
        with self.assertRaises(ValueError):
            validate_equation("__import__('os')", "1")

    def test_missing_expressions_are_rejected(self):
        with self.assertRaises(ValueError):
            validate_equation("", "1")
        with self.assertRaises(ValueError):
            validate_equation("1", " ")


if __name__ == "__main__":
    unittest.main()
