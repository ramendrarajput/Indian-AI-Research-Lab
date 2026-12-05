"""Runtime-facing policy boundary for public BRAHMA Memory operations.

Untrusted agents should receive this facade, never MemoryEngine,
LongTermMemory, or SQLiteMemoryStorage instances.
"""
from __future__ import annotations

from typing import Any, Callable

from ENGINEERING.AGENTS.ORCHESTRATION.authorized_memory_gateway import (
    AuthorizedMemoryGateway,
    MemoryReadAuditRecord,
)
from ENGINEERING.AGENTS.ORCHESTRATION.verified_memory_gateway import (
    VerifiedExecutionRecord,
    VerifiedMemoryGateway,
    HMACProvenanceKeyring,
)
from ENGINEERING.MEMORY.memory_engine import MemoryEngine


class MemoryAccessFacade:
    """Narrow capability facade exposing only policy-gated Memory operations."""

    __slots__ = ("__memory", "__reader", "__writer", "__principal_id", "__mutation_authorizer", "__mutation_audit")

    def __init__(
        self,
        *,
        memory: MemoryEngine,
        principal_id: str,
        read_authorizer: Callable[..., Any],
        write_authorizer: Callable[..., Any],
        audit_sink: Callable[[MemoryReadAuditRecord], None],
        mutation_authorizer: Callable[..., Any] | None = None,
        mutation_audit: Callable[..., Any] | None = None,
        write_audit_sink: Callable[..., Any] | None = None,
        provenance_keyring: HMACProvenanceKeyring | None = None,
    ) -> None:
        if memory is None:
            raise TypeError("A Runtime-owned MemoryEngine is required.")
        if not isinstance(principal_id, str) or not principal_id.strip():
            raise ValueError("A trusted Runtime principal ID is required.")
        if not callable(read_authorizer):
            raise TypeError("A Memory read authorizer is required.")
        if not callable(write_authorizer):
            raise TypeError("A Memory write authorizer is required.")
        if not callable(audit_sink):
            raise TypeError("A durable Memory read audit sink is required.")
        if not callable(mutation_authorizer):
            raise TypeError("A Memory mutation authorizer is required.")
        if not callable(mutation_audit):
            raise TypeError("A durable Memory mutation audit sink is required.")
        self.__memory = memory
        self.__principal_id = principal_id
        self.__mutation_authorizer = mutation_authorizer
        self.__mutation_audit = mutation_audit
        self.__reader = AuthorizedMemoryGateway(
            memory=memory,
            read_authorizer=read_authorizer,
            audit_sink=audit_sink,
        )
        if not isinstance(provenance_keyring, HMACProvenanceKeyring):
            raise TypeError("A trusted provenance HMAC keyring is required for Memory writes.")
        self.__writer = VerifiedMemoryGateway(
            memory=memory,
            write_authorizer=write_authorizer,
            write_audit_sink=write_audit_sink,
            principal_id=principal_id,
            provenance_keyring=provenance_keyring,
        )

    def retrieve(self, query: str):
        """Return only per-record SAEL-authorized and audited Memory results."""
        return self.__reader.retrieve(query, principal_id=self.__principal_id)

    def store_verified(self, record: VerifiedExecutionRecord):
        """Persist only verified, provenance-bearing, SAEL-authorized outcomes."""
        return self.__writer.store_verified(record)

    def update(self, record: Any) -> Any:
        """Update an existing record after SAEL authorization and audit."""
        from datetime import datetime, timezone
        from ENGINEERING.AGENTS.ORCHESTRATION.authorized_memory_gateway import (
            MemoryMutationAuditRecord,
        )

        uid = getattr(record, "uid", None)
        if not isinstance(uid, str) or not uid.strip():
            raise ValueError("A valid Memory UID is required.")
        from ENGINEERING.MEMORY.memory_classification import MemoryClassification
        from ENGINEERING.MEMORY.memory_record import MemoryRecord
        if not isinstance(record, MemoryRecord):
            raise TypeError("record must be a MemoryRecord")
        existing = self.__memory.get_long_term_by_uid(uid)
        if existing is None:
            return None
        existing_classification = MemoryClassification(existing.classification)
        requested_classification = getattr(record, "classification", None)
        if requested_classification is None:
            raise ValueError("A classified Memory record is required.")
        classification = MemoryClassification(requested_classification)
        if classification is not existing_classification:
            raise PermissionError("Memory classification cannot be changed through update.")
        if not isinstance(record.metadata, dict):
            raise TypeError("Memory metadata must be a dictionary.")
        if record.metadata.get("classification") not in (None, classification.value):
            raise PermissionError("Metadata cannot override the Memory classification.")
        resource = f"memory/{classification.value.lower()}/{uid}"
        action = "memory.update"

        def audit(outcome: str, reason: str) -> None:
            self.__mutation_audit(MemoryMutationAuditRecord(
                principal_id=self.__principal_id,
                memory_uid=uid,
                action=action,
                resource=resource,
                outcome=outcome,
                reason=reason,
                timestamp=datetime.now(timezone.utc),
            ))

        try:
            decision = self.__mutation_authorizer(
                action=action, resource=resource,
                principal_id=self.__principal_id, memory_uid=uid,
                classification=classification.value,
            )
        except Exception:
            audit("denied", "authorization_exception")
            raise PermissionError("Memory update authorization failed closed.")
        if getattr(decision, "allowed", decision) is not True:
            audit("denied", getattr(decision, "reason", "authorization_denied"))
            raise PermissionError("Memory update denied.")
        # Persisted audit intent before mutation; failure prevents the operation.
        audit("pending", "authorized_mutation")
        # Keep first-class classification authoritative in both field and metadata.
        from dataclasses import replace
        safe_metadata = dict(record.metadata)
        safe_metadata["classification"] = classification.value
        safe_record = replace(record, metadata=safe_metadata, classification=classification)
        try:
            updated = self.__memory.update_memory(safe_record)
        except Exception:
            audit("failed", "storage_update_failed")
            raise
        if updated is None:
            audit("not_found", "memory_uid_not_found")
            return None
        audit("success", "memory_updated")
        return updated

    def delete(self, uid: str) -> bool:
        """Delete a record after SAEL authorization and durable audit."""
        from datetime import datetime, timezone
        from ENGINEERING.AGENTS.ORCHESTRATION.authorized_memory_gateway import (
            MemoryMutationAuditRecord,
        )
        from ENGINEERING.MEMORY.memory_classification import MemoryClassification

        if not isinstance(uid, str) or not uid.strip():
            raise ValueError("A valid Memory UID is required.")
        record = self.__memory.get_long_term_by_uid(uid)
        if record is None:
            return False
        classification = MemoryClassification(record.classification)
        resource = f"memory/{classification.value.lower()}/{uid}"
        action = "memory.delete"

        def audit(outcome: str, reason: str) -> None:
            self.__mutation_audit(MemoryMutationAuditRecord(
                principal_id=self.__principal_id,
                memory_uid=uid,
                action=action,
                resource=resource,
                outcome=outcome,
                reason=reason,
                timestamp=datetime.now(timezone.utc),
            ))

        try:
            decision = self.__mutation_authorizer(
                action=action, resource=resource,
                principal_id=self.__principal_id, memory_uid=uid,
                classification=classification.value,
            )
        except Exception:
            audit("denied", "authorization_exception")
            raise PermissionError("Memory delete authorization failed closed.")
        if getattr(decision, "allowed", decision) is not True:
            audit("denied", getattr(decision, "reason", "authorization_denied"))
            raise PermissionError("Memory delete denied.")
        audit("pending", "authorized_mutation")
        try:
            deleted = self.__memory.delete_memory(uid)
        except Exception:
            audit("failed", "storage_delete_failed")
            raise
        audit("success" if deleted else "not_found",
              "memory_deleted" if deleted else "memory_uid_not_found")
        return deleted

    def summary(self) -> dict[str, int | str]:
        """Expose aggregate counts only; never return raw Memory records."""
        return self.__memory.summary()
