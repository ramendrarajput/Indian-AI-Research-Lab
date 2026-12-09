"""Deterministic adapter for explicitly supplied cross-domain bridges.

The adapter only assembles caller-provided, evidence-referenced bridge claims.
It does not discover relations, infer facts, or decide truth.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from ENGINEERING.KNOWLEDGE.reasoning_contract import validate_reasoning_result


def build_cross_domain_candidate(
    *,
    reasoning_id: str,
    premises: Sequence[Mapping[str, Any]],
    evidence_refs: Sequence[Mapping[str, Any]],
    bridges: Sequence[Mapping[str, Any]],
    assumptions: Sequence[str] = (),
    limitations: Sequence[str] = (),
    uncertainty: str = "unknown",
) -> dict[str, Any]:
    """Assemble explicitly supplied bridges into a validated reasoning record."""
    if not isinstance(bridges, (list, tuple)) or not bridges:
        raise ValueError("at least one explicit bridge is required")

    premise_domains = {
        item.get("domain") for item in premises if isinstance(item, Mapping)
    }
    if len(premise_domains) < 2:
        raise ValueError("cross-domain candidate requires premises from at least two domains")

    conclusions = []
    seen_bridge_ids = set()
    for bridge in bridges:
        if not isinstance(bridge, Mapping):
            raise ValueError("each bridge must be a mapping")
        bridge_id = bridge.get("bridge_id")
        statement = bridge.get("statement")
        premise_refs = bridge.get("premise_refs")
        cited_evidence = bridge.get("evidence_refs")
        if not isinstance(bridge_id, str) or not bridge_id.strip():
            raise ValueError("each bridge requires bridge_id")
        if bridge_id in seen_bridge_ids:
            raise ValueError("bridge_id values must be unique")
        seen_bridge_ids.add(bridge_id)
        if not isinstance(statement, str) or not statement.strip():
            raise ValueError("each bridge requires a statement")
        if not isinstance(premise_refs, (list, tuple)) or len(premise_refs) < 2:
            raise ValueError("each bridge must connect at least two premises")
        if not isinstance(cited_evidence, (list, tuple)) or not cited_evidence:
            raise ValueError("each bridge requires evidence references")
        conclusions.append({
            "conclusion_id": bridge_id,
            "statement": statement,
            "premise_refs": list(premise_refs),
            "evidence_refs": list(cited_evidence),
        })

    candidate = {
        "reasoning_id": reasoning_id,
        "premises": [dict(item) for item in premises],
        "evidence_refs": [dict(item) for item in evidence_refs],
        "conclusions": conclusions,
        "assumptions": list(assumptions),
        "limitations": list(limitations) + [
            "bridges_are_explicitly_supplied_not_discovered",
            "no_cross_domain_inference_performed",
        ],
        "uncertainty": uncertainty,
    }
    validated = validate_reasoning_result(candidate)
    validated["candidate_type"] = "explicit_cross_domain_bridge"
    validated["bridge_discovery_performed"] = False
    validated["inference_performed"] = False
    return validated
