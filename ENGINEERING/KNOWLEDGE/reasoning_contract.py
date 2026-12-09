"""Structured, evidence-referenced contract for BRAHMA reasoning outputs.

This module validates provenance and uncertainty metadata. It does not generate
conclusions, prove claims, or perform cross-domain inference.
"""
from __future__ import annotations

from typing import Any, Mapping


_UNCERTAINTY = {"low", "moderate", "high", "unknown"}


def validate_reasoning_result(result: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a proposed reasoning record and return a normalized copy.

    Each conclusion must cite at least one premise and one evidence reference.
    Assumptions and limitations are explicit fields. The validator never
    interprets confidence as truth probability.
    """
    if not isinstance(result, Mapping):
        raise TypeError("result must be a mapping")

    reasoning_id = result.get("reasoning_id")
    conclusions = result.get("conclusions")
    premises = result.get("premises")
    evidence_refs = result.get("evidence_refs")
    assumptions = result.get("assumptions")
    limitations = result.get("limitations")
    uncertainty = result.get("uncertainty")

    if not isinstance(reasoning_id, str) or not reasoning_id.strip():
        raise ValueError("reasoning_id must be a non-empty string")
    if not isinstance(premises, (list, tuple)) or not premises:
        raise ValueError("at least one premise is required")
    if not isinstance(evidence_refs, (list, tuple)) or not evidence_refs:
        raise ValueError("at least one evidence reference is required")
    if not isinstance(conclusions, (list, tuple)) or not conclusions:
        raise ValueError("at least one conclusion is required")
    if not isinstance(assumptions, (list, tuple)):
        raise ValueError("assumptions must be a list or tuple")
    if not isinstance(limitations, (list, tuple)):
        raise ValueError("limitations must be a list or tuple")
    if uncertainty not in _UNCERTAINTY:
        raise ValueError("uncertainty must be low, moderate, high, or unknown")

    premise_ids = set()
    for premise in premises:
        if not isinstance(premise, Mapping):
            raise ValueError("each premise must be a mapping")
        premise_id = premise.get("premise_id")
        domain = premise.get("domain")
        if not isinstance(premise_id, str) or not premise_id.strip():
            raise ValueError("each premise requires a premise_id")
        if not isinstance(domain, str) or not domain.strip():
            raise ValueError("each premise requires a domain")
        if premise_id in premise_ids:
            raise ValueError("premise_id values must be unique")
        premise_ids.add(premise_id)

    evidence_ids = set()
    for evidence in evidence_refs:
        if not isinstance(evidence, Mapping):
            raise ValueError("each evidence reference must be a mapping")
        evidence_id = evidence.get("evidence_id")
        source_id = evidence.get("source_id")
        if not isinstance(evidence_id, str) or not evidence_id.strip():
            raise ValueError("each evidence reference requires evidence_id")
        if not isinstance(source_id, str) or not source_id.strip():
            raise ValueError("each evidence reference requires source_id")
        if evidence_id in evidence_ids:
            raise ValueError("evidence_id values must be unique")
        evidence_ids.add(evidence_id)

    normalized_conclusions = []
    for conclusion in conclusions:
        if not isinstance(conclusion, Mapping):
            raise ValueError("each conclusion must be a mapping")
        conclusion_id = conclusion.get("conclusion_id")
        statement = conclusion.get("statement")
        premise_refs = conclusion.get("premise_refs")
        cited_evidence = conclusion.get("evidence_refs")
        if not isinstance(conclusion_id, str) or not conclusion_id.strip():
            raise ValueError("each conclusion requires conclusion_id")
        if not isinstance(statement, str) or not statement.strip():
            raise ValueError("each conclusion requires a statement")
        if not isinstance(premise_refs, (list, tuple)) or not premise_refs:
            raise ValueError("each conclusion must cite at least one premise")
        if not isinstance(cited_evidence, (list, tuple)) or not cited_evidence:
            raise ValueError("each conclusion must cite at least one evidence reference")
        if not set(premise_refs) <= premise_ids:
            raise ValueError("conclusion references an unknown premise")
        if not set(cited_evidence) <= evidence_ids:
            raise ValueError("conclusion references unknown evidence")
        normalized_conclusions.append({
            "conclusion_id": conclusion_id,
            "statement": statement.strip(),
            "premise_refs": list(premise_refs),
            "evidence_refs": list(cited_evidence),
        })

    return {
        "reasoning_id": reasoning_id.strip(),
        "premises": [dict(item) for item in premises],
        "evidence_refs": [dict(item) for item in evidence_refs],
        "conclusions": normalized_conclusions,
        "assumptions": [str(item) for item in assumptions],
        "limitations": [str(item) for item in limitations],
        "uncertainty": uncertainty,
        "cross_domain": len({item["domain"] for item in premises}) > 1,
        "validated": True,
        "truth_determined": False,
        "inference_performed": False,
    }
