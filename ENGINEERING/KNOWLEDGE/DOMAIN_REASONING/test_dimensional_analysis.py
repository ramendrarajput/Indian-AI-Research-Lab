import unittest
from fractions import Fraction

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.dimensional_analysis import (
    check_equation_dimensions,
    divide,
    multiply,
    quantity,
)


class TestDimensionalAnalysis(unittest.TestCase):
    def test_newtons_second_law_dimensions_match(self):
        mass = quantity("2", "kg")
        acceleration = divide(quantity("9.8", "m"), multiply(quantity("1", "s"), quantity("1", "s")))
        force = multiply(mass, acceleration)
        expected = quantity("19.6", "N")
        result = check_equation_dimensions(force, expected)
        self.assertTrue(result["dimensionally_consistent"])
        self.assertTrue(result["numeric_values_equal"])
        self.assertFalse(result["physical_truth_determined"])

    def test_energy_dimensions_match_joule(self):
        force = quantity("10", "N")
        distance = quantity("3", "m")
        work = multiply(force, distance)
        self.assertEqual(work.dimension, quantity("30", "J").dimension)

    def test_incompatible_dimensions_are_rejected_as_equation(self):
        result = check_equation_dimensions(quantity("5", "kg"), quantity("5", "m"))
        self.assertFalse(result["dimensionally_consistent"])
        self.assertIsNone(result["numeric_values_equal"])

    def test_compound_units_support_chained_operations(self):
        acceleration = divide(quantity("10", "m"), multiply(quantity("2", "s"), quantity("2", "s")))
        force = multiply(quantity("3", "kg"), acceleration)
        self.assertEqual(force.dimension, quantity("7.5", "N").dimension)

    def test_unknown_units_and_zero_division_fail_closed(self):
        with self.assertRaises(ValueError):
            quantity("1", "parsec")
        with self.assertRaises(ZeroDivisionError):
            divide(quantity("1", "m"), quantity("0", "s"))

    def test_boolean_is_not_accepted_as_quantity(self):
        with self.assertRaises(TypeError):
            quantity(True, "kg")


if __name__ == "__main__":
    unittest.main()
