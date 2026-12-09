"""Explainable classification of evidence conflicts for BRAHMA claims.

This module identifies disagreement patterns and metadata limitations. It does
not adjudicate truth, rank sources, or resolve conflicting claims.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Mapping

from ENGINEERING.KNOWLEDGE.evidence_assessment import assess_evidence_report


def analyze_evidence_conflicts(report: Mapping[str, Any]) -> dict[str, Any]:
    """Classify support/refute coexistence and source-metadata patterns."""
    assessment = assess_evidence_report(report)
    by_source: dict[str, dict[str, int]] = defaultdict(
        lambda: {"supports": 0, "refutes": 0, "context": 0}
    )
    for item in report["items"]:
        by_source[item["source_id"]][item["stance"]] += 1

    source_conflicts = sorted(
        source_id for source_id, counts in by_source.items()
        if counts["supports"] and counts["refutes"]
    )
    trust_levels = assessment["source_trust_levels"]
    if assessment["evidence_state"] == "disputed":
        conflict_type = (
            "within_source_disagreement" if source_conflicts
            else "cross_source_disagreement"
        )
    elif assessment["evidence_state"] == "supporting_evidence_only":
        conflict_type = "no_refuting_evidence_observed"
    elif assessment["evidence_state"] == "refuting_evidence_only":
        conflict_type = "no_supporting_evidence_observed"
    elif assessment["evidence_state"] == "context_only":
        conflict_type = "context_without_direction"
    else:
        conflict_type = "insufficient_evidence"

    metadata_flags = []
    if assessment["distinct_source_count"] < 2 and report["items"]:
        metadata_flags.append("limited_source_diversity")
    if not trust_levels or set(trust_levels) <= {"unverified"}:
        metadata_flags.append("source_trust_not_established")
    elif len(trust_levels) > 1:
        metadata_flags.append("mixed_source_trust_labels")

    return {
        "subject_id": assessment["subject_id"],
        "conflict_type": conflict_type,
        "evidence_state": assessment["evidence_state"],
        "counts_by_stance": assessment["counts_by_stance"],
        "distinct_source_count": assessment["distinct_source_count"],
        "source_trust_levels": trust_levels,
        "sources_with_internal_disagreement": source_conflicts,
        "metadata_flags": sorted(set(metadata_flags)),
        "conflict_resolved": False,
        "truth_determined": False,
        "inference_performed": False,
    }
