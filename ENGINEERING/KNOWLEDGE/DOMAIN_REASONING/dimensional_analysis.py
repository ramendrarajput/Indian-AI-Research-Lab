"""Safe deterministic dimensional analysis for scientific domain adapters.

Only explicit quantities and unit symbols are accepted. No eval, external
solver, probabilistic inference, or claim about physical truth is performed.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Mapping


# SI base dimensions: mass, length, time, electric current, temperature,
# amount of substance, luminous intensity.
Dimension = tuple[Fraction, Fraction, Fraction, Fraction, Fraction, Fraction, Fraction]
_ZERO: Dimension = (Fraction(0),) * 7

_UNIT_DIMENSIONS: dict[str, Dimension] = {
    "1": _ZERO,
    "kg": (Fraction(1), Fraction(0), Fraction(0), Fraction(0), Fraction(0), Fraction(0), Fraction(0)),
    "m": (Fraction(0), Fraction(1), Fraction(0), Fraction(0), Fraction(0), Fraction(0), Fraction(0)),
    "s": (Fraction(0), Fraction(0), Fraction(1), Fraction(0), Fraction(0), Fraction(0), Fraction(0)),
    "A": (Fraction(0), Fraction(0), Fraction(0), Fraction(1), Fraction(0), Fraction(0), Fraction(0)),
    "K": (Fraction(0), Fraction(0), Fraction(0), Fraction(0), Fraction(1), Fraction(0), Fraction(0)),
    "mol": (Fraction(0), Fraction(0), Fraction(0), Fraction(0), Fraction(0), Fraction(1), Fraction(0)),
    "cd": (Fraction(0), Fraction(0), Fraction(0), Fraction(0), Fraction(0), Fraction(0), Fraction(1)),
}
_UNIT_DIMENSIONS.update({
    "Hz": (Fraction(0), Fraction(0), Fraction(-1), Fraction(0), Fraction(0), Fraction(0), Fraction(0)),
    "N": (Fraction(1), Fraction(1), Fraction(-2), Fraction(0), Fraction(0), Fraction(0), Fraction(0)),
    "J": (Fraction(1), Fraction(2), Fraction(-2), Fraction(0), Fraction(0), Fraction(0), Fraction(0)),
    "W": (Fraction(1), Fraction(2), Fraction(-3), Fraction(0), Fraction(0), Fraction(0), Fraction(0)),
    "C": (Fraction(0), Fraction(0), Fraction(1), Fraction(1), Fraction(0), Fraction(0), Fraction(0)),
    "V": (Fraction(1), Fraction(2), Fraction(-3), Fraction(-1), Fraction(0), Fraction(0), Fraction(0)),
    "Pa": (Fraction(1), Fraction(-1), Fraction(-2), Fraction(0), Fraction(0), Fraction(0), Fraction(0)),
})


@dataclass(frozen=True)
class PhysicalQuantity:
    value: Fraction
    unit: str

    @property
    def dimension(self) -> Dimension:
        return _parse_dimension(self.unit)


def _parse_dimension(unit: str) -> Dimension:
    if unit == "1":
        return _ZERO
    result = [Fraction(0)] * 7
    for token in unit.split("*"):
        symbol, separator, exponent_text = token.partition("^")
        base = _UNIT_DIMENSIONS.get(symbol)
        if base is None:
            raise ValueError(f"unsupported unit: {symbol}")
        exponent = Fraction(exponent_text) if separator else Fraction(1)
        for index, power in enumerate(base):
            result[index] += power * exponent
    return tuple(result)


def quantity(value: int | float | str | Fraction, unit: str) -> PhysicalQuantity:
    """Create a quantity; decimal strings are preferred for exact values."""
    if isinstance(value, bool):
        raise TypeError("boolean is not a physical numeric value")
    try:
        number = Fraction(str(value))
    except (ValueError, ZeroDivisionError) as exc:
        raise ValueError("value must be a finite numeric scalar") from exc
    result = PhysicalQuantity(number, unit)
    result.dimension  # Validate the unit at construction time.
    return result


def multiply(left: PhysicalQuantity, right: PhysicalQuantity) -> PhysicalQuantity:
    dimension = tuple(a + b for a, b in zip(left.dimension, right.dimension))
    return PhysicalQuantity(left.value * right.value, _format_dimension(dimension))


def divide(left: PhysicalQuantity, right: PhysicalQuantity) -> PhysicalQuantity:
    if right.value == 0:
        raise ZeroDivisionError("cannot divide by a zero-valued quantity")
    dimension = tuple(a - b for a, b in zip(left.dimension, right.dimension))
    return PhysicalQuantity(left.value / right.value, _format_dimension(dimension))


def _format_dimension(dimension: Dimension) -> str:
    for unit, known in _UNIT_DIMENSIONS.items():
        if known == dimension and unit != "1":
            return unit
    if dimension == _ZERO:
        return "1"
    symbols = ("kg", "m", "s", "A", "K", "mol", "cd")
    parts = []
    for symbol, exponent in zip(symbols, dimension):
        if exponent:
            parts.append(symbol if exponent == 1 else f"{symbol}^{exponent}")
    return "*".join(parts)


def check_equation_dimensions(
    left: PhysicalQuantity, right: PhysicalQuantity
) -> dict[str, object]:
    """Check dimensional homogeneity; numerical equality is a separate concern."""
    compatible = left.dimension == right.dimension
    return {
        "dimensionally_consistent": compatible,
        "left_dimension": _format_dimension(left.dimension),
        "right_dimension": _format_dimension(right.dimension),
        "numeric_values_equal": left.value == right.value if compatible else None,
        "physical_truth_determined": False,
        "limitations": [
            "dimensional consistency does not prove an equation physically correct",
            "unit conversion and empirical validation are outside this checker",
        ],
    }
