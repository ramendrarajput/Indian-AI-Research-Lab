"""Evidence-change-triggered, explicitly invoked scientific revalidation."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.evidence_change_impact import (
    assess_evidence_change_impact,
)
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_model_orchestrator import (
    orchestrate_scientific_model_validation,
)


def revalidate_after_evidence_change(
    model: Mapping[str, Any], *,
    previous_freshness_report: Mapping[str, Any],
    current_freshness_report: Mapping[str, Any],
    validation_history: Any,
    new_event_id: str,
    previous_validation_event_id: str | None = None,
    knowledge_graph: Any | None = None,
    evidence_max_age: Any = None,
    source_contents: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare snapshots and explicitly revalidate the model if evidence changed.

    The caller is responsible for obtaining the authorized history facade and
    for invoking this function only after its own execution authorization.
    This function never schedules agents or executes automatically on evidence
    mutation. A no-change result creates no new validation event.
    """
    if not isinstance(model, Mapping):
        raise TypeError("model must be a mapping")
    model_id = model.get("model_id")
    if not isinstance(model_id, str) or not model_id.strip():
        raise ValueError("model.model_id must be a non-empty string")
    if previous_freshness_report.get("model_id") != model_id:
        raise ValueError("previous freshness report model_id does not match model")
    if current_freshness_report.get("model_id") != model_id:
        raise ValueError("current freshness report model_id does not match model")
    if not isinstance(new_event_id, str) or not new_event_id.strip():
        raise ValueError("new_event_id must be a non-empty string")
    if validation_history is None or not callable(
        getattr(validation_history, "append_report", None)
    ):
        raise TypeError("validation_history must expose authorized append_report()")

    impact = assess_evidence_change_impact(
        previous_freshness_report, current_freshness_report
    )
    if not impact["revalidation_required"]:
        return {
            "status": "no_revalidation_required",
            "model_id": model_id,
            "evidence_change_impact": impact,
            "previous_validation_event_id": previous_validation_event_id,
            "new_validation_event_id": None,
            "revalidation_executed": False,
            "history_persisted": False,
            "limitations": [
                "only supplied freshness snapshots were compared",
                "no scientific claim truth is established by absence of evidence changes",
            ],
        }

    report = orchestrate_scientific_model_validation(
        model,
        knowledge_graph=knowledge_graph,
        evidence_max_age=evidence_max_age,
        source_contents=source_contents,
    )
    report["evidence_change_revalidation"] = {
        "trigger": "explicit_evidence_snapshot_comparison",
        "previous_validation_event_id": previous_validation_event_id,
        "evidence_change_impact": impact,
        "automatic_execution": False,
    }
    report["validation_lineage"] = {
        "previous_validation_event_id": previous_validation_event_id,
        "new_validation_event_id": new_event_id,
    }
    try:
        event = validation_history.append_report(report, event_id=new_event_id)
    except Exception as exc:
        return {
            "status": "revalidation_persistence_failed",
            "model_id": model_id,
            "evidence_change_impact": impact,
            "previous_validation_event_id": previous_validation_event_id,
            "new_validation_event_id": new_event_id,
            "revalidation_executed": True,
            "history_persisted": False,
            "validation_report": report,
            "error_type": type(exc).__name__,
            "error": str(exc),
            "limitations": [
                "validation ran but its report could not be durably recorded",
                "callers must not treat this run as successfully audited",
            ],
        }
    return {
        "status": "revalidation_completed" if report.get("pipeline_status") == "completed"
                  else "revalidation_pipeline_failed",
        "model_id": model_id,
        "evidence_change_impact": impact,
        "previous_validation_event_id": previous_validation_event_id,
        "new_validation_event_id": event["event_id"],
        "report_sha256": event["report_sha256"],
        "event_hash": event["event_hash"],
        "revalidation_executed": True,
        "history_persisted": True,
        "validation_report": report,
        "physical_truth_determined": False,
    }
