"""Unified deterministic diagnostics for bounded scientific models."""
from __future__ import annotations

from fractions import Fraction
from collections.abc import Mapping
from typing import Any

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_model_validation import (
    validate_scientific_model,
)


def diagnose_scientific_model(model: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a model and emit stable, machine-readable diagnostic findings.

    Findings describe supplied-value validation and declared dependencies only.
    They are not proof of physical truth or a symbolic satisfiability result.
    """
    validation = validate_scientific_model(model)
    findings: list[dict[str, Any]] = []

    def add(code: str, severity: str, record_ids: list[str], message: str,
            variable_names: list[str] | None = None) -> None:
        findings.append({
            "diagnostic_id": f"{code}:{','.join(record_ids)}",
            "code": code,
            "severity": severity,
            "record_ids": sorted(set(record_ids)),
            "variables": sorted(set(variable_names or [])),
            "message": message,
        })

    for cycle in validation["dependency_cycles"]:
        add(
            "DEPENDENCY_CYCLE", "error", cycle,
            "A circular dependency exists in the declared equation producer graph.",
        )

    records = validation["results"]
    by_lhs: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        result = record["validation"]
        if result["status"] == "dimension_mismatch":
            add(
                "DIMENSION_MISMATCH", "error", [record["record_id"]],
                "The equation sides have incompatible physical dimensions.",
                record["dependencies"],
            )
        elif result["status"] == "not_satisfied_for_supplied_values":
            add(
                "EQUATION_NOT_SATISFIED", "error", [record["record_id"]],
                "The equation is not numerically satisfied for the supplied values.",
                record["dependencies"],
            )
        if record["record_type"] == "constraint":
            by_lhs.setdefault(record["lhs"], []).append(record)

    for lhs, group in sorted(by_lhs.items()):
        for index, first in enumerate(group):
            for second in group[index + 1:]:
                first_validation = first["validation"]
                second_validation = second["validation"]
                if (
                    first_validation["status"] == "dimension_mismatch"
                    or second_validation["status"] == "dimension_mismatch"
                ):
                    continue
                a = first_validation["right"]
                b = second_validation["right"]
                if a["dimension"] != b["dimension"]:
                    continue
                av = Fraction(a["value_numerator"], a["value_denominator"])
                bv = Fraction(b["value_numerator"], b["value_denominator"])
                if av != bv:
                    add(
                        "CONSTRAINT_CONFLICT", "error",
                        [first["record_id"], second["record_id"]],
                        f"Constraints require the same expression ({lhs}) to equal different dimension-compatible values.",
                        first["dependencies"] + second["dependencies"],
                    )

    findings.sort(key=lambda item: (item["code"], item["record_ids"]))
    impacted: dict[str, list[str]] = {}
    for variable, consumers in validation["variable_consumers"].items():
        impacted[variable] = consumers

    root_causes = [
        {
            "root_cause_id": finding["diagnostic_id"],
            "diagnostic_code": finding["code"],
            "affected_records": finding["record_ids"],
            "affected_variables": finding["variables"],
        }
        for finding in findings
    ]
    return {
        "model_id": validation["model_id"],
        "status": "diagnostics_found" if findings else "no_diagnostics_found",
        "validation_status": validation["status"],
        "diagnostic_count": len(findings),
        "error_count": sum(item["severity"] == "error" for item in findings),
        "findings": findings,
        "root_cause_groups": root_causes,
        "variable_impact_map": impacted,
        "validation": validation,
        "physical_truth_determined": False,
        "symbolic_satisfiability_proven": False,
        "limitations": [
            "findings apply only to supplied variable values",
            "constraint conflicts compare only identical left-hand expression strings",
            "root-cause groups are diagnostic associations, not causal proof",
            "symbolic solving, inequality constraints, unit conversion and empirical validation are unsupported",
        ],
    }
