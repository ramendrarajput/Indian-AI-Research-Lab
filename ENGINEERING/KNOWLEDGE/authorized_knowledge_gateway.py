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

    def evidence_report(self, subject_id: str, *, principal_id: str) -> Any:
        return self._invoke(
            "evidence_report", principal_id=principal_id,
            action="knowledge.evidence.read", resource=f"knowledge/evidence/{subject_id}",
            args=(subject_id,),
        )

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
