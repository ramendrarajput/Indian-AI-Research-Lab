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
