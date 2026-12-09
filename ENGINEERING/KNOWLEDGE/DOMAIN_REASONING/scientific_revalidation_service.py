"""End-to-end trusted Runtime adapter for scientific revalidation jobs."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any
from uuid import uuid4

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_model_orchestrator import (
    orchestrate_scientific_model_validation,
)


class ScientificRevalidationService:
    """Resolve a queued model ID, validate it, and persist its report via SAEL.

    model_loader and Knowledge Graph are trusted deployment dependencies. Queue
    payloads never carry executable code or arbitrary model definitions.
    """

    def __init__(
        self, *, model_loader: Callable[[str], Mapping[str, Any]],
        validation_history: Any, knowledge_graph: Any | None = None,
        evidence_max_age: Any = None,
        source_contents_loader: Callable[[str], Mapping[str, Any]] | None = None,
    ) -> None:
        if not callable(model_loader):
            raise TypeError("model_loader must be a trusted callable")
        if not callable(getattr(validation_history, "append_report", None)):
            raise TypeError("validation_history must be the authorized history gateway")
        if source_contents_loader is not None and not callable(source_contents_loader):
            raise TypeError("source_contents_loader must be callable")
        self.model_loader = model_loader
        self.validation_history = validation_history
        self.knowledge_graph = knowledge_graph
        self.evidence_max_age = evidence_max_age
        self.source_contents_loader = source_contents_loader

    def __call__(self, plan: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(plan, dict):
            raise TypeError("revalidation plan must be a dictionary")
        model_id = plan.get("model_id")
        if not isinstance(model_id, str) or not model_id.strip():
            raise ValueError("revalidation plan requires a model_id")
        if plan.get("execution_authorized") is not False:
            raise PermissionError("queued plan must not carry execution authority")

        model = self.model_loader(model_id)
        if not isinstance(model, Mapping):
            raise TypeError("trusted model_loader must return a model mapping")
        if model.get("model_id") != model_id:
            raise ValueError("loaded model identity does not match queued model_id")

        source_contents = (
            self.source_contents_loader(model_id)
            if self.source_contents_loader is not None else None
        )
        report = orchestrate_scientific_model_validation(
            model,
            knowledge_graph=self.knowledge_graph,
            evidence_max_age=self.evidence_max_age,
            source_contents=source_contents,
            validation_history=self.validation_history,
            history_event_id="revalidation-" + str(uuid4()),
        )
        persistence = report.get("history_persistence", {})
        if persistence.get("status") != "persisted":
            failed = report.get("stages", [])
            failed = [
                {"stage": item.get("stage"), "error_type": item.get("error_type"),
                 "error": item.get("error")}
                for item in failed if item.get("status") == "failed"
            ]
            raise RuntimeError(
                "scientific validation report was not durably persisted; "
                f"pipeline_status={report.get('pipeline_status')!r}; "
                f"failed_stages={failed!r}"
            )
        if report.get("pipeline_status") != "completed":
            raise RuntimeError(
                "scientific validation pipeline did not complete; "
                f"stages={report.get('stages', [])!r}"
            )
        return {
            "model_id": model_id,
            "validation_status": report["status"],
            "pipeline_status": report["pipeline_status"],
            "history_event_id": persistence["event_id"],
            "report_sha256": persistence["report_sha256"],
            "history_event_hash": persistence["event_hash"],
            "physical_truth_determined": False,
        }
