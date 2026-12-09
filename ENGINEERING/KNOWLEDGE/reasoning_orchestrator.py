"""Orchestrate authorized evidence retrieval into a bounded reasoning candidate.

The orchestrator coordinates existing services. It owns no knowledge storage,
does not bypass SAEL, and does not perform autonomous inference.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from ENGINEERING.KNOWLEDGE.cross_domain_reasoning import build_cross_domain_candidate


class KnowledgeReasoningOrchestrator:
    """Compose authorized evidence and conflict analysis into one explainable result."""

    def __init__(self, *, knowledge_gateway: Any) -> None:
        if knowledge_gateway is None:
            raise TypeError("an authorized Knowledge Gateway is required")
        required = ("evidence_report", "analyze_evidence_conflicts")
        if any(not callable(getattr(knowledge_gateway, name, None)) for name in required):
            raise TypeError("gateway must expose evidence_report and analyze_evidence_conflicts")
        self.__gateway = knowledge_gateway

    def prepare_candidate(
        self,
        *,
        subject_id: str,
        principal_id: str,
        reasoning_id: str,
        premises: Sequence[Mapping[str, Any]],
        bridges: Sequence[Mapping[str, Any]],
        assumptions: Sequence[str] = (),
        limitations: Sequence[str] = (),
        uncertainty: str = "unknown",
    ) -> dict[str, Any]:
        """Retrieve source evidence under SAEL and validate caller-supplied bridges."""
        report = self.__gateway.evidence_report(subject_id, principal_id=principal_id)
        if not isinstance(report, Mapping) or report.get("subject_id") != subject_id:
            raise ValueError("evidence gateway returned a mismatched subject report")
        items = report.get("items")
        if not isinstance(items, (list, tuple)):
            raise ValueError("evidence report items must be a list or tuple")

        evidence_refs = []
        for item in items:
            if not isinstance(item, Mapping):
                raise ValueError("evidence report contains a malformed item")
            evidence_id, source_id = item.get("evidence_id"), item.get("source_id")
            if not isinstance(evidence_id, str) or not evidence_id.strip():
                raise ValueError("evidence report item is missing evidence_id")
            if not isinstance(source_id, str) or not source_id.strip():
                raise ValueError("evidence report item is missing source_id")
            evidence_refs.append({
                "evidence_id": evidence_id,
                "source_id": source_id,
                "stance": item.get("stance"),
                "source_trust_level": item.get("source_trust_level", item.get("trust_level", "unverified")),
            })

        conflict = self.__gateway.analyze_evidence_conflicts(
            subject_id, principal_id=principal_id
        )
        candidate = build_cross_domain_candidate(
            reasoning_id=reasoning_id,
            premises=premises,
            evidence_refs=evidence_refs,
            bridges=bridges,
            assumptions=assumptions,
            limitations=limitations,
            uncertainty=uncertainty,
        )
        candidate["subject_id"] = subject_id
        candidate["evidence_conflict_analysis"] = conflict
        candidate["orchestration_status"] = "prepared_not_executed"
        candidate["knowledge_storage_owned_by_orchestrator"] = False
        candidate["inference_performed"] = False
        return candidate
