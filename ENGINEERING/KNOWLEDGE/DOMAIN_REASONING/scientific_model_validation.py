"""Bounded scientific-model contract validation for BRAHMA.

The validator checks declared variables, equation structure, explicit
producer/dependency relationships and per-equation consistency for supplied
values. It does not solve equations symbolically or establish empirical truth.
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


def _is_variable_expression(expression: str, variable: str) -> bool:
    try:
        tree = ast.parse(expression, mode="eval")
    except (SyntaxError, ValueError) as exc:
        raise ValueError("invalid equation expression") from exc
    return isinstance(tree.body, ast.Name) and tree.body.id == variable


def _dependency_analysis(records: list[dict[str, Any]]) -> tuple[
    dict[str, list[str]], list[str], list[list[str]], dict[str, list[str]]
]:
    producers = {
        item["produces"]: item["record_id"]
        for item in records
        if item["record_type"] == "equation" and item.get("produces")
    }
    graph: dict[str, list[str]] = {}
    consumers: dict[str, list[str]] = {}
    for item in records:
        record_id = item["record_id"]
        dependencies = item["dependencies"]
        graph[record_id] = sorted({
            producers[name] for name in dependencies
            if name in producers
        })
        for name in dependencies:
            consumers.setdefault(name, []).append(record_id)

    state: dict[str, int] = {}
    stack: list[str] = []
    cycles: list[list[str]] = []
    order: list[str] = []

    def visit(node: str) -> None:
        state[node] = 1
        stack.append(node)
        for dependency in graph[node]:
            if state.get(dependency, 0) == 0:
                visit(dependency)
            elif state.get(dependency) == 1:
                start = stack.index(dependency)
                cycle = stack[start:] + [dependency]
                if cycle not in cycles:
                    cycles.append(cycle)
        stack.pop()
        state[node] = 2
        order.append(node)

    for node in sorted(graph):
        if state.get(node, 0) == 0:
            visit(node)

    return (
        {key: graph[key] for key in sorted(graph)},
        order if not cycles else [],
        cycles,
        {key: sorted(set(value)) for key, value in sorted(consumers.items())},
    )


def validate_scientific_model(model: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a model with variables and equation/constraint records.

    Required: model_id, variables and non-empty equations.
    Optional equation field produces declares an output variable. Its LHS
    must be exactly that variable; dependencies are inferred from RHS names.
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
        value.dimension

    if not isinstance(equations, (list, tuple)) or not equations:
        raise ValueError("equations must be a non-empty list or tuple")
    if not isinstance(constraints, (list, tuple)):
        raise ValueError("constraints must be a list or tuple")

    records = [("equation", item) for item in equations]
    records.extend(("constraint", item) for item in constraints)
    seen_ids: set[str] = set()
    produced_variables: set[str] = set()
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
        produces = record.get("produces") if kind == "equation" else None
        if produces is not None:
            produces = _non_empty(produces, f"{identifier}.produces")
            if produces not in variables:
                raise ValueError(f"{identifier} produces undeclared variable: {produces}")
            if produces in produced_variables:
                raise ValueError(f"multiple equations produce variable: {produces}")
            if not _is_variable_expression(lhs, produces):
                raise ValueError(f"{identifier}.lhs must be exactly the produced variable {produces}")
            produced_variables.add(produces)
            names = _expression_names(rhs)
        else:
            names = _expression_names(lhs) | _expression_names(rhs)

        unknown = sorted(names - set(variables))
        if unknown:
            raise ValueError(f"{identifier} references undeclared variables: {', '.join(unknown)}")
        evaluation = validate_equation(lhs, rhs, variables)
        results.append({
            "record_id": identifier,
            "record_type": kind,
            "lhs": lhs,
            "rhs": rhs,
            "produces": produces,
            "dependencies": sorted(names),
            "validation": evaluation,
        })

    equation_graph, topological_order, cycles, variable_consumers = _dependency_analysis(results)
    failed = [
        item for item in results
        if item["validation"]["status"] != "satisfied_for_supplied_values"
    ]
    if cycles:
        status = "dependency_cycle"
    elif failed:
        status = "inconsistent_for_supplied_values"
    else:
        status = "consistent_for_supplied_values"

    return {
        "model_id": model_id,
        "status": status,
        "consistency_status": (
            "inconsistent_for_supplied_values" if failed
            else "consistent_for_supplied_values"
        ),
        "record_count": len(results),
        "failed_record_ids": [item["record_id"] for item in failed],
        "variable_dependency_graph": {item["record_id"]: item["dependencies"] for item in results},
        "dependency_graph": {item["record_id"]: item["dependencies"] for item in results},
        "equation_dependency_graph": equation_graph,
        "topological_order": topological_order,
        "dependency_cycles": cycles,
        "variable_consumers": variable_consumers,
        "results": results,
        "physical_truth_determined": False,
        "symbolic_solution_performed": False,
        "limitations": [
            "results apply only to supplied variable values",
            "dependency edges require explicit equation produces declarations",
            "constraints are equality checks; symbolic conflict solving is not supported",
            "dependency graph represents declared data dependencies, not causality",
            "unit conversion and empirical validation are not supported",
        ],
    }
