"""Coordinated validation pipeline for bounded scientific models."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_model_validation import (
    validate_scientific_model,
)
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.constraint_conflict_analysis import (
    analyze_constraint_conflicts,
)
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_model_diagnostics import (
    diagnose_scientific_model,
)


def orchestrate_scientific_model_validation(
    model: Mapping[str, Any], *, knowledge_graph: Any | None = None,
    evidence_max_age: Any = None, source_contents: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run model validation, explicit constraint analysis and diagnostics.

    Each stage is isolated in the report. Any stage error makes the overall
    pipeline fail closed; successful sub-stages are never presented as proof
    that the full model is valid or physically true.
    """
    if not isinstance(model, Mapping):
        raise TypeError("model must be a mapping")

    stages: list[dict[str, Any]] = []

    def run_stage(name: str, operation: Any) -> Any:
        try:
            result = operation()
        except Exception as exc:
            stages.append({
                "stage": name,
                "status": "failed",
                "error_type": type(exc).__name__,
                "error": str(exc),
            })
            return None
        stages.append({"stage": name, "status": "completed"})
        return result

    validation = run_stage("scientific_model_validation", lambda: validate_scientific_model(model))
    if validation is None:
        return {
            "model_id": model.get("model_id") if isinstance(model.get("model_id"), str) else None,
            "status": "validation_failed",
            "pipeline_status": "failed",
            "failed_stages": [stage["stage"] for stage in stages if stage["status"] == "failed"],
            "stages": stages,
            "validation": None,
            "constraint_analysis": None,
            "diagnostics": None,
            "physical_truth_determined": False,
        }

    constraint_analysis = run_stage(
        "constraint_conflict_analysis",
        lambda: analyze_constraint_conflicts(
            model.get("constraints", ()), model.get("variables", {})
        ),
    )
    diagnostics = run_stage(
        "scientific_model_diagnostics",
        lambda: diagnose_scientific_model(model),
    )
    provenance = None
    freshness = None
    if knowledge_graph is not None:
        from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_model_provenance import (
            bind_scientific_model_provenance,
        )
        provenance = run_stage(
            "scientific_model_provenance",
            lambda: bind_scientific_model_provenance(model, knowledge_graph),
        )
        from datetime import timedelta
        from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_evidence_freshness import (
            assess_scientific_evidence_freshness,
        )
        max_age = evidence_max_age if evidence_max_age is not None else timedelta(days=365)
        freshness = run_stage(
            "scientific_evidence_freshness",
            lambda: assess_scientific_evidence_freshness(
                model, knowledge_graph, max_age=max_age, source_contents=source_contents
            ),
        )

    failed_stages = [stage["stage"] for stage in stages if stage["status"] == "failed"]
    has_model_findings = (
        validation["status"] != "consistent_for_supplied_values"
        or (diagnostics is not None and diagnostics["diagnostic_count"] > 0)
        or (constraint_analysis is not None and constraint_analysis["conflict_count"] > 0)
        or (provenance is not None and provenance["status"] != "all_references_verified")
        or (freshness is not None and freshness["status"] != "evidence_fresh_for_policy")
    )
    if failed_stages:
        status = "pipeline_failed"
    elif has_model_findings:
        status = "validation_findings"
    else:
        status = "validated_for_supplied_values"

    return {
        "model_id": validation["model_id"],
        "status": status,
        "pipeline_status": "failed" if failed_stages else "completed",
        "failed_stages": failed_stages,
        "stages": stages,
        "validation": validation,
        "constraint_analysis": constraint_analysis,
        "diagnostics": diagnostics,
        "provenance": provenance,
        "evidence_freshness": freshness,
        "summary": {
            "equation_and_constraint_records": validation["record_count"],
            "failed_record_ids": validation["failed_record_ids"],
            "constraint_conflicts": (
                constraint_analysis["conflict_count"] if constraint_analysis is not None else None
            ),
            "diagnostic_count": (
                diagnostics["diagnostic_count"] if diagnostics is not None else None
            ),
            "provenance_status": provenance["status"] if provenance is not None else "not_configured",
            "evidence_freshness_status": freshness["status"] if freshness is not None else "not_configured",
        },
        "physical_truth_determined": False,
        "symbolic_satisfiability_proven": False,
        "limitations": [
            "validation applies only to supplied variable values",
            "constraint conflict analysis is bounded to identical LHS expressions",
            "symbolic solving, inequalities, unit conversion and empirical validation are unsupported",
            "a completed pipeline does not establish physical truth",
        ],
    }
