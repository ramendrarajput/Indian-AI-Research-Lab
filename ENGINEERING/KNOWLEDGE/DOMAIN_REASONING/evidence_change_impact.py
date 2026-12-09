"""Compare evidence freshness snapshots and identify scientific records needing review.

This module reports change impact; it does not mutate prior snapshots or decide
whether a scientific claim is true.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from typing import Any


def assess_evidence_change_impact(
    previous: Mapping[str, Any],
    current: Mapping[str, Any],
) -> dict[str, Any]:
    """Compare two freshness reports and list records affected by evidence changes.

    Snapshots are treated as immutable inputs. References are matched by
    (record_id, evidence_id, source_id). Changes to freshness state, source hash
    verification state, findings, additions, or removals require revalidation.
    """
    if not isinstance(previous, Mapping) or not isinstance(current, Mapping):
        raise TypeError("previous and current reports must be mappings")
    for label, report in (("previous", previous), ("current", current)):
        if not isinstance(report.get("references"), list):
            raise ValueError(f"{label} report must contain a references list")

    def indexed(report: Mapping[str, Any], label: str) -> dict[tuple[str, str, str], dict]:
        result: dict[tuple[str, str, str], dict] = {}
        for row in report["references"]:
            if not isinstance(row, Mapping):
                raise ValueError(f"{label} reference rows must be mappings")
            values = (row.get("record_id"), row.get("evidence_id"), row.get("source_id"))
            if any(not isinstance(value, str) or not value.strip() for value in values):
                raise ValueError(f"{label} references require record_id, evidence_id, source_id")
            key = tuple(value.strip() for value in values)
            if key in result:
                raise ValueError(f"{label} report contains duplicate reference: {key}")
            result[key] = dict(row)
        return result

    old = indexed(previous, "previous")
    new = indexed(current, "current")
    changes: list[dict[str, Any]] = []
    affected: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for key in sorted(set(old) | set(new)):
        before, after = old.get(key), new.get(key)
        if before is None:
            change = {"change": "reference_added", "previous": None, "current": after}
        elif after is None:
            change = {"change": "reference_removed", "previous": before, "current": None}
        else:
            fields = ("source_content_hash", "freshness_status", "content_hash_status", "findings")
            changed_fields = [field for field in fields if before.get(field) != after.get(field)]
            if not changed_fields:
                continue
            change = {
                "change": "reference_state_changed",
                "changed_fields": changed_fields,
                "previous": before,
                "current": after,
            }
        record_id = key[0]
        change["record_id"] = record_id
        change["evidence_id"] = key[1]
        change["source_id"] = key[2]
        changes.append(change)
        affected[record_id].append(change)

    records = [
        {"record_id": record_id, "revalidation_required": True, "changes": entries}
        for record_id, entries in sorted(affected.items())
    ]
    return {
        "model_id": current.get("model_id", previous.get("model_id")),
        "previous_evaluated_at": previous.get("policy", {}).get("evaluated_at"),
        "current_evaluated_at": current.get("policy", {}).get("evaluated_at"),
        "status": "revalidation_required" if records else "no_evidence_change_detected",
        "revalidation_required": bool(records),
        "affected_record_ids": [item["record_id"] for item in records],
        "change_count": len(changes),
        "records": records,
        "prior_snapshot_preserved": True,
        "scientific_claims_proven": False,
    }
