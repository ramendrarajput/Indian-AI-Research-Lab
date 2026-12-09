"""Bounded dependency resolution and impact planning for scientific models.

This module plans revalidation only. It does not execute models, enqueue background
jobs, mutate the Knowledge Graph, or grant execution authority.
"""
from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from typing import Any


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value.strip()


def resolve_scientific_model_dependencies(
    models: Mapping[str, Mapping[str, Any]], *,
    changed_evidence_refs: Sequence[Mapping[str, Any]],
    max_models: int = 500,
) -> dict[str, Any]:
    """Resolve directly and transitively impacted models in deterministic order.

    Model records declare direct evidence dependencies in provenance entries
    (evidence_refs: evidence_id/source_id) and model dependencies in
    depends_on_models. Reverse dependency edges are built from that registry.
    A direct evidence impact has priority 0; each downstream dependency hop adds
    one. Cycles are bounded by a visited set and reported rather than recursed.
    """
    if not isinstance(models, Mapping):
        raise TypeError("models must be a mapping of model_id to model mappings")
    if isinstance(max_models, bool) or not isinstance(max_models, int) or not 1 <= max_models <= 5000:
        raise ValueError("max_models must be an integer between 1 and 5000")

    normalized: dict[str, Mapping[str, Any]] = {}
    for raw_id, model in models.items():
        model_id = _text(raw_id, "model registry key")
        if not isinstance(model, Mapping):
            raise TypeError(f"model {model_id} must be a mapping")
        declared_id = model.get("model_id", model_id)
        if declared_id != model_id:
            raise ValueError(f"model registry key does not match model_id: {model_id}")
        if model_id in normalized:
            raise ValueError(f"duplicate model_id: {model_id}")
        normalized[model_id] = model

    changed: set[tuple[str, str]] = set()
    for item in changed_evidence_refs:
        if not isinstance(item, Mapping):
            raise TypeError("changed evidence references must be mappings")
        changed.add((_text(item.get("evidence_id"), "evidence_id"),
                     _text(item.get("source_id"), "source_id")))

    reverse: dict[str, set[str]] = {model_id: set() for model_id in normalized}
    direct: dict[str, list[dict[str, str]]] = {}
    for model_id, model in normalized.items():
        dependencies = model.get("depends_on_models", ())
        if not isinstance(dependencies, (list, tuple)):
            raise ValueError(f"{model_id}.depends_on_models must be a list or tuple")
        for dependency in dependencies:
            dependency_id = _text(dependency, f"{model_id}.depends_on_models entry")
            if dependency_id not in normalized:
                raise ValueError(f"{model_id} depends on unknown model: {dependency_id}")
            reverse[dependency_id].add(model_id)

        provenance = model.get("provenance", ())
        if not isinstance(provenance, (list, tuple)):
            raise ValueError(f"{model_id}.provenance must be a list or tuple")
        matched: list[dict[str, str]] = []
        for record in provenance:
            if not isinstance(record, Mapping):
                raise TypeError(f"{model_id}.provenance entries must be mappings")
            refs = record.get("evidence_refs", ())
            if not isinstance(refs, (list, tuple)):
                raise ValueError(f"{model_id}.provenance evidence_refs must be a list")
            for ref in refs:
                if not isinstance(ref, Mapping):
                    raise TypeError("evidence_refs entries must be mappings")
                pair = (_text(ref.get("evidence_id"), "evidence_id"),
                        _text(ref.get("source_id"), "source_id"))
                if pair in changed:
                    matched.append({
                        "record_id": _text(record.get("record_id"), "record_id"),
                        "evidence_id": pair[0], "source_id": pair[1],
                    })
        if matched:
            direct[model_id] = sorted(
                matched, key=lambda x: (x["record_id"], x["evidence_id"], x["source_id"])
            )

    priorities: dict[str, int] = {}
    causes: dict[str, set[str]] = {}
    queue: deque[tuple[str, int, str]] = deque()
    visited_pairs: set[tuple[str, str]] = set()
    for model_id in sorted(direct):
        priorities[model_id] = 0
        causes[model_id] = {model_id}
        queue.append((model_id, 0, model_id))
        visited_pairs.add((model_id, model_id))

    cycle_edges: list[dict[str, str]] = []
    while queue:
        source, depth, root = queue.popleft()
        for dependent in sorted(reverse[source]):
            next_depth = depth + 1
            if dependent == root:
                cycle_edges.append({"from_model_id": source, "to_model_id": dependent})
                continue
            priorities[dependent] = min(priorities.get(dependent, next_depth), next_depth)
            causes.setdefault(dependent, set()).add(root)
            pair = (dependent, root)
            if pair in visited_pairs:
                continue
            visited_pairs.add(pair)
            queue.append((dependent, next_depth, root))
            if len(priorities) > max_models:
                raise ValueError("impact exceeds max_models safety bound")

    plan = []
    for model_id in sorted(priorities, key=lambda key: (priorities[key], key)):
        plan.append({
            "model_id": model_id,
            "priority": priorities[model_id],
            "impact_type": "direct_evidence" if priorities[model_id] == 0 else "transitive_dependency",
            "direct_evidence_matches": direct.get(model_id, []),
            "impacted_by_model_ids": sorted(causes[model_id]),
            "revalidation_required": True,
            "execution_authorized": False,
        })
    return {
        "status": "impact_found" if plan else "no_affected_models",
        "changed_evidence_refs": [
            {"evidence_id": evidence_id, "source_id": source_id}
            for evidence_id, source_id in sorted(changed)
        ],
        "affected_model_ids": [item["model_id"] for item in plan],
        "revalidation_plan": plan,
        "cycle_edges": sorted(cycle_edges, key=lambda x: (x["from_model_id"], x["to_model_id"])),
        "execution_started": False,
        "requires_separate_sael_execution_authorization": True,
        "limitations": [
            "dependency registry is caller-supplied and must be refreshed from trusted model storage",
            "evidence matching uses exact evidence_id and source_id pairs",
            "transitive propagation follows declared depends_on_models edges only",
            "priority is dependency distance, not scientific severity",
            "this function plans work but does not execute or schedule it",
        ],
    }
