"""Deny-by-default SAEL facade for the persistent BRAHMA Knowledge Graph.

The principal must originate from trusted Runtime bootstrap context. Agent task
payloads must never be allowed to choose or override principal identity.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable


@dataclass(frozen=True, slots=True)
class KnowledgeAccessAudit:
    principal_id: str
    action: str
    resource: str
    allowed: bool
    reason: str
    timestamp: datetime


import sqlite3
from pathlib import Path


class SQLiteKnowledgeAccessAuditStore:
    """Durable fail-closed audit sink for Runtime Knowledge access decisions."""

    def __init__(self, database: str | Path) -> None:
        self.database = str(database)
        with sqlite3.connect(self.database) as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS knowledge_access_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    principal_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    resource TEXT NOT NULL,
                    allowed INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    timestamp TEXT NOT NULL
                )
            """)

    def __call__(self, record: KnowledgeAccessAudit) -> None:
        if not isinstance(record, KnowledgeAccessAudit):
            raise TypeError("record must be KnowledgeAccessAudit")
        with sqlite3.connect(self.database) as connection:
            connection.execute("""
                INSERT INTO knowledge_access_audit
                (principal_id, action, resource, allowed, reason, timestamp)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (record.principal_id, record.action, record.resource,
                  int(record.allowed), record.reason, record.timestamp.isoformat()))

    def list_records(self, *, principal_id: str | None = None) -> list[KnowledgeAccessAudit]:
        query = "SELECT principal_id, action, resource, allowed, reason, timestamp FROM knowledge_access_audit"
        params: tuple[Any, ...] = ()
        if principal_id is not None:
            if not isinstance(principal_id, str) or not principal_id.strip():
                raise ValueError("principal_id must be non-empty")
            query += " WHERE principal_id=?"
            params = (principal_id,)
        query += " ORDER BY id"
        with sqlite3.connect(self.database) as connection:
            rows = connection.execute(query, params).fetchall()
        return [KnowledgeAccessAudit(
            principal_id=row[0], action=row[1], resource=row[2],
            allowed=bool(row[3]), reason=row[4],
            timestamp=datetime.fromisoformat(row[5]),
        ) for row in rows]


class AuthorizedKnowledgeGateway:
    """Expose a small policy-checked surface; never expose the backend handle."""

    def __init__(
        self, *, knowledge_graph: Any,
        authorizer: Callable[..., Any],
        audit_sink: Callable[[KnowledgeAccessAudit], None],
    ) -> None:
        if knowledge_graph is None:
            raise TypeError("A Knowledge Graph backend is required.")
        if not callable(authorizer):
            raise TypeError("A trusted SAEL authorizer is required.")
        if not callable(audit_sink):
            raise TypeError("A durable audit sink is required.")
        self.__graph = knowledge_graph
        self.__authorizer = authorizer
        self.__audit_sink = audit_sink

    def _authorize(self, principal_id: str, action: str, resource: str) -> bool:
        if not isinstance(principal_id, str) or not principal_id.strip():
            return False
        try:
            decision = self.__authorizer(
                principal_id=principal_id, action=action, resource=resource
            )
            allowed = getattr(decision, "allowed", decision) is True
            reason = getattr(
                decision, "reason",
                "explicit_allow" if allowed else "authorization_denied",
            )
        except Exception:
            allowed, reason = False, "authorization_exception"
        record = KnowledgeAccessAudit(
            principal_id=principal_id, action=action, resource=resource,
            allowed=allowed, reason=str(reason), timestamp=datetime.now(timezone.utc),
        )
        try:
            self.__audit_sink(record)
        except Exception:
            return False
        return allowed

    def _invoke(
        self, method: str, *, principal_id: str, action: str,
        resource: str, args: tuple[Any, ...], kwargs: dict[str, Any] | None = None,
    ) -> Any:
        if not self._authorize(principal_id, action, resource):
            raise PermissionError(f"SAEL denied {action} on {resource}")
        operation = getattr(self.__graph, method, None)
        if not callable(operation):
            raise TypeError(f"Knowledge Graph backend does not support {method}")
        return deepcopy(operation(*args, **(kwargs or {})))

    def get_concept(self, concept_id: str, *, principal_id: str) -> Any:
        return self._invoke(
            "get_concept", principal_id=principal_id, action="knowledge.read",
            resource=f"knowledge/concept/{concept_id}", args=(concept_id,),
        )

    def concepts_in_domain(self, domain: str, *, principal_id: str) -> Any:
        return self._invoke(
            "concepts_in_domain", principal_id=principal_id,
            action="knowledge.read", resource=f"knowledge/domain/{domain}",
            args=(domain,),
        )

    def relations_from(
        self, concept_id: str, predicate: str | None = None, *,
        principal_id: str,
    ) -> Any:
        args = (concept_id,) if predicate is None else (concept_id, predicate)
        return self._invoke(
            "relations_from", principal_id=principal_id,
            action="knowledge.read", resource=f"knowledge/concept/{concept_id}/relations",
            args=args,
        )

    def bounded_traversal(
        self, start_concept_id: str, *, principal_id: str,
        max_depth: int = 2, max_nodes: int = 100,
    ) -> Any:
        """Retrieve a bounded graph neighborhood after SAEL authorization."""
        return self._invoke(
            "bounded_traversal", principal_id=principal_id,
            action="knowledge.graph.traverse",
            resource=f"knowledge/concept/{start_concept_id}/neighborhood",
            args=(start_concept_id,),
            kwargs={"max_depth": max_depth, "max_nodes": max_nodes},
        )

    def evidence_context(
        self, start_concept_id: str, *, principal_id: str,
        max_depth: int = 2, max_nodes: int = 100,
    ) -> Any:
        """Retrieve bounded concepts and their evidence under one SAEL action."""
        return self._invoke(
            "evidence_context", principal_id=principal_id,
            action="knowledge.evidence_context.read",
            resource=f"knowledge/concept/{start_concept_id}/evidence-context",
            args=(start_concept_id,),
            kwargs={"max_depth": max_depth, "max_nodes": max_nodes},
        )

    def evidence_report(self, subject_id: str, *, principal_id: str) -> Any:
        return self._invoke(
            "evidence_report", principal_id=principal_id,
            action="knowledge.evidence.read", resource=f"knowledge/evidence/{subject_id}",
            args=(subject_id,),
        )

    def analyze_evidence_conflicts(self, subject_id: str, *, principal_id: str) -> Any:
        """Analyze source-linked evidence under a distinct SAEL permission."""
        from ENGINEERING.KNOWLEDGE.conflict_analysis import analyze_evidence_conflicts
        report = self._invoke(
            "evidence_report", principal_id=principal_id,
            action="knowledge.evidence.conflict_analyze",
            resource=f"knowledge/evidence/{subject_id}/conflicts",
            args=(subject_id,),
        )
        return analyze_evidence_conflicts(report)

    def add_source(self, source: Any, *, principal_id: str) -> Any:
        return self._invoke(
            "add_source", principal_id=principal_id, action="knowledge.source.write",
            resource=f"knowledge/source/{getattr(source, 'source_id', 'unknown')}",
            args=(source,),
        )

    def add_concept(self, concept: Any, *, principal_id: str) -> Any:
        return self._invoke(
            "add_concept", principal_id=principal_id, action="knowledge.concept.write",
            resource=f"knowledge/concept/{getattr(concept, 'concept_id', 'unknown')}",
            args=(concept,),
        )

    def add_relation(self, relation: Any, *, principal_id: str) -> Any:
        return self._invoke(
            "add_relation", principal_id=principal_id, action="knowledge.relation.write",
            resource=f"knowledge/relation/{getattr(relation, 'relation_id', 'unknown')}",
            args=(relation,),
        )

    def add_evidence(self, *, principal_id: str, **evidence: Any) -> Any:
        evidence_id = evidence.get("evidence_id", "unknown")
        return self._invoke(
            "add_evidence", principal_id=principal_id,
            action="knowledge.evidence.write", resource=f"knowledge/evidence/{evidence_id}",
            args=(), kwargs=evidence,
        )
