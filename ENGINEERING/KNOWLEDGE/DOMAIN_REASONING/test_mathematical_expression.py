import json
import unittest

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.dimensional_analysis import quantity
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.mathematical_expression import evaluate_expression


class TestMathematicalExpression(unittest.TestCase):
    def test_operator_precedence_and_parentheses(self):
        result = evaluate_expression("(2 + 3) * 4")
        self.assertEqual(result["value"], "20")
        self.assertEqual(result["unit"], "1")

    def test_exact_fraction_arithmetic(self):
        result = evaluate_expression("1 / 3 + 1 / 6")
        self.assertEqual(result["value"], "1/2")
        self.assertEqual(result["value_numerator"], 1)
        self.assertEqual(result["value_denominator"], 2)

    def test_quantity_variables_preserve_dimensions(self):
        result = evaluate_expression(
            "mass * acceleration",
            {
                "mass": quantity("2", "kg"),
                "acceleration": quantity("9.8", "m*s^-2"),
            },
        )
        self.assertEqual(result["value"], "98/5")
        self.assertEqual(result["dimension"], "kg*m*s^-2")
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False))["dimension"], "kg*m*s^-2")
        self.assertFalse(result["physical_truth_determined"])

    def test_addition_requires_matching_dimensions(self):
        with self.assertRaises(ValueError):
            evaluate_expression(
                "mass + distance",
                {"mass": quantity("1", "kg"), "distance": quantity("1", "m")},
            )

    def test_power_is_bounded_and_dimension_aware(self):
        result = evaluate_expression("length ** 2", {"length": quantity("3", "m")})
        self.assertEqual(result["value"], "9")
        self.assertEqual(result["dimension"], "m^2")
        json.dumps(result, allow_nan=False)
        with self.assertRaises(ValueError):
            evaluate_expression("2 ** 13")

    def test_division_by_zero_is_rejected(self):
        with self.assertRaises(ZeroDivisionError):
            evaluate_expression("1 / (2 - 2)")

    def test_python_execution_and_attribute_access_are_rejected(self):
        for expression in (
            "__import__('os').system('echo unsafe')",
            "mass.__class__",
            "[x for x in (1, 2)]",
        ):
            with self.subTest(expression=expression):
                with self.assertRaises(ValueError):
                    evaluate_expression(expression, {"mass": quantity("1", "kg")})

    def test_unknown_names_and_non_numeric_constants_are_rejected(self):
        with self.assertRaises(ValueError):
            evaluate_expression("unknown + 1")
        with self.assertRaises(ValueError):
            evaluate_expression("'text'")

    def test_expression_length_and_variable_types_are_bounded(self):
        with self.assertRaises(ValueError):
            evaluate_expression("1" * 513)
        with self.assertRaises(TypeError):
            evaluate_expression("x + 1", {"x": 2})


if __name__ == "__main__":
    unittest.main()
