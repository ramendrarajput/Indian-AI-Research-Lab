"""Restricted AST-based mathematical expression evaluator for BRAHMA.

This evaluates arithmetic over exact-rational PhysicalQuantity values. It never
uses eval/exec, imports, attribute access, indexing, calls, or arbitrary Python.
"""
from __future__ import annotations

import ast
from fractions import Fraction
from typing import Mapping

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.dimensional_analysis import (
    PhysicalQuantity,
    quantity,
    multiply,
    divide,
    _format_dimension,
)


MAX_EXPRESSION_LENGTH = 512
MAX_AST_NODES = 128
MAX_ABS_EXPONENT = 12


def _format_base_dimension(dimension) -> str:
    """Serialize dimensions using SI base symbols, never derived-unit aliases."""
    symbols = ("kg", "m", "s", "A", "K", "mol", "cd")
    parts = [
        symbol if exponent == 1 else f"{symbol}^{exponent}"
        for symbol, exponent in zip(symbols, dimension)
        if exponent
    ]
    return "*".join(parts) if parts else "1"


def _same_dimension(left: PhysicalQuantity, right: PhysicalQuantity) -> None:
    if left.dimension != right.dimension:
        raise ValueError("addition and subtraction require matching dimensions")


def _add(left: PhysicalQuantity, right: PhysicalQuantity) -> PhysicalQuantity:
    _same_dimension(left, right)
    return PhysicalQuantity(left.value + right.value, left.unit)


def _subtract(left: PhysicalQuantity, right: PhysicalQuantity) -> PhysicalQuantity:
    _same_dimension(left, right)
    return PhysicalQuantity(left.value - right.value, left.unit)


def _power(value: PhysicalQuantity, exponent: int) -> PhysicalQuantity:
    if abs(exponent) > MAX_ABS_EXPONENT:
        raise ValueError("exponent exceeds the supported bound")
    if value.value == 0 and exponent < 0:
        raise ZeroDivisionError("zero cannot be raised to a negative power")
    dimension = tuple(power * exponent for power in value.dimension)
    return PhysicalQuantity(
        value.value ** exponent,
        _format_dimension(dimension),
    )


def evaluate_expression(
    expression: str,
    variables: Mapping[str, PhysicalQuantity] | None = None,
) -> dict[str, object]:
    """Evaluate bounded arithmetic over quantities and return an explainable result."""
    if not isinstance(expression, str) or not expression.strip():
        raise ValueError("expression must be a non-empty string")
    if len(expression) > MAX_EXPRESSION_LENGTH:
        raise ValueError("expression exceeds the maximum length")
    if variables is None:
        variables = {}
    if not isinstance(variables, Mapping):
        raise TypeError("variables must be a mapping")

    try:
        tree = ast.parse(expression, mode="eval")
    except (SyntaxError, ValueError) as exc:
        raise ValueError("invalid mathematical expression") from exc
    nodes = list(ast.walk(tree))
    if len(nodes) > MAX_AST_NODES:
        raise ValueError("expression exceeds the maximum syntax complexity")

    def visit(node: ast.AST) -> PhysicalQuantity:
        if isinstance(node, ast.Expression):
            return visit(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                raise ValueError("only numeric constants are supported")
            return quantity(str(node.value), "1")
        if isinstance(node, ast.Name):
            if node.id.startswith("_") or node.id not in variables:
                raise ValueError(f"unknown variable: {node.id}")
            value = variables[node.id]
            if not isinstance(value, PhysicalQuantity):
                raise TypeError(f"variable {node.id} must be a PhysicalQuantity")
            # Force validation of the unit/dimension before use.
            value.dimension
            return value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            value = visit(node.operand)
            return PhysicalQuantity(
                value.value if isinstance(node.op, ast.UAdd) else -value.value,
                value.unit,
            )
        if isinstance(node, ast.BinOp):
            left = visit(node.left)
            if isinstance(node.op, ast.Add):
                return _add(left, visit(node.right))
            if isinstance(node.op, ast.Sub):
                return _subtract(left, visit(node.right))
            if isinstance(node.op, ast.Mult):
                return multiply(left, visit(node.right))
            if isinstance(node.op, ast.Div):
                return divide(left, visit(node.right))
            if isinstance(node.op, ast.Pow):
                exponent_node = node.right
                if not (
                    isinstance(exponent_node, ast.Constant)
                    and isinstance(exponent_node.value, int)
                    and not isinstance(exponent_node.value, bool)
                ):
                    raise ValueError("exponents must be integer literals")
                return _power(left, exponent_node.value)
        raise ValueError(f"unsupported expression element: {type(node).__name__}")

    result = visit(tree)
    return {
        "value_numerator": result.value.numerator,
        "value_denominator": result.value.denominator,
        "value": str(result.value),
        "unit": result.unit,
        # Canonical text keeps exact rational exponents while remaining JSON-safe.
        "dimension": _format_base_dimension(result.dimension),
        "expression": expression,
        "evaluation_mode": "restricted_ast_exact_rational",
        "physical_truth_determined": False,
        "limitations": [
            "arithmetic evaluation is not empirical or scientific validation",
            "unit conversion and symbolic equation solving are not supported",
        ],
    }
