"""Domain-independent, provenance-aware knowledge graph primitives for BRAHMA.

This module defines knowledge contracts only. Persistence, retrieval, inference,
and execution remain owned by their respective Runtime services.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from threading import RLock
from typing import Any
from uuid import uuid4


class SourceType(str, Enum):
    DOCUMENT = "document"
    DATASET = "dataset"
    EXPERIMENT = "experiment"
    API = "api"
    HUMAN = "human"
    RUNTIME = "runtime"


class TrustLevel(str, Enum):
    UNVERIFIED = "unverified"
    REVIEWED = "reviewed"
    VERIFIED = "verified"
    AUTHORITATIVE = "authoritative"


class EvidenceStance(str, Enum):
    SUPPORTS = "supports"
    REFUTES = "refutes"
    CONTEXT = "context"


def _aware_utc(value: datetime, field_name: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be a timezone-aware datetime.")


def _non_empty(value: str, field_name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string.")


@dataclass(frozen=True, slots=True)
class KnowledgeSource:
    """A traceable origin for a knowledge assertion."""

    source_id: str
    source_type: SourceType
    locator: str
    content_sha256: str
    trust_level: TrustLevel = TrustLevel.UNVERIFIED
    observed_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        _non_empty(self.source_id, "source_id")
        _non_empty(self.locator, "locator")
        if not isinstance(self.source_type, SourceType):
            object.__setattr__(self, "source_type", SourceType(self.source_type))
        if not isinstance(self.trust_level, TrustLevel):
            object.__setattr__(self, "trust_level", TrustLevel(self.trust_level))
        if not isinstance(self.content_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", self.content_sha256):
            raise ValueError("content_sha256 must be a lowercase SHA-256 hex digest.")
        _aware_utc(self.observed_at, "observed_at")


@dataclass(frozen=True, slots=True)
class KnowledgeNode:
    """A domain-scoped concept, entity, method, quantity, or observation."""

    node_id: str = field(default_factory=lambda: str(uuid4()))
    domain: str = "general"
    label: str = ""
    description: str = ""
    aliases: tuple[str, ...] = ()
    attributes: dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        _non_empty(self.node_id, "node_id")
        _non_empty(self.domain, "domain")
        _non_empty(self.label, "label")
        if not isinstance(self.description, str):
            raise TypeError("description must be a string.")
        if not isinstance(self.aliases, tuple) or any(not isinstance(x, str) or not x.strip() for x in self.aliases):
            raise ValueError("aliases must be a tuple of non-empty strings.")
        if not isinstance(self.attributes, dict):
            raise TypeError("attributes must be a dictionary.")
        try:
            import json
            json.dumps(self.attributes, allow_nan=False)
        except (TypeError, ValueError) as error:
            raise ValueError("attributes must contain JSON-compatible finite values.") from error
        _aware_utc(self.created_at, "created_at")


@dataclass(frozen=True, slots=True)
class KnowledgeRelation:
    """A directed, typed relationship between two knowledge nodes."""

    source_node_id: str
    predicate: str
    target_node_id: str
    relation_id: str = field(default_factory=lambda: str(uuid4()))
    attributes: dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        for name in ("source_node_id", "predicate", "target_node_id", "relation_id"):
            _non_empty(getattr(self, name), name)
        if not re.fullmatch(r"[a-z][a-z0-9_]*", self.predicate):
            raise ValueError("predicate must use lowercase snake_case.")
        if self.source_node_id == self.target_node_id:
            raise ValueError("Self-relations require an explicitly modelled predicate and are not supported.")
        if not isinstance(self.attributes, dict):
            raise TypeError("attributes must be a dictionary.")
        try:
            import json
            json.dumps(self.attributes, allow_nan=False)
        except (TypeError, ValueError) as error:
            raise ValueError("attributes must contain JSON-compatible finite values.") from error
        _aware_utc(self.created_at, "created_at")


@dataclass(frozen=True, slots=True)
class KnowledgeEvidence:
    """An auditable evidence assertion attached to a node or relation."""

    subject_id: str
    source: KnowledgeSource
    excerpt_sha256: str
    stance: EvidenceStance = EvidenceStance.SUPPORTS
    confidence: float = 1.0
    evidence_id: str = field(default_factory=lambda: str(uuid4()))
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        _non_empty(self.subject_id, "subject_id")
        _non_empty(self.evidence_id, "evidence_id")
        if not isinstance(self.source, KnowledgeSource):
            raise TypeError("source must be a KnowledgeSource.")
        if not isinstance(self.excerpt_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", self.excerpt_sha256):
            raise ValueError("excerpt_sha256 must be a lowercase SHA-256 hex digest.")
        if not isinstance(self.stance, EvidenceStance):
            object.__setattr__(self, "stance", EvidenceStance(self.stance))
        if isinstance(self.confidence, bool) or not isinstance(self.confidence, (int, float)) or not 0.0 <= self.confidence <= 1.0:
            raise ValueError("confidence must be between 0 and 1.")
        _aware_utc(self.created_at, "created_at")


class KnowledgeGraph:
    """Small in-memory graph validator; storage is intentionally pluggable."""

    def __init__(self) -> None:
        self._nodes: dict[str, KnowledgeNode] = {}
        self._relations: dict[str, KnowledgeRelation] = {}
        self._evidence: dict[str, KnowledgeEvidence] = {}
        self._lock = RLock()

    def add_node(self, node: KnowledgeNode) -> KnowledgeNode:
        if not isinstance(node, KnowledgeNode):
            raise TypeError("node must be a KnowledgeNode.")
        with self._lock:
            if node.node_id in self._nodes:
                if self._nodes[node.node_id] != node:
                    raise ValueError("A different node already uses this node_id.")
                return self._nodes[node.node_id]
            self._nodes[node.node_id] = node
            return node

    def add_relation(self, relation: KnowledgeRelation) -> KnowledgeRelation:
        if not isinstance(relation, KnowledgeRelation):
            raise TypeError("relation must be a KnowledgeRelation.")
        with self._lock:
            if relation.source_node_id not in self._nodes or relation.target_node_id not in self._nodes:
                raise ValueError("Both relation endpoints must exist before adding a relation.")
            if relation.relation_id in self._relations:
                if self._relations[relation.relation_id] != relation:
                    raise ValueError("A different relation already uses this relation_id.")
                return self._relations[relation.relation_id]
            self._relations[relation.relation_id] = relation
            return relation

    def add_evidence(self, evidence: KnowledgeEvidence) -> KnowledgeEvidence:
        if not isinstance(evidence, KnowledgeEvidence):
            raise TypeError("evidence must be a KnowledgeEvidence.")
        with self._lock:
            known_subject = evidence.subject_id in self._nodes or evidence.subject_id in self._relations
            if not known_subject:
                raise ValueError("Evidence subject must reference an existing node or relation.")
            if evidence.evidence_id in self._evidence:
                if self._evidence[evidence.evidence_id] != evidence:
                    raise ValueError("A different evidence item already uses this evidence_id.")
                return self._evidence[evidence.evidence_id]
            self._evidence[evidence.evidence_id] = evidence
            return evidence

    def get_node(self, node_id: str) -> KnowledgeNode | None:
        with self._lock:
            return self._nodes.get(node_id)

    def get_relations(self, node_id: str) -> tuple[KnowledgeRelation, ...]:
        with self._lock:
            return tuple(r for r in self._relations.values()
                         if r.source_node_id == node_id or r.target_node_id == node_id)

    def get_evidence(self, subject_id: str) -> tuple[KnowledgeEvidence, ...]:
        with self._lock:
            return tuple(e for e in self._evidence.values() if e.subject_id == subject_id)

    def evidence_report(self, subject_id: str) -> dict[str, Any]:
        """Aggregate evidence metadata without collapsing disagreement into a verdict.

        Counts each stance and returns deterministic source-linked evidence
        records. The report intentionally does not compute a truth score.
        """
        _non_empty(subject_id, "subject_id")
        with self._lock:
            if subject_id not in self._nodes and subject_id not in self._relations:
                raise ValueError("Evidence subject must reference an existing node or relation.")
            evidence = sorted(
                (item for item in self._evidence.values() if item.subject_id == subject_id),
                key=lambda item: item.evidence_id,
            )
            counts = {stance.value: 0 for stance in EvidenceStance}
            for item in evidence:
                counts[item.stance.value] += 1
            return {
                "subject_id": subject_id,
                "counts_by_stance": counts,
                "has_disagreement": counts[EvidenceStance.SUPPORTS.value] > 0
                    and counts[EvidenceStance.REFUTES.value] > 0,
                "items": [
                    {
                        "evidence_id": item.evidence_id,
                        "source_id": item.source.source_id,
                        "source_trust_level": item.source.trust_level.value,
                        "excerpt_sha256": item.excerpt_sha256,
                        "stance": item.stance.value,
                        "confidence": float(item.confidence),
                        "created_at": item.created_at.astimezone(timezone.utc).isoformat(),
                    }
                    for item in evidence
                ],
            }

    def summary(self) -> dict[str, int]:
        with self._lock:
            return {"nodes": len(self._nodes), "relations": len(self._relations),
                    "evidence": len(self._evidence)}
