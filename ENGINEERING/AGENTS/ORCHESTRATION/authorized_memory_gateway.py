"""Deny-by-default, per-record SAEL gate for BRAHMA memory retrieval.

The caller must supply principal identity from a trusted Runtime bootstrap,
never from agent-generated task input. Backend results remain inside this
gateway until each record has independently passed authorization.
"""
from __future__ import annotations

from dataclasses import dataclass
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from typing import Any, Callable

from ENGINEERING.MEMORY.memory_classification import MemoryClassification


@dataclass(frozen=True, slots=True)
class MemoryReadAuditRecord:
    principal_id: str
    memory_uid: str | None
    action: str
    resource: str
    allowed: bool
    reason: str
    timestamp: datetime


@dataclass(frozen=True, slots=True)
class MemoryReadResult:
    records: tuple[Any, ...]
    denied_count: int = 0


class SQLiteMemoryReadAuditStore:
    """Durable SQLite sink for memory-read authorization decisions."""

    def __init__(self, database: str | Path = "memory_read_audit.db") -> None:
        self.database = str(database)
        with sqlite3.connect(self.database) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS memory_read_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    principal_id TEXT NOT NULL,
                    memory_uid TEXT,
                    action TEXT NOT NULL,
                    resource TEXT NOT NULL,
                    allowed INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    timestamp TEXT NOT NULL
                )
                """
            )
            connection.commit()

    def __call__(self, record: MemoryReadAuditRecord) -> None:
        if not isinstance(record, MemoryReadAuditRecord):
            raise TypeError("record must be a MemoryReadAuditRecord")
        with sqlite3.connect(self.database) as connection:
            connection.execute(
                """
                INSERT INTO memory_read_audit (
                    principal_id, memory_uid, action, resource,
                    allowed, reason, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.principal_id, record.memory_uid, record.action,
                    record.resource, int(record.allowed), record.reason,
                    record.timestamp.isoformat(),
                ),
            )
            connection.commit()

    def list_records(
        self,
        *,
        principal_id: str | None = None,
        allowed: bool | None = None,
        limit: int = 100,
    ) -> list[MemoryReadAuditRecord]:
        """Read audit history with bounded, parameterized filters."""
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 1000:
            raise ValueError("limit must be an integer between 1 and 1000")
        if principal_id is not None and (
            not isinstance(principal_id, str) or not principal_id.strip()
        ):
            raise ValueError("principal_id must be a non-empty string when provided")
        if allowed is not None and not isinstance(allowed, bool):
            raise TypeError("allowed must be bool or None")

        clauses: list[str] = []
        parameters: list[Any] = []
        if principal_id is not None:
            clauses.append("principal_id = ?")
            parameters.append(principal_id)
        if allowed is not None:
            clauses.append("allowed = ?")
            parameters.append(int(allowed))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with sqlite3.connect(self.database) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                f"""
                SELECT principal_id, memory_uid, action, resource,
                       allowed, reason, timestamp
                FROM memory_read_audit
                {where}
                ORDER BY id DESC
                LIMIT ?
                """,
                (*parameters, limit),
            ).fetchall()
        return [
            MemoryReadAuditRecord(
                principal_id=row["principal_id"],
                memory_uid=row["memory_uid"],
                action=row["action"],
                resource=row["resource"],
                allowed=bool(row["allowed"]),
                reason=row["reason"],
                timestamp=datetime.fromisoformat(row["timestamp"]),
            )
            for row in rows
        ]



@dataclass(frozen=True, slots=True)
class MemoryMutationAuditRecord:
    principal_id: str
    memory_uid: str
    action: str
    resource: str
    outcome: str
    reason: str
    timestamp: datetime


class SQLiteMemoryMutationAuditStore:
    """Durable append-only intent/outcome journal for Memory mutations."""

    def __init__(self, database: str | Path = "memory_mutation_audit.db") -> None:
        self.database = str(database)
        with sqlite3.connect(self.database, timeout=10.0) as connection:
            connection.execute("PRAGMA busy_timeout = 10000")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS memory_mutation_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    principal_id TEXT NOT NULL,
                    memory_uid TEXT NOT NULL,
                    action TEXT NOT NULL,
                    resource TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    timestamp TEXT NOT NULL
                )
                """
            )
            connection.commit()

    def __call__(self, record: MemoryMutationAuditRecord) -> None:
        if not isinstance(record, MemoryMutationAuditRecord):
            raise TypeError("record must be a MemoryMutationAuditRecord")
        if record.outcome not in {"pending", "success", "failed", "denied", "not_found"}:
            raise ValueError("Unsupported Memory mutation audit outcome")
        with sqlite3.connect(self.database, timeout=10.0) as connection:
            connection.execute("PRAGMA busy_timeout = 10000")
            connection.execute(
                """
                INSERT INTO memory_mutation_audit (
                    principal_id, memory_uid, action, resource,
                    outcome, reason, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.principal_id, record.memory_uid, record.action,
                    record.resource, record.outcome, record.reason,
                    record.timestamp.isoformat(),
                ),
            )
            connection.commit()

    def list_records(
        self, *, principal_id: str | None = None,
        memory_uid: str | None = None, outcome: str | None = None,
        limit: int = 100,
    ) -> list[MemoryMutationAuditRecord]:
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 1000:
            raise ValueError("limit must be an integer between 1 and 1000")
        clauses: list[str] = []
        parameters: list[Any] = []
        for column, value in (("principal_id", principal_id), ("memory_uid", memory_uid), ("outcome", outcome)):
            if value is not None:
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"{column} must be a non-empty string")
                clauses.append(f"{column} = ?")
                parameters.append(value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with sqlite3.connect(self.database, timeout=10.0) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                f"""
                SELECT principal_id, memory_uid, action, resource,
                       outcome, reason, timestamp
                FROM memory_mutation_audit
                {where}
                ORDER BY id DESC LIMIT ?
                """,
                (*parameters, limit),
            ).fetchall()
        return [
            MemoryMutationAuditRecord(
                principal_id=row["principal_id"],
                memory_uid=row["memory_uid"],
                action=row["action"],
                resource=row["resource"],
                outcome=row["outcome"],
                reason=row["reason"],
                timestamp=datetime.fromisoformat(row["timestamp"]),
            )
            for row in rows
        ]


class AuthorizedMemoryGateway:
    """Retrieve matching long-term memories and authorize each record before return."""

    def __init__(
        self, *, memory: Any, read_authorizer: Callable[..., Any],
        audit_sink: Callable[[MemoryReadAuditRecord], None] | None = None,
    ) -> None:
        if memory is None:
            raise TypeError("A BRAHMA MemoryEngine is required.")
        if not callable(read_authorizer):
            raise TypeError("A trusted memory read authorizer is required.")
        self._memory = memory
        self._read_authorizer = read_authorizer
        self._audit_sink = audit_sink

    def _audit(
        self, *, principal_id: str, memory_uid: str | None,
        resource: str, allowed: bool, reason: str,
    ) -> bool:
        if self._audit_sink is None:
            return False
        record = MemoryReadAuditRecord(
            principal_id=principal_id, memory_uid=memory_uid,
            action="memory.read", resource=resource, allowed=allowed,
            reason=reason, timestamp=datetime.now(timezone.utc),
        )
        try:
            self._audit_sink(record)
            return True
        except Exception:
            return False

    def retrieve(self, query: str, *, principal_id: str) -> MemoryReadResult:
        if not isinstance(query, str) or not query.strip():
            return MemoryReadResult(())
        if not isinstance(principal_id, str) or not principal_id.strip():
            return MemoryReadResult((), denied_count=1)

        long_term = getattr(self._memory, "long_term", None)
        recall = getattr(long_term, "recall", None)
        if not callable(recall):
            raise TypeError("MemoryEngine must expose long_term.recall(query).")

        # Do not return or expose backend records until policy checks complete.
        candidates = recall(query)
        allowed: list[Any] = []
        denied = 0
        for record in candidates:
            metadata = getattr(record, "metadata", None)
            classification_value = getattr(record, "classification", None)
            if classification_value is None:
                classification_value = (
                    metadata.get("classification")
                    if isinstance(metadata, dict)
                    else None
                )
            try:
                classification = MemoryClassification(classification_value)
            except (TypeError, ValueError):
                # Legacy/unclassified records are inaccessible by default.
                denied += 1
                uid = getattr(record, "uid", None)
                self._audit(
                    principal_id=principal_id,
                    memory_uid=uid if isinstance(uid, str) else None,
                    resource="memory/unclassified",
                    allowed=False, reason="missing_or_unknown_classification",
                )
                continue

            uid = getattr(record, "uid", None)
            if not isinstance(uid, str) or not uid.strip():
                denied += 1
                self._audit(
                    principal_id=principal_id, memory_uid=None,
                    resource="memory/invalid-record", allowed=False,
                    reason="missing_memory_uid",
                )
                continue
            resource = f"memory/{classification.value.lower()}/{uid}"
            try:
                decision = self._read_authorizer(
                    action="memory.read",
                    resource=resource,
                    principal_id=principal_id,
                    memory_uid=uid,
                    classification=classification.value,
                )
            except Exception:
                denied += 1
                self._audit(
                    principal_id=principal_id, memory_uid=uid,
                    resource=resource, allowed=False,
                    reason="authorization_exception",
                )
                continue
            decision_allowed = getattr(decision, "allowed", decision) is True
            decision_reason = getattr(decision, "reason", "explicit_allow" if decision_allowed else "authorization_denied")
            if decision_allowed:
                if self._audit(
                    principal_id=principal_id, memory_uid=uid,
                    resource=resource, allowed=True, reason=str(decision_reason),
                ):
                    # Never hand an Agent a live mutable object owned by Memory.
                    allowed.append(deepcopy(record))
                else:
                    denied += 1
            else:
                denied += 1
                self._audit(
                    principal_id=principal_id, memory_uid=uid,
                    resource=resource, allowed=False, reason=str(decision_reason),
                )
        return MemoryReadResult(tuple(allowed), denied_count=denied)
