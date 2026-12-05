"""Policy-gated bridge from verified agent outcomes to the IMemory contract.

The injected adapter exposes store(content, metadata=...). Runtime bootstrap
must adapt its concrete IMemory implementation; no database is imported here.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
import json
import sqlite3
import hashlib
import hmac
from typing import Any, Callable, Protocol

from ENGINEERING.MEMORY.memory_classification import MemoryClassification


@dataclass(frozen=True, slots=True)
class VerifiedExecutionRecord:
    task_id: str
    agent_name: str
    output: Any
    verified: bool
    authorization_reference: str
    source_provenance: str
    classification: MemoryClassification = MemoryClassification.INTERNAL
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class MemoryWriteResult:
    stored: bool
    memory_reference: Any = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class MemoryWriteAuditRecord:
    principal_id: str
    task_id: str
    agent_name: str
    classification: str
    provenance_reference: str
    authorization_reference: str
    outcome: str
    reason: str
    timestamp: datetime
    idempotency_key: str = ""
    provenance_digest: str = ""


class SQLiteMemoryWriteAuditStore:
    """Append-only SQLite audit journal for verified Memory writes."""

    _OUTCOMES = {"pending", "stored", "denied", "failed", "reconciled_absent"}

    def __init__(self, database: str | Path = "memory_write_audit.db") -> None:
        self.database = str(database)
        with sqlite3.connect(self.database, timeout=10.0) as connection:
            connection.execute("PRAGMA busy_timeout = 10000")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS memory_write_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    principal_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    agent_name TEXT NOT NULL,
                    classification TEXT NOT NULL,
                    provenance_reference TEXT NOT NULL,
                    authorization_reference TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL DEFAULT '',
                    provenance_digest TEXT NOT NULL DEFAULT ''
                )
            """)
            columns = {row[1] for row in connection.execute("PRAGMA table_info(memory_write_audit)")}
            if "idempotency_key" not in columns:
                connection.execute("ALTER TABLE memory_write_audit ADD COLUMN idempotency_key TEXT NOT NULL DEFAULT ''")
            if "provenance_digest" not in columns:
                connection.execute("ALTER TABLE memory_write_audit ADD COLUMN provenance_digest TEXT NOT NULL DEFAULT ''")
            connection.commit()

    def __call__(self, record: MemoryWriteAuditRecord) -> None:
        if not isinstance(record, MemoryWriteAuditRecord):
            raise TypeError("record must be a MemoryWriteAuditRecord")
        if record.outcome not in self._OUTCOMES:
            raise ValueError("Unsupported verified Memory write audit outcome")
        with sqlite3.connect(self.database, timeout=10.0) as connection:
            connection.execute("PRAGMA busy_timeout = 10000")
            connection.execute("""
                INSERT INTO memory_write_audit (
                    principal_id, task_id, agent_name, classification,
                    provenance_reference, authorization_reference,
                    outcome, reason, timestamp, idempotency_key, provenance_digest
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                record.principal_id, record.task_id, record.agent_name,
                record.classification, record.provenance_reference,
                record.authorization_reference, record.outcome,
                record.reason, record.timestamp.isoformat(), record.idempotency_key, record.provenance_digest,
            ))
            connection.commit()

    def begin_intent(self, record: MemoryWriteAuditRecord) -> bool:
        """Atomically claim a task's write intent across SQLite connections/processes."""
        if not isinstance(record, MemoryWriteAuditRecord) or record.outcome != "pending":
            raise TypeError("begin_intent requires a pending MemoryWriteAuditRecord")
        if not record.task_id.strip():
            raise ValueError("task_id must be a non-empty string")
        with sqlite3.connect(self.database, timeout=10.0, isolation_level=None) as connection:
            connection.execute("PRAGMA busy_timeout = 10000")
            connection.execute("BEGIN IMMEDIATE")
            unresolved = connection.execute("""
                SELECT 1 FROM memory_write_audit
                WHERE task_id = ? AND outcome = 'pending'
                  AND id > COALESCE((
                      SELECT MAX(id) FROM memory_write_audit
                      WHERE task_id = ? AND outcome IN ('stored', 'denied', 'reconciled_absent')
                  ), 0)
                LIMIT 1
            """, (record.task_id, record.task_id)).fetchone()
            if unresolved is not None:
                connection.rollback()
                return False
            connection.execute("""
                INSERT INTO memory_write_audit (
                    principal_id, task_id, agent_name, classification,
                    provenance_reference, authorization_reference,
                    outcome, reason, timestamp, idempotency_key, provenance_digest
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                record.principal_id, record.task_id, record.agent_name,
                record.classification, record.provenance_reference,
                record.authorization_reference, record.outcome, record.reason,
                record.timestamp.isoformat(), record.idempotency_key, record.provenance_digest,
            ))
            connection.commit()
        return True

    def resolve_pending_atomically(self, task_id: str, resolver: Callable[[MemoryWriteAuditRecord], tuple[str, str]]) -> str:
        """Resolve a pending intent while excluding concurrent SQLite task claims."""
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("task_id must be a non-empty string")
        if not callable(resolver):
            raise TypeError("resolver must be callable")
        with sqlite3.connect(self.database, timeout=10.0, isolation_level=None) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA busy_timeout = 10000")
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("""
                SELECT principal_id, task_id, agent_name, classification,
                       provenance_reference, authorization_reference,
                       outcome, reason, timestamp, idempotency_key, provenance_digest
                FROM memory_write_audit
                WHERE task_id = ? AND outcome = 'pending'
                  AND id > COALESCE((
                      SELECT MAX(id) FROM memory_write_audit
                      WHERE task_id = ? AND outcome IN ('stored', 'denied', 'reconciled_absent')
                  ), 0)
                ORDER BY id DESC LIMIT 1
            """, (task_id, task_id)).fetchone()
            if row is None:
                connection.rollback()
                return "no_pending_intent"
            pending = MemoryWriteAuditRecord(
                principal_id=row["principal_id"], task_id=row["task_id"],
                agent_name=row["agent_name"], classification=row["classification"],
                provenance_reference=row["provenance_reference"],
                authorization_reference=row["authorization_reference"],
                outcome=row["outcome"], reason=row["reason"],
                timestamp=datetime.fromisoformat(row["timestamp"]),
                idempotency_key=row["idempotency_key"], provenance_digest=row["provenance_digest"],
            )
            outcome, reason = resolver(pending)
            if outcome == "manual_review_required":
                connection.rollback()
                return outcome
            if outcome not in {"stored", "reconciled_absent"}:
                connection.rollback()
                raise ValueError("Resolver returned unsupported terminal outcome")
            connection.execute("""
                INSERT INTO memory_write_audit (
                    principal_id, task_id, agent_name, classification,
                    provenance_reference, authorization_reference,
                    outcome, reason, timestamp, idempotency_key, provenance_digest
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                pending.principal_id, pending.task_id, pending.agent_name,
                pending.classification, pending.provenance_reference,
                pending.authorization_reference, outcome, reason,
                datetime.now(timezone.utc).isoformat(), pending.idempotency_key, pending.provenance_digest,
            ))
            connection.commit()
        return "stored_reconciled" if outcome == "stored" else "absent_retry_may_be_authorized"

    def has_unresolved_pending(self, task_id: str) -> bool:
        """Return whether a task has a pending intent without a later terminal outcome."""
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("task_id must be a non-empty string")
        with sqlite3.connect(self.database, timeout=10.0) as connection:
            row = connection.execute("""
                SELECT 1 FROM memory_write_audit
                WHERE task_id = ? AND outcome = 'pending'
                  AND id > COALESCE((
                      SELECT MAX(id) FROM memory_write_audit
                      WHERE task_id = ? AND outcome IN ('stored', 'denied', 'reconciled_absent')
                  ), 0)
                LIMIT 1
            """, (task_id, task_id)).fetchone()
        return row is not None

    def list_records(
        self, *, task_id: str | None = None,
        outcome: str | None = None, limit: int = 100,
    ) -> list[MemoryWriteAuditRecord]:
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 1000:
            raise ValueError("limit must be an integer between 1 and 1000")
        clauses: list[str] = []
        parameters: list[Any] = []
        for column, value in (("task_id", task_id), ("outcome", outcome)):
            if value is not None:
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"{column} must be a non-empty string")
                clauses.append(f"{column} = ?")
                parameters.append(value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with sqlite3.connect(self.database, timeout=10.0) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(f"""
                SELECT principal_id, task_id, agent_name, classification,
                       provenance_reference, authorization_reference,
                       outcome, reason, timestamp, idempotency_key, provenance_digest
                FROM memory_write_audit {where}
                ORDER BY id DESC LIMIT ?
            """, (*parameters, limit)).fetchall()
        return [MemoryWriteAuditRecord(
            principal_id=row["principal_id"], task_id=row["task_id"],
            agent_name=row["agent_name"], classification=row["classification"],
            provenance_reference=row["provenance_reference"],
            authorization_reference=row["authorization_reference"],
            outcome=row["outcome"], reason=row["reason"],
            timestamp=datetime.fromisoformat(row["timestamp"]),
            idempotency_key=row["idempotency_key"], provenance_digest=row["provenance_digest"],
        ) for row in rows]


class TrustedMemoryWriteReconciler:
    """Resolve one ambiguous task intent only against authoritative Memory storage."""

    def __init__(self, *, memory: Any, audit_store: SQLiteMemoryWriteAuditStore) -> None:
        if memory is None or not callable(getattr(memory, "remember_verified", None)) or not callable(getattr(memory, "get_long_term_by_dedupe_key", None)):
            raise TypeError("Native MemoryEngine with verified dedupe-key persistence and lookup is required.")
        if not isinstance(audit_store, SQLiteMemoryWriteAuditStore):
            raise TypeError("A trusted SQLiteMemoryWriteAuditStore is required.")
        self._memory = memory
        self._audit = audit_store

    def reconcile_task(self, task_id: str) -> str:
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("task_id must be a non-empty string")

        def verify(pending: MemoryWriteAuditRecord) -> tuple[str, str]:
            if not pending.idempotency_key or not pending.provenance_digest:
                return "manual_review_required", "missing_integrity_binding"
            expected_digest = hashlib.sha256(json.dumps({
                "task_id": pending.task_id,
                "agent_name": pending.agent_name,
                "classification": pending.classification,
                "source_provenance": pending.provenance_reference.strip(),
                "authorization_reference": pending.authorization_reference.strip(),
            }, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
            if not hmac.compare_digest(pending.provenance_digest, expected_digest):
                return "manual_review_required", "audit_provenance_digest_mismatch"
            memory_record = self._memory.get_long_term_by_dedupe_key(pending.idempotency_key)
            if memory_record is None:
                return "reconciled_absent", "authoritative_memory_lookup_absent"
            metadata = getattr(memory_record, "metadata", None)
            expected = {
                "task_id": pending.task_id,
                "agent_name": pending.agent_name,
                "classification": pending.classification,
                "authorization_reference": pending.authorization_reference,
                "source_provenance": pending.provenance_reference,
                "provenance_integrity_sha256": pending.provenance_digest,
            }
            if not isinstance(metadata, dict) or any(metadata.get(key) != value for key, value in expected.items()):
                return "manual_review_required", "authoritative_memory_metadata_mismatch"
            return "stored", "reconciled_authoritative_memory_match"

        return self._audit.resolve_pending_atomically(task_id, verify)


class IMemoryWriter(Protocol):
    def store(self, content: Any, *, metadata: dict[str, Any]) -> Any:
        ...


class VerifiedMemoryGateway:
    """Only explicitly verified and authorized execution records may be stored."""

    def __init__(
        self, *, memory: IMemoryWriter, write_authorizer: Callable[..., Any],
        write_audit_sink: Callable[[MemoryWriteAuditRecord], None] | None = None,
        principal_id: str = "runtime:unbound",
    ) -> None:
        if memory is None or not (callable(getattr(memory, "remember_verified", None)) or callable(getattr(memory, "store", None))):
            raise TypeError("A BRAHMA MemoryEngine or IMemory-compatible store adapter is required.")
        if not callable(write_authorizer):
            raise TypeError("A trusted memory write authorizer is required.")
        self._memory = memory
        self._write_authorizer = write_authorizer
        self._write_audit_sink = write_audit_sink
        self._principal_id = principal_id

    @staticmethod
    def _provenance_digest(record: VerifiedExecutionRecord) -> str:
        """Bind source provenance and authorization identity with canonical SHA-256."""
        payload = {
            "task_id": record.task_id,
            "agent_name": record.agent_name,
            "classification": record.classification.value,
            "source_provenance": record.source_provenance.strip(),
            "authorization_reference": record.authorization_reference.strip(),
        }
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _idempotency_key(record: VerifiedExecutionRecord) -> str:
        content = record.output if isinstance(record.output, str) else json.dumps(
            record.output, ensure_ascii=False, sort_keys=True, default=str
        )
        payload = json.dumps({
            "task_id": record.task_id,
            "agent_name": record.agent_name,
            "source": "verified-agent-execution",
            "content": content.strip(),
            "classification": record.classification.value,
        }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _audit(self, record: VerifiedExecutionRecord, outcome: str, reason: str) -> bool:
        if self._write_audit_sink is None:
            return False
        try:
            self._write_audit_sink(MemoryWriteAuditRecord(
                principal_id=self._principal_id,
                task_id=record.task_id,
                agent_name=record.agent_name,
                classification=getattr(record.classification, 'value', str(record.classification)),
                provenance_reference=record.source_provenance or 'missing',
                authorization_reference=record.authorization_reference or 'missing',
                outcome=outcome,
                reason=reason,
                timestamp=datetime.now(timezone.utc),
                idempotency_key=self._idempotency_key(record),
                provenance_digest=self._provenance_digest(record),
            ))
            return True
        except Exception:
            return False

    def store_verified(self, record: VerifiedExecutionRecord) -> MemoryWriteResult:
        if self._write_audit_sink is None:
            return MemoryWriteResult(False, reason="Durable Memory write audit is unavailable.")
        if not isinstance(record.task_id, str) or not record.task_id.strip() or not isinstance(record.agent_name, str) or not record.agent_name.strip():
            return MemoryWriteResult(False, reason="Task and agent identity are required.")
        if record.verified is not True:
            self._audit(record, "denied", "unverified_output")
            return MemoryWriteResult(False, reason="Unverified execution output cannot enter trusted memory.")
        if not isinstance(record.authorization_reference, str) or not record.authorization_reference.strip():
            self._audit(record, "denied", "missing_authorization_reference")
            return MemoryWriteResult(False, reason="Authorization reference is required.")
        if not isinstance(record.source_provenance, str) or not record.source_provenance.strip():
            self._audit(record, "denied", "missing_source_provenance")
            return MemoryWriteResult(False, reason="Source provenance is required.")
        if not isinstance(record.classification, MemoryClassification):
            self._audit(record, "denied", "invalid_classification")
            return MemoryWriteResult(False, reason="A valid memory classification is required.")

        try:
            decision = self._write_authorizer(
                action="memory.write",
                resource=f"memory/{record.classification.value.lower()}/{record.task_id}",
                task_id=record.task_id,
                agent_name=record.agent_name,
                classification=record.classification.value,
            )
        except Exception:
            self._audit(record, "denied", "authorization_exception")
            return MemoryWriteResult(False, reason="SAEL authorization failed; memory write denied.")
        if getattr(decision, "allowed", decision) is not True:
            self._audit(record, "denied", "authorization_denied")
            return MemoryWriteResult(False, reason="SAEL denied memory write.")

        # Claim and persist the intent atomically when the durable store supports it.
        # BEGIN IMMEDIATE serializes competing writers across processes/connections.
        begin_intent = getattr(self._write_audit_sink, "begin_intent", None)
        if callable(begin_intent):
            try:
                claimed = begin_intent(MemoryWriteAuditRecord(
                    principal_id=self._principal_id,
                    task_id=record.task_id,
                    agent_name=record.agent_name,
                    classification=record.classification.value,
                    provenance_reference=record.source_provenance,
                    authorization_reference=record.authorization_reference,
                    outcome="pending",
                    reason="authorized_write_intent",
                    timestamp=datetime.now(timezone.utc),
                    idempotency_key=self._idempotency_key(record),
                    provenance_digest=self._provenance_digest(record),
                ))
            except Exception:
                claimed = False
            if not claimed:
                return MemoryWriteResult(False, reason="An earlier write may be active or unresolved; atomic intent acquisition failed or reconciliation is required.")
        else:
            # Compatibility path for non-SQLite audit adapters. This is not a
            # cross-process lock; production Runtime uses SQLite begin_intent.
            has_pending = getattr(self._write_audit_sink, "has_unresolved_pending", None)
            if callable(has_pending):
                try:
                    if has_pending(record.task_id):
                        return MemoryWriteResult(False, reason="An earlier write has unresolved audit state; reconciliation required before retry.")
                except Exception:
                    return MemoryWriteResult(False, reason="Could not verify prior write-audit state; Memory write not started.")
            if not self._audit(record, "pending", "authorized_write_intent"):
                return MemoryWriteResult(False, reason="Could not persist write-audit intent; Memory write not started.")

        metadata = dict(record.metadata)
        metadata.update({
            "task_id": record.task_id,
            "agent_name": record.agent_name,
            "trust_level": "VERIFIED",
            "classification": record.classification.value,
            "authorization_reference": record.authorization_reference,
            "source_provenance": record.source_provenance,
            "provenance_integrity_sha256": self._provenance_digest(record),
        })
        try:
            if callable(getattr(self._memory, "remember_verified", None)):
                content = record.output if isinstance(record.output, str) else json.dumps(
                    record.output, ensure_ascii=False, sort_keys=True, default=str
                )
                reference = self._memory.remember_verified(
                    content, metadata=metadata,
                    source="verified-agent-execution",
                    classification=record.classification,
                    dedupe_key=self._idempotency_key(record),
                )
            else:
                reference = self._memory.store(record.output, metadata=metadata)
        except Exception:
            self._audit(record, "failed", "memory_adapter_failed")
            return MemoryWriteResult(False, reason="Memory adapter failed to store the record.")

        if not self._audit(record, "stored", "memory_persisted"):
            # The pending record remains durable for reconciliation. Never retry blindly.
            return MemoryWriteResult(
                False, memory_reference=reference,
                reason="Memory may be persisted, but terminal audit failed; reconciliation required.",
            )
        return MemoryWriteResult(True, memory_reference=reference)
