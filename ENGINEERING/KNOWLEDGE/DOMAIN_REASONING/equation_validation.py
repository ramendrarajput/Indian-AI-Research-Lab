"""Deterministic equation evaluation and dimensional validation for BRAHMA.

This checks both sides under explicitly supplied variable values. It does not
solve equations symbolically or establish empirical/physical truth.
"""
from __future__ import annotations

from collections.abc import Mapping

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.dimensional_analysis import (
    PhysicalQuantity,
    check_equation_dimensions,
)
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.mathematical_expression import (
    evaluate_expression,
)


def validate_equation(
    left_expression: str,
    right_expression: str,
    variables: Mapping[str, PhysicalQuantity] | None = None,
) -> dict[str, object]:
    """Evaluate both sides and report dimensional and assigned-value consistency."""
    if not isinstance(left_expression, str) or not left_expression.strip():
        raise ValueError("left_expression must be a non-empty string")
    if not isinstance(right_expression, str) or not right_expression.strip():
        raise ValueError("right_expression must be a non-empty string")

    left = evaluate_expression(left_expression, variables)
    right = evaluate_expression(right_expression, variables)

    # Reconstruct exact quantities from evaluator's rational result.
    from fractions import Fraction
    from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.dimensional_analysis import quantity

    left_quantity = quantity(
        Fraction(left["value_numerator"], left["value_denominator"]),
        left["unit"],
    )
    right_quantity = quantity(
        Fraction(right["value_numerator"], right["value_denominator"]),
        right["unit"],
    )
    dimensions = check_equation_dimensions(left_quantity, right_quantity)
    compatible = bool(dimensions["dimensionally_consistent"])
    values_equal = (
        left_quantity.value == right_quantity.value if compatible else None
    )

    if not compatible:
        status = "dimension_mismatch"
    elif values_equal:
        status = "satisfied_for_supplied_values"
    else:
        status = "not_satisfied_for_supplied_values"

    return {
        "status": status,
        "dimensionally_consistent": compatible,
        "numerically_equal_for_supplied_values": values_equal,
        "left": left,
        "right": right,
        "physical_truth_determined": False,
        "symbolic_solution_performed": False,
        "limitations": [
            "validation applies only to the supplied variable values",
            "symbolic equation solving and unit conversion are not supported",
            "dimensional and numeric consistency do not establish empirical truth",
        ],
    }
