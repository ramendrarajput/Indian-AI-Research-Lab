"""Deterministic, non-probabilistic assessment of retrieved BRAHMA evidence.

This module classifies the shape of an evidence report. It does not decide
whether a claim is true, combine confidence values, or perform inference.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Mapping


_ALLOWED_STANCES = {"supports", "refutes", "context"}


def assess_evidence_report(report: Mapping[str, Any]) -> dict[str, Any]:
    """Return an explainable evidence-coverage assessment for one subject."""
    if not isinstance(report, Mapping):
        raise TypeError("report must be a mapping")
    subject_id = report.get("subject_id")
    items = report.get("items")
    if not isinstance(subject_id, str) or not subject_id.strip():
        raise ValueError("report subject_id must be a non-empty string")
    if not isinstance(items, (list, tuple)):
        raise ValueError("report items must be a list or tuple")

    counts = Counter({stance: 0 for stance in _ALLOWED_STANCES})
    source_ids: set[str] = set()
    trust_levels: set[str] = set()
    for item in items:
        if not isinstance(item, Mapping):
            raise ValueError("each evidence item must be a mapping")
        stance = item.get("stance")
        if stance not in _ALLOWED_STANCES:
            raise ValueError("evidence item has an unsupported stance")
        source_id = item.get("source_id")
        if not isinstance(source_id, str) or not source_id.strip():
            raise ValueError("each evidence item must identify its source")
        counts[stance] += 1
        source_ids.add(source_id)
        trust = item.get("trust_level", item.get("source_trust_level"))
        if isinstance(trust, str) and trust.strip():
            trust_levels.add(trust)

    if counts["supports"] and counts["refutes"]:
        state = "disputed"
    elif counts["supports"]:
        state = "supporting_evidence_only"
    elif counts["refutes"]:
        state = "refuting_evidence_only"
    elif counts["context"]:
        state = "context_only"
    else:
        state = "insufficient_evidence"

    limitations = []
    if not items:
        limitations.append("no_evidence_records")
    if len(source_ids) < 2 and items:
        limitations.append("limited_source_diversity")
    if not trust_levels or trust_levels <= {"unverified"}:
        limitations.append("source_trust_not_established")
    if state == "disputed":
        limitations.append("supporting_and_refuting_evidence_coexist")
    if counts["context"] and not (counts["supports"] or counts["refutes"]):
        limitations.append("context_does_not_establish_claim_direction")

    return {
        "subject_id": subject_id,
        "evidence_state": state,
        "counts_by_stance": dict(counts),
        "distinct_source_count": len(source_ids),
        "source_trust_levels": sorted(trust_levels),
        "limitations": limitations,
        "truth_determined": False,
        "inference_performed": False,
    }
