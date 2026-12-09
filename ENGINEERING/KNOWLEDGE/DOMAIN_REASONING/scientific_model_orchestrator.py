"""Coordinated validation pipeline for bounded scientific models."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import uuid4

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
    validation_history: Any | None = None, history_event_id: str | None = None,
) -> dict[str, Any]:
    """Run validation and optionally persist its report as an immutable event.

    History persistence is opt-in. When configured, a persistence failure
    changes the pipeline to failed: callers must not treat an unrecorded run
    as a successfully completed auditable validation.
    """
    if not isinstance(model, Mapping):
        raise TypeError("model must be a mapping")
    if validation_history is not None and not callable(
        getattr(validation_history, "append_report", None)
    ):
        raise TypeError("validation_history must provide append_report(report, event_id=...)")
    if history_event_id is not None and (
        not isinstance(history_event_id, str) or not history_event_id.strip()
    ):
        raise ValueError("history_event_id must be a non-empty string")

    stages: list[dict[str, Any]] = []

    def persist(report: dict[str, Any]) -> dict[str, Any]:
        if validation_history is None:
            return report
        event_id = history_event_id or str(uuid4())
        try:
            event = validation_history.append_report(report, event_id=event_id)
        except Exception as exc:
            stages.append({
                "stage": "scientific_validation_history",
                "status": "failed",
                "error_type": type(exc).__name__,
                "error": str(exc),
            })
            report["status"] = "pipeline_failed"
            report["pipeline_status"] = "failed"
            report["failed_stages"] = list(report.get("failed_stages", [])) + [
                "scientific_validation_history"
            ]
            report["history_persistence"] = {"status": "failed", "event_id": event_id}
            report["stages"] = list(report.get("stages", [])) + [{
                "stage": "scientific_validation_history",
                "status": "failed",
                "error_type": type(exc).__name__,
                "error": str(exc),
            }]
            return report
        stages.append({"stage": "scientific_validation_history", "status": "completed"})
        report["history_persistence"] = {
            "status": "persisted",
            "event_id": event["event_id"],
            "report_sha256": event["report_sha256"],
            "event_hash": event["event_hash"],
        }
        report["stages"] = list(report.get("stages", [])) + [{
            "stage": "scientific_validation_history", "status": "completed"
        }]
        return report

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

    validation = run_stage(
        "scientific_model_validation", lambda: validate_scientific_model(model)
    )
    if validation is None:
        report = {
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
        return persist(report)

    constraint_analysis = run_stage(
        "constraint_conflict_analysis",
        lambda: analyze_constraint_conflicts(
            model.get("constraints", ()), model.get("variables", {})
        ),
    )
    diagnostics = run_stage(
        "scientific_model_diagnostics", lambda: diagnose_scientific_model(model)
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

    report = {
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
    return persist(report)
