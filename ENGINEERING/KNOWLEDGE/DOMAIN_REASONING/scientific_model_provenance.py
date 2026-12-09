"""Bind scientific model records to source-backed Knowledge Graph evidence.

This module verifies reference identity and evidence coverage only. It does not
verify source truth, scientific validity, or causal relevance.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ENGINEERING.KNOWLEDGE.evidence_assessment import assess_evidence_report


def bind_scientific_model_provenance(
    model: Mapping[str, Any], knowledge_graph: Any
) -> dict[str, Any]:
    """Verify model-record provenance references against Knowledge Graph evidence.

    model['provenance'] is a list of mappings with record_id, subject_id and
    evidence_refs. Each evidence ref contains evidence_id and source_id.
    subject_id must be an existing Knowledge Graph concept or relation because
    the graph's evidence API attaches evidence to those stable subjects.
    """
    if not isinstance(model, Mapping):
        raise TypeError("model must be a mapping")
    if not callable(getattr(knowledge_graph, "evidence_report", None)):
        raise TypeError("knowledge_graph must expose evidence_report(subject_id)")
    provenance = model.get("provenance", ())
    if not isinstance(provenance, (list, tuple)):
        raise ValueError("provenance must be a list or tuple")

    record_ids: set[str] = set()
    for record in list(model.get("equations", ())) + list(model.get("constraints", ())):
        if not isinstance(record, Mapping):
            raise ValueError("model records must be mappings")
        identifier = record.get("equation_id", record.get("constraint_id"))
        if isinstance(identifier, str) and identifier.strip():
            record_ids.add(identifier.strip())

    seen_records: set[str] = set()
    results: list[dict[str, Any]] = []
    for item in provenance:
        if not isinstance(item, Mapping):
            raise ValueError("each provenance entry must be a mapping")
        record_id = item.get("record_id")
        subject_id = item.get("subject_id")
        refs = item.get("evidence_refs")
        if not isinstance(record_id, str) or not record_id.strip():
            raise ValueError("provenance record_id must be non-empty")
        record_id = record_id.strip()
        if record_id not in record_ids:
            raise ValueError(f"provenance references unknown model record: {record_id}")
        if record_id in seen_records:
            raise ValueError(f"duplicate provenance for model record: {record_id}")
        seen_records.add(record_id)
        if not isinstance(subject_id, str) or not subject_id.strip():
            raise ValueError(f"{record_id}.subject_id must be non-empty")
        if not isinstance(refs, (list, tuple)) or not refs:
            raise ValueError(f"{record_id} requires at least one evidence reference")

        report = knowledge_graph.evidence_report(subject_id.strip())
        indexed = {
            (entry.get("evidence_id"), entry.get("source_id")): entry
            for entry in report.get("items", [])
        }
        verified: list[dict[str, str]] = []
        unresolved: list[dict[str, str]] = []
        for ref in refs:
            if not isinstance(ref, Mapping):
                raise ValueError("each evidence reference must be a mapping")
            evidence_id = ref.get("evidence_id")
            source_id = ref.get("source_id")
            if not isinstance(evidence_id, str) or not evidence_id.strip():
                raise ValueError("evidence reference requires evidence_id")
            if not isinstance(source_id, str) or not source_id.strip():
                raise ValueError("evidence reference requires source_id")
            key = (evidence_id.strip(), source_id.strip())
            if key in indexed:
                verified.append({"evidence_id": key[0], "source_id": key[1]})
            else:
                unresolved.append({"evidence_id": key[0], "source_id": key[1]})

        assessment = assess_evidence_report(report)
        results.append({
            "record_id": record_id,
            "knowledge_subject_id": subject_id.strip(),
            "status": "verified_references" if not unresolved else "unresolved_references",
            "verified_evidence_refs": verified,
            "unresolved_evidence_refs": unresolved,
            "evidence_assessment": assessment,
            "source_linked_evidence_count": len(report.get("items", [])),
            "has_disagreement": bool(report.get("has_disagreement")),
        })

    missing_records = sorted(record_ids - seen_records)
    unresolved_records = [
        result["record_id"] for result in results
        if result["status"] != "verified_references"
    ]
    disputed_records = [
        result["record_id"] for result in results
        if result["evidence_assessment"]["evidence_state"] == "disputed"
    ]
    status = (
        "provenance_findings"
        if missing_records or unresolved_records or disputed_records
        else "all_references_verified"
    )
    return {
        "model_id": model.get("model_id"),
        "status": status,
        "record_count": len(record_ids),
        "bound_record_count": len(results),
        "missing_provenance_record_ids": missing_records,
        "unresolved_reference_record_ids": sorted(unresolved_records),
        "disputed_evidence_record_ids": sorted(disputed_records),
        "records": results,
        "source_truth_verified": False,
        "scientific_claims_proven": False,
        "limitations": [
            "reference verification confirms evidence ID and source ID linkage only",
            "source trust labels are descriptive metadata, not proof of reliability",
            "disputed evidence is surfaced and never automatically adjudicated",
            "evidence relevance and scientific truth require separate review",
        ],
    }
