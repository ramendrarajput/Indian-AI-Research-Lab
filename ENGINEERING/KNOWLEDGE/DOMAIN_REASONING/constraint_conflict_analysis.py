"""Conservative pairwise conflict analysis for scientific model constraints.

Only constraints with identical normalized LHS expressions are compared.
This is a bounded contradiction detector, not a symbolic theorem prover.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from typing import Any

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.dimensional_analysis import PhysicalQuantity
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.equation_validation import validate_equation


def analyze_constraint_conflicts(
    constraints: list[Mapping[str, Any]] | tuple[Mapping[str, Any], ...],
    variables: Mapping[str, PhysicalQuantity],
) -> dict[str, Any]:
    """Find contradictory equalities that constrain the exact same LHS.

    Each record requires constraint_id, lhs and rhs. Expressions are evaluated
    with the restricted equation evaluator. Pairwise comparison is performed
    only when both RHS values have compatible dimensions.
    """
    if not isinstance(constraints, (list, tuple)):
        raise ValueError("constraints must be a list or tuple")
    if not isinstance(variables, Mapping):
        raise TypeError("variables must be a mapping")

    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    seen: set[str] = set()
    evaluated: list[dict[str, Any]] = []

    for item in constraints:
        if not isinstance(item, Mapping):
            raise ValueError("each constraint must be a mapping")
        identifier = item.get("constraint_id")
        lhs = item.get("lhs")
        rhs = item.get("rhs")
        if not isinstance(identifier, str) or not identifier.strip():
            raise ValueError("constraint_id must be a non-empty string")
        identifier = identifier.strip()
        if identifier in seen:
            raise ValueError(f"duplicate constraint_id: {identifier}")
        seen.add(identifier)
        if not isinstance(lhs, str) or not lhs.strip():
            raise ValueError(f"{identifier}.lhs must be a non-empty string")
        if not isinstance(rhs, str) or not rhs.strip():
            raise ValueError(f"{identifier}.rhs must be a non-empty string")

        result = validate_equation(lhs, rhs, variables)
        record = {
            "constraint_id": identifier,
            "lhs": lhs.strip(),
            "rhs": rhs.strip(),
            "evaluation": result,
        }
        evaluated.append(record)
        groups[lhs.strip()].append(record)

    conflicts: list[dict[str, Any]] = []
    for lhs, group in sorted(groups.items()):
        for index, first in enumerate(group):
            for second in group[index + 1:]:
                a = first["evaluation"]
                b = second["evaluation"]
                if not a["dimensionally_consistent"] or not b["dimensionally_consistent"]:
                    continue
                left_a = a["right"]
                left_b = b["right"]
                same_dimension = left_a["dimension"] == left_b["dimension"]
                if not same_dimension:
                    continue
                value_a = (left_a["value_numerator"], left_a["value_denominator"])
                value_b = (left_b["value_numerator"], left_b["value_denominator"])
                from fractions import Fraction
                if Fraction(*value_a) != Fraction(*value_b):
                    conflicts.append({
                        "constraint_ids": [first["constraint_id"], second["constraint_id"]],
                        "expression": lhs,
                        "kind": "contradictory_equalities",
                        "values": [left_a, left_b],
                        "explanation": (
                            "The same left-hand expression is required to equal "
                            "two different values with compatible dimensions."
                        ),
                    })

    conflicted_ids = sorted({
        identifier
        for conflict in conflicts
        for identifier in conflict["constraint_ids"]
    })
    return {
        "status": "conflicts_detected" if conflicts else "no_conflicts_detected",
        "constraint_count": len(evaluated),
        "conflict_count": len(conflicts),
        "conflicted_constraint_ids": conflicted_ids,
        "conflicts": conflicts,
        "evaluations": evaluated,
        "limitations": [
            "only identical normalized left-hand expressions are compared",
            "symbolic equivalence and algebraic simplification are not supported",
            "inequality and interval constraints are not supported",
            "absence of detected conflicts is not proof of global satisfiability",
        ],
    }
