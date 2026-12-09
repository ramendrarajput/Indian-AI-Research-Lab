"""Bounded scientific-model contract validation for BRAHMA.

The validator checks declared variables, equation structure, dependencies and
per-equation consistency for explicitly supplied values. It does not infer
missing values, solve systems, or establish empirical/physical truth.
"""
from __future__ import annotations

import ast
from collections.abc import Mapping
from typing import Any

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.dimensional_analysis import PhysicalQuantity
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.equation_validation import validate_equation


def _non_empty(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value.strip()


def _expression_names(expression: str) -> set[str]:
    try:
        tree = ast.parse(expression, mode="eval")
    except (SyntaxError, ValueError) as exc:
        raise ValueError("invalid equation expression") from exc
    return {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}


def validate_scientific_model(model: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a model mapping with variables and equation/constraint records.

    Required fields:
      model_id: non-empty string
      variables: mapping[str, PhysicalQuantity]
      equations: non-empty sequence of {equation_id, lhs, rhs}
    Optional:
      constraints: sequence of {constraint_id, lhs, rhs}

    Constraints use the same equality contract as equations in this initial
    version; inequality constraints and symbolic solving are not supported.
    """
    if not isinstance(model, Mapping):
        raise TypeError("model must be a mapping")
    model_id = _non_empty(model.get("model_id"), "model_id")
    variables = model.get("variables")
    equations = model.get("equations")
    constraints = model.get("constraints", ())

    if not isinstance(variables, Mapping):
        raise ValueError("variables must be a mapping")
    if any(not isinstance(name, str) or not name.isidentifier() or name.startswith("_")
           for name in variables):
        raise ValueError("variable names must be public Python identifiers")
    for name, value in variables.items():
        if not isinstance(value, PhysicalQuantity):
            raise TypeError(f"variable {name} must be a PhysicalQuantity")
        value.dimension  # Validate declared units even if unused.

    if not isinstance(equations, (list, tuple)) or not equations:
        raise ValueError("equations must be a non-empty list or tuple")
    if not isinstance(constraints, (list, tuple)):
        raise ValueError("constraints must be a list or tuple")

    records = [("equation", item) for item in equations]
    records.extend(("constraint", item) for item in constraints)
    seen_ids: set[str] = set()
    dependencies: dict[str, list[str]] = {}
    results: list[dict[str, Any]] = []

    for kind, record in records:
        if not isinstance(record, Mapping):
            raise ValueError(f"each {kind} must be a mapping")
        identifier = _non_empty(
            record.get("equation_id") if kind == "equation" else record.get("constraint_id"),
            f"{kind}_id",
        )
        if identifier in seen_ids:
            raise ValueError(f"duplicate model record id: {identifier}")
        seen_ids.add(identifier)
        lhs = _non_empty(record.get("lhs"), f"{identifier}.lhs")
        rhs = _non_empty(record.get("rhs"), f"{identifier}.rhs")
        names = _expression_names(lhs) | _expression_names(rhs)
        unknown = sorted(names - set(variables))
        if unknown:
            raise ValueError(f"{identifier} references undeclared variables: {', '.join(unknown)}")
        dependencies[identifier] = sorted(names)
        evaluation = validate_equation(lhs, rhs, variables)
        results.append({
            "record_id": identifier,
            "record_type": kind,
            "dependencies": sorted(names),
            "validation": evaluation,
        })

    failed = [
        item for item in results
        if item["validation"]["status"] != "satisfied_for_supplied_values"
    ]
    return {
        "model_id": model_id,
        "status": "consistent_for_supplied_values" if not failed else "inconsistent_for_supplied_values",
        "record_count": len(results),
        "failed_record_ids": [item["record_id"] for item in failed],
        "dependency_graph": dependencies,
        "results": results,
        "physical_truth_determined": False,
        "symbolic_solution_performed": False,
        "limitations": [
            "results apply only to the supplied variable values",
            "constraints are equality checks; inequalities are not supported",
            "dependency graph records expression references, not causal relationships",
            "unit conversion, symbolic solving, and empirical validation are not supported",
        ],
    }
