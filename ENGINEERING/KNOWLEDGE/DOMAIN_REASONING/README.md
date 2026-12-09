# BRAHMA Domain Reasoning

Domain adapters provide bounded, deterministic operations for specific knowledge domains. They are not autonomous agents and do not establish empirical truth.

## Mathematical expression evaluation

`mathematical_expression.py` evaluates a restricted Python AST grammar over exact-rational `PhysicalQuantity` values. Supported syntax is numeric constants, declared quantity variables, unary plus/minus, parentheses, addition, subtraction, multiplication, division, and bounded integer powers. Addition/subtraction require identical dimensions. Unknown variables, unsupported AST nodes, invalid units, excessive expression length/AST size/exponents, and division by zero fail closed.

The evaluator never invokes `eval` or `exec`, and does not support function calls, imports, attributes, indexing, comprehensions, symbolic equation solving, unit conversion, or empirical validation. It returns a structured result including exact numerator/denominator, unit/dimension, evaluation mode, and limitations. Mathematical evaluation and dimensional consistency do not prove a physical model correct.

Run tests:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_dimensional_analysis
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_mathematical_expression
```

## Deterministic equation validation

`equation_validation.py` evaluates the left and right expressions using the restricted exact-rational expression evaluator and explicitly supplied `PhysicalQuantity` variables. It reports dimensional compatibility separately from numeric equality for those supplied values. It does not solve equations symbolically, infer missing variables, convert units, or establish empirical/physical truth.

Statuses are `dimension_mismatch`, `satisfied_for_supplied_values`, and `not_satisfied_for_supplied_values`. A satisfied result applies only to the supplied values; it is not proof that a physical law is universally true.

Run tests:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_equation_validation
```

## Scientific model validation

`scientific_model_validation.py` validates a bounded model contract containing a model identifier, declared `PhysicalQuantity` variables, equations, and optional equality constraints. It checks variable declarations, duplicate record identifiers, expression references, and each record by reusing the restricted equation validator. The result includes per-record status and an expression dependency map.

The initial contract deliberately supports equality constraints only. Its dependency graph represents referenced variables, not causality. Results apply only to supplied values; symbolic solving, inequality constraints, unit conversion, and empirical validation are not supported.

Run tests:

```bash
python -m unittest -v ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.test_scientific_model_validation
```
