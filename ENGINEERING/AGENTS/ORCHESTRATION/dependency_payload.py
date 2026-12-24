"""Bounded data contract shared by Agent dependency handoff and messages."""
from __future__ import annotations

import math
from typing import Any

def snapshot_dependency_value(value: Any) -> Any:
    """Copy only bounded JSON-like values; never invoke custom copy hooks."""
    budget = {"nodes": 0}
    max_nodes = 10_000
    max_depth = 32
    max_string_length = 1_000_000

    def visit(item: Any, depth: int) -> Any:
        budget["nodes"] += 1
        if budget["nodes"] > max_nodes:
            raise ValueError("dependency output exceeds maximum item count")
        if depth > max_depth:
            raise ValueError("dependency output exceeds maximum nesting depth")
        item_type = type(item)
        if item is None or item_type is bool:
            return item
        if item_type is str:
            if len(item) > max_string_length:
                raise ValueError("dependency output string exceeds maximum length")
            return item
        if item_type is int:
            if item.bit_length() > 4096:
                raise ValueError("dependency output integer exceeds maximum size")
            return item
        if item_type is float:
            if not math.isfinite(item):
                raise ValueError("dependency output numbers must be finite")
            return item
        if item_type is dict:
            result = {}
            for key, child in item.items():
                if type(key) is not str:
                    raise TypeError("dependency output object keys must be strings")
                if len(key) > max_string_length:
                    raise ValueError("dependency output key exceeds maximum length")
                result[key] = visit(child, depth + 1)
            return result
        if item_type in (list, tuple):
            return [visit(child, depth + 1) for child in item]
        raise TypeError("dependency output must contain only JSON-compatible values")

    return visit(value, 0)

