"""Assess freshness and optional content-hash integrity of model evidence sources.

Freshness is a policy signal, not a measure of source quality or truth.
"""
from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any


def assess_scientific_evidence_freshness(
    model: Mapping[str, Any],
    knowledge_graph: Any,
    *,
    now: datetime | None = None,
    max_age: timedelta = timedelta(days=365),
    source_contents: Mapping[str, str | bytes] | None = None,
) -> dict[str, Any]:
    """Assess each declared provenance source for age and available hash checks.

    The Knowledge Graph stores source content hashes, not source bytes. A
    source hash can only be verified against actual bytes when the caller
    supplies source_contents[source_id]. Excerpt hashes are reported as
    recorded metadata; excerpts are not stored here and cannot be re-hashed.
    """
    if not isinstance(model, Mapping):
        raise TypeError("model must be a mapping")
    if not callable(getattr(knowledge_graph, "get_source", None)) or not callable(
        getattr(knowledge_graph, "evidence_report", None)
    ):
        raise TypeError("knowledge_graph must expose get_source and evidence_report")
    if now is None:
        now = datetime.now(timezone.utc)
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise ValueError("now must be a timezone-aware datetime")
    if not isinstance(max_age, timedelta) or max_age.total_seconds() <= 0:
        raise ValueError("max_age must be a positive timedelta")
    if source_contents is not None and not isinstance(source_contents, Mapping):
        raise TypeError("source_contents must be a mapping or None")

    now = now.astimezone(timezone.utc)
    provenance = model.get("provenance", ())
    if not isinstance(provenance, (list, tuple)):
        raise ValueError("provenance must be a list or tuple")

    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for binding in provenance:
        if not isinstance(binding, Mapping):
            raise ValueError("each provenance entry must be a mapping")
        record_id = binding.get("record_id")
        subject_id = binding.get("subject_id")
        refs = binding.get("evidence_refs")
        if not isinstance(record_id, str) or not record_id.strip():
            raise ValueError("provenance record_id must be non-empty")
        if not isinstance(subject_id, str) or not subject_id.strip():
            raise ValueError("provenance subject_id must be non-empty")
        if not isinstance(refs, (list, tuple)) or not refs:
            raise ValueError("each provenance entry requires evidence_refs")

        report = knowledge_graph.evidence_report(subject_id.strip())
        indexed = {
            (item.get("evidence_id"), item.get("source_id")): item
            for item in report.get("items", [])
        }
        for ref in refs:
            if not isinstance(ref, Mapping):
                raise ValueError("each evidence reference must be a mapping")
            evidence_id, source_id = ref.get("evidence_id"), ref.get("source_id")
            if not isinstance(evidence_id, str) or not evidence_id.strip():
                raise ValueError("evidence_id must be non-empty")
            if not isinstance(source_id, str) or not source_id.strip():
                raise ValueError("source_id must be non-empty")
            evidence_id, source_id = evidence_id.strip(), source_id.strip()
            key = (evidence_id, source_id)
            if key in seen:
                continue
            seen.add(key)
            evidence = indexed.get(key)
            source = knowledge_graph.get_source(source_id)
            findings: list[str] = []
            age_seconds = None
            observed_at = None
            hash_status = "not_checked"
            if evidence is None:
                findings.append("evidence_reference_unresolved")
            if source is None:
                findings.append("source_not_found")
            else:
                try:
                    observed = datetime.fromisoformat(source["observed_at"])
                    if observed.tzinfo is None:
                        raise ValueError("naive timestamp")
                    observed = observed.astimezone(timezone.utc)
                    observed_at = observed.isoformat()
                    age = now - observed
                    age_seconds = age.total_seconds()
                    if age.total_seconds() < 0:
                        findings.append("source_timestamp_in_future")
                    elif age > max_age:
                        findings.append("source_stale")
                except (KeyError, TypeError, ValueError):
                    findings.append("invalid_source_timestamp")

                digest = source.get("content_hash")
                if not isinstance(digest, str) or len(digest) != 64:
                    findings.append("invalid_source_content_hash")
                    hash_status = "invalid_recorded_hash"
                else:
                    try:
                        int(digest, 16)
                    except ValueError:
                        findings.append("invalid_source_content_hash")
                        hash_status = "invalid_recorded_hash"
                    else:
                        if source_contents is not None and source_id in source_contents:
                            content = source_contents[source_id]
                            if isinstance(content, str):
                                content = content.encode("utf-8")
                            if not isinstance(content, bytes):
                                raise TypeError("source content must be str or bytes")
                            actual = hashlib.sha256(content).hexdigest()
                            hash_status = "verified" if actual == digest.lower() else "mismatch"
                            if hash_status == "mismatch":
                                findings.append("source_content_hash_mismatch")
                        else:
                            hash_status = "recorded_only"

            rows.append({
                "record_id": record_id.strip(),
                "evidence_id": evidence_id,
                "source_id": source_id,
                "source_content_hash": source.get("content_hash") if source is not None else None,
                "observed_at": observed_at,
                "age_seconds": age_seconds,
                "max_age_seconds": max_age.total_seconds(),
                "freshness_status": (
                    "stale" if "source_stale" in findings else
                    "invalid" if any(x in findings for x in (
                        "source_not_found", "source_timestamp_in_future",
                        "invalid_source_timestamp", "invalid_source_content_hash",
                        "source_content_hash_mismatch", "evidence_reference_unresolved",
                    )) else "fresh"
                ),
                "content_hash_status": hash_status,
                "excerpt_hash_verified": False,
                "findings": findings,
            })

    stale = [r for r in rows if r["freshness_status"] == "stale"]
    invalid = [r for r in rows if r["freshness_status"] == "invalid"]
    return {
        "model_id": model.get("model_id"),
        "status": "evidence_integrity_findings" if stale or invalid else "evidence_fresh_for_policy",
        "policy": {"max_age_seconds": max_age.total_seconds(), "evaluated_at": now.isoformat()},
        "reference_count": len(rows),
        "stale_reference_count": len(stale),
        "invalid_reference_count": len(invalid),
        "references": rows,
        "source_truth_verified": False,
        "excerpt_content_verified": False,
        "limitations": [
            "observed_at measures when the source was recorded, not when the source itself was published",
            "source content hashes are verified only when source bytes are supplied",
            "excerpt hashes cannot be checked because excerpt bytes are not stored by this interface",
            "freshness policy does not establish source reliability, relevance, or scientific truth",
        ],
    }
