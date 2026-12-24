"""Policy-gated bridge from verified agent outcomes to the IMemory contract.

The injected adapter exposes store(content, metadata=...). Runtime bootstrap
must adapt its concrete IMemory implementation; no database is imported here.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
import json
import os
import sqlite3
import hashlib
import hmac
from threading import RLock
from typing import Any, Callable, Mapping, Protocol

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
    provenance_key_id: str = ""
    provenance_signature: str = ""


class ProvenanceSecretProvider(Protocol):
    """Deployment boundary that supplies key bytes without exposing them to audit storage."""

    def load_provenance_keys(
        self,
    ) -> tuple[Mapping[str, bytes], str] | tuple[Mapping[str, bytes], str, frozenset[str]]:
        """Return key bytes, active ID, and optionally operator-managed revoked IDs."""
        ...


class EnvironmentProvenanceSecretProvider:
    """Load deployment-injected key material from process environment variables.

    This adapter is a portability fallback, not a substitute for a managed secret
    store or HSM. Values are never logged or included in exception messages.
    """

    def __init__(
        self, *, keys_env: str = "BRAHMA_PROVENANCE_KEYS_JSON",
        active_key_id_env: str = "BRAHMA_PROVENANCE_ACTIVE_KEY_ID",
        revoked_key_ids_env: str = "BRAHMA_PROVENANCE_REVOKED_KEY_IDS_JSON",
    ) -> None:
        names = (keys_env, active_key_id_env, revoked_key_ids_env)
        if any(not name for name in names) or len(set(names)) != len(names):
            raise ValueError("Distinct non-empty environment variable names are required.")
        self._keys_env = keys_env
        self._active_key_id_env = active_key_id_env
        self._revoked_key_ids_env = revoked_key_ids_env

    def load_provenance_keys(self) -> tuple[Mapping[str, bytes], str, frozenset[str]]:
        encoded = os.environ.get(self._keys_env)
        active_key_id = os.environ.get(self._active_key_id_env)
        if not encoded or not active_key_id:
            raise RuntimeError("Provenance signing secrets are not configured in the deployment environment.")
        try:
            raw_keys = json.loads(encoded)
            if not isinstance(raw_keys, dict) or not raw_keys:
                raise ValueError("invalid key map")
            keys = {key_id: bytes.fromhex(secret_hex) for key_id, secret_hex in raw_keys.items()}
        except (TypeError, ValueError, json.JSONDecodeError):
            raise RuntimeError("Provenance signing secret configuration is malformed.") from None
        try:
            revoked_raw = json.loads(os.environ.get(self._revoked_key_ids_env, "[]"))
            if not isinstance(revoked_raw, list) or any(not isinstance(key_id, str) or not key_id.strip() for key_id in revoked_raw):
                raise ValueError("invalid revoked key list")
            revoked_key_ids = frozenset(revoked_raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            raise RuntimeError("Provenance revoked-key configuration is malformed.") from None
        return keys, active_key_id, revoked_key_ids


class HMACProvenanceKeyring:
    """In-memory view of deployment-managed HMAC keys; never persists key material."""

    @classmethod
    def from_secret_provider(
        cls, provider: ProvenanceSecretProvider, *, authenticated_revocation_controller: Any = None,
    ) -> "HMACProvenanceKeyring":
        loader = getattr(provider, "load_provenance_keys", None)
        if not callable(loader):
            raise TypeError("A provenance secret provider with load_provenance_keys() is required.")
        loaded = loader()
        if not isinstance(loaded, tuple) or len(loaded) not in (2, 3):
            raise TypeError("Secret provider must return (keys, active_key_id[, revoked_key_ids]).")
        keys, active_key_id = loaded[:2]
        revoked_key_ids = loaded[2] if len(loaded) == 3 else frozenset()
        keyring = cls(
            keys=keys, active_key_id=active_key_id, revoked_key_ids=revoked_key_ids,
            authenticated_revocation_controller=authenticated_revocation_controller,
        )
        keyring._revocation_provider = provider
        return keyring

    def __init__(
        self, *, keys: Mapping[str, bytes], active_key_id: str,
        revoked_key_ids: Any = (), authenticated_revocation_controller: Any = None,
    ) -> None:
        if not isinstance(keys, Mapping) or not keys:
            raise ValueError("At least one deployment-managed provenance key is required.")
        validated: dict[str, bytes] = {}
        for key_id, secret in keys.items():
            if not isinstance(key_id, str) or not key_id.strip():
                raise ValueError("Provenance key IDs must be non-empty strings.")
            if not isinstance(secret, bytes) or len(secret) < 32:
                raise ValueError("Each HMAC-SHA256 secret must contain at least 32 bytes.")
            validated[key_id] = bytes(secret)
        if active_key_id not in validated:
            raise ValueError("The active provenance key ID must exist in the keyring.")
        if isinstance(revoked_key_ids, (str, bytes)):
            raise ValueError("revoked_key_ids must be a collection of key IDs.")
        revoked = set(revoked_key_ids)
        if authenticated_revocation_controller is not None and revoked:
            raise ValueError("Unsigned initial revocations are forbidden with authenticated revocation enabled.")
        if any(not isinstance(key_id, str) or not key_id.strip() for key_id in revoked):
            raise ValueError("Revoked provenance key IDs must be non-empty strings.")
        self._keys = validated
        self._active_key_id = active_key_id
        self._revoked_key_ids = revoked
        self._lock = RLock()
        self._revocation_provider: ProvenanceSecretProvider | None = None
        self._authenticated_revocation_controller = authenticated_revocation_controller
        if authenticated_revocation_controller is not None:
            required = ("accept", "revoked_key_ids", "high_water_mark")
            if any(not callable(getattr(authenticated_revocation_controller, name, None)) for name in required):
                raise TypeError("Authenticated revocation controller does not implement the required contract.")
            # Do not read durable revocation state during construction:
            # a Runtime may bootstrap before the control plane publishes its
            # first checkpoint. refresh_revocations() and key_use_transaction()
            # authenticate the checkpoint before any protected key operation.


    def apply_authenticated_revocation_snapshot(self, snapshot: Any, signature: str | bytes) -> frozenset[str]:
        """Verify and persist a signed snapshot before applying its revocations."""
        controller = self._authenticated_revocation_controller
        if controller is None:
            raise RuntimeError("Authenticated revocation controller is not configured.")
        # Serialize snapshot acceptance with sign/verify operations. A signing
        # operation that acquires this lock after acceptance must observe the
        # newly persisted revocation before it can use key material.
        with self._lock:
            accepted = controller.accept(snapshot, signature)
            self._revoked_key_ids.update(accepted)
            return frozenset(self._revoked_key_ids)

    def refresh_revocations(self) -> frozenset[str]:
        """Refresh the configured trust source before every sign/verify operation.

        Key material and active-key changes require explicit Runtime re-bootstrap.
        """
        provider = self._revocation_provider
        controller = self._authenticated_revocation_controller
        revoked = frozenset()
        if provider is not None:
            try:
                loaded = provider.load_provenance_keys()
                if not isinstance(loaded, tuple) or len(loaded) not in (2, 3):
                    raise TypeError("invalid provider result")
                keys, active_key_id = loaded[:2]
                revoked = loaded[2] if len(loaded) == 3 else frozenset()
                if controller is not None and revoked:
                    raise RuntimeError("Unsigned provider revocations are disabled when authenticated revocation is configured.")
                if isinstance(revoked, (str, bytes)) or any(
                    not isinstance(item, str) or not item.strip() for item in revoked
                ):
                    raise RuntimeError("Trusted provenance revocation state is malformed.")
            except Exception:
                raise RuntimeError("Could not refresh trusted provenance revocation state.") from None
        with self._lock:
            if provider is not None and (
                active_key_id != self._active_key_id or dict(keys) != self._keys
            ):
                raise RuntimeError("Provenance key configuration changed; Runtime re-bootstrap is required.")
            if controller is not None:
                try:
                    # Always read the durable controller, even without a secret
                    # provider, so another Runtime/process can publish revocations.
                    self._revoked_key_ids.update(controller.revoked_key_ids())
                except Exception:
                    raise RuntimeError("Authenticated revocation checkpoint is unavailable.") from None
            else:
                self._revoked_key_ids.update(revoked)
            return frozenset(self._revoked_key_ids)

    def active_key_id(self) -> str:
        with self._lock:
            return self._active_key_id

    def sign(self, payload: bytes) -> tuple[str, str]:
        if not isinstance(payload, bytes):
            raise TypeError("HMAC payload must be bytes.")
        with self._lock:
            self.refresh_revocations()
            controller = self._authenticated_revocation_controller
            if controller is not None:
                # SQLite BEGIN IMMEDIATE coordinates key use with revocation
                # acceptance across distinct processes sharing this checkpoint.
                with controller.key_use_transaction() as durable_revoked:
                    self._revoked_key_ids.update(durable_revoked)
                    key_id = self._active_key_id
                    if key_id in self._revoked_key_ids:
                        raise RuntimeError("The active provenance signing key is revoked; rotate to a trusted key.")
                    signature = hmac.new(self._keys[key_id], payload, hashlib.sha256).hexdigest()
                    return key_id, signature
            key_id = self._active_key_id
            if key_id in self._revoked_key_ids:
                raise RuntimeError("The active provenance signing key is revoked; rotate to a trusted key.")
            signature = hmac.new(self._keys[key_id], payload, hashlib.sha256).hexdigest()
            return key_id, signature

    def verify(self, key_id: str, payload: bytes, signature: str) -> bool:
        if not isinstance(key_id, str) or not isinstance(payload, bytes) or not isinstance(signature, str):
            return False
        with self._lock:
            self.refresh_revocations()
            controller = self._authenticated_revocation_controller
            if controller is not None:
                with controller.key_use_transaction() as durable_revoked:
                    self._revoked_key_ids.update(durable_revoked)
                    secret = self._keys.get(key_id)
                    if secret is None or key_id in self._revoked_key_ids:
                        return False
                    expected = hmac.new(secret, payload, hashlib.sha256).hexdigest()
                    return hmac.compare_digest(expected, signature)
            secret = self._keys.get(key_id)
            if secret is None or key_id in self._revoked_key_ids:
                return False
            expected = hmac.new(secret, payload, hashlib.sha256).hexdigest()
            return hmac.compare_digest(expected, signature)

    def revoked_key_ids(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._revoked_key_ids)

    def revoke_key(self, key_id: str) -> None:
        """Immediately deny signing and verification for a compromised key ID."""
        if not isinstance(key_id, str) or not key_id.strip():
            raise ValueError("A non-empty provenance key ID is required for revocation.")
        with self._lock:
            if key_id not in self._keys:
                raise KeyError("Cannot revoke an unknown provenance key ID.")
            self._revoked_key_ids.add(key_id)

    def retire_key(self, key_id: str) -> None:
        """Remove key material after retention review; retired IDs remain revoked."""
        if not isinstance(key_id, str) or not key_id.strip():
            raise ValueError("A non-empty provenance key ID is required for retirement.")
        with self._lock:
            if key_id == self._active_key_id:
                raise ValueError("Rotate to another trusted key before retiring the active key.")
            if key_id not in self._keys:
                raise KeyError("Cannot retire an unknown provenance key ID.")
            self._keys.pop(key_id)
            self._revoked_key_ids.add(key_id)

    def rotate_key(self, *, new_key_id: str, new_secret: bytes) -> None:
        """Activate a never-before-used key ID; retain old keys for verification."""
        if not isinstance(new_key_id, str) or not new_key_id.strip() or new_key_id != new_key_id.strip():
            raise ValueError("A non-empty, whitespace-normalized provenance key ID is required.")
        if not isinstance(new_secret, bytes) or len(new_secret) < 32:
            raise ValueError("The new HMAC-SHA256 secret must contain at least 32 bytes.")
        with self._lock:
            if new_key_id in self._keys:
                raise ValueError("Provenance key IDs are immutable and cannot be reused.")
            self._keys[new_key_id] = bytes(new_secret)
            self._active_key_id = new_key_id


def _canonical_provenance_payload(
    *, principal_id: str, task_id: str, agent_name: str, classification: str,
    source_provenance: str, authorization_reference: str,
) -> bytes:
    payload = {
        "principal_id": principal_id,
        "task_id": task_id,
        "agent_name": agent_name,
        "classification": classification,
        "source_provenance": source_provenance.strip(),
        "authorization_reference": authorization_reference.strip(),
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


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
                    provenance_digest TEXT NOT NULL DEFAULT '',
                    provenance_key_id TEXT NOT NULL DEFAULT '',
                    provenance_signature TEXT NOT NULL DEFAULT ''
                )
            """)
            columns = {row[1] for row in connection.execute("PRAGMA table_info(memory_write_audit)")}
            if "idempotency_key" not in columns:
                connection.execute("ALTER TABLE memory_write_audit ADD COLUMN idempotency_key TEXT NOT NULL DEFAULT ''")
            if "provenance_digest" not in columns:
                connection.execute("ALTER TABLE memory_write_audit ADD COLUMN provenance_digest TEXT NOT NULL DEFAULT ''")
            if "provenance_key_id" not in columns:
                connection.execute("ALTER TABLE memory_write_audit ADD COLUMN provenance_key_id TEXT NOT NULL DEFAULT ''")
            if "provenance_signature" not in columns:
                connection.execute("ALTER TABLE memory_write_audit ADD COLUMN provenance_signature TEXT NOT NULL DEFAULT ''")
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
                    outcome, reason, timestamp, idempotency_key, provenance_digest,
                    provenance_key_id, provenance_signature
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                record.principal_id, record.task_id, record.agent_name,
                record.classification, record.provenance_reference,
                record.authorization_reference, record.outcome,
                record.reason, record.timestamp.isoformat(), record.idempotency_key, record.provenance_digest,
                record.provenance_key_id, record.provenance_signature,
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
                    outcome, reason, timestamp, idempotency_key, provenance_digest,
                    provenance_key_id, provenance_signature
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                record.principal_id, record.task_id, record.agent_name,
                record.classification, record.provenance_reference,
                record.authorization_reference, record.outcome, record.reason,
                record.timestamp.isoformat(), record.idempotency_key, record.provenance_digest,
                record.provenance_key_id, record.provenance_signature,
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
                       outcome, reason, timestamp, idempotency_key, provenance_digest,
                       provenance_key_id, provenance_signature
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
                provenance_key_id=row["provenance_key_id"], provenance_signature=row["provenance_signature"],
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
                    outcome, reason, timestamp, idempotency_key, provenance_digest,
                    provenance_key_id, provenance_signature
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                pending.principal_id, pending.task_id, pending.agent_name,
                pending.classification, pending.provenance_reference,
                pending.authorization_reference, outcome, reason,
                datetime.now(timezone.utc).isoformat(), pending.idempotency_key, pending.provenance_digest,
                pending.provenance_key_id, pending.provenance_signature,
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
                       outcome, reason, timestamp, idempotency_key, provenance_digest,
                       provenance_key_id, provenance_signature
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
            provenance_key_id=row["provenance_key_id"], provenance_signature=row["provenance_signature"],
        ) for row in rows]


class TrustedMemoryWriteReconciler:
    """Resolve one ambiguous task intent only against authoritative Memory storage."""

    def __init__(self, *, memory: Any, audit_store: SQLiteMemoryWriteAuditStore, provenance_keyring: HMACProvenanceKeyring) -> None:
        if memory is None or not callable(getattr(memory, "remember_verified", None)) or not callable(getattr(memory, "get_long_term_by_dedupe_key", None)):
            raise TypeError("Native MemoryEngine with verified dedupe-key persistence and lookup is required.")
        if not isinstance(audit_store, SQLiteMemoryWriteAuditStore):
            raise TypeError("A trusted SQLiteMemoryWriteAuditStore is required.")
        if not isinstance(provenance_keyring, HMACProvenanceKeyring):
            raise TypeError("A trusted HMACProvenanceKeyring is required for reconciliation.")
        self._memory = memory
        self._audit = audit_store
        self._keyring = provenance_keyring

    def reconcile_task(self, task_id: str) -> str:
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError("task_id must be a non-empty string")

        def verify(pending: MemoryWriteAuditRecord) -> tuple[str, str]:
            if not pending.idempotency_key or not pending.provenance_digest:
                return "manual_review_required", "missing_integrity_binding"
            canonical = _canonical_provenance_payload(
                principal_id=pending.principal_id, task_id=pending.task_id,
                agent_name=pending.agent_name, classification=pending.classification,
                source_provenance=pending.provenance_reference,
                authorization_reference=pending.authorization_reference,
            )
            expected_digest = hashlib.sha256(canonical).hexdigest()
            if not hmac.compare_digest(pending.provenance_digest, expected_digest):
                return "manual_review_required", "audit_provenance_digest_mismatch"
            if not self._keyring.verify(pending.provenance_key_id, canonical, pending.provenance_signature):
                return "manual_review_required", "audit_provenance_hmac_invalid_or_unknown_key"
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
                "provenance_hmac_key_id": pending.provenance_key_id,
                "provenance_hmac_signature": pending.provenance_signature,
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
        provenance_keyring: HMACProvenanceKeyring | None = None,
    ) -> None:
        if memory is None or not (callable(getattr(memory, "remember_verified", None)) or callable(getattr(memory, "store", None))):
            raise TypeError("A BRAHMA MemoryEngine or IMemory-compatible store adapter is required.")
        if not callable(write_authorizer):
            raise TypeError("A trusted memory write authorizer is required.")
        self._memory = memory
        self._write_authorizer = write_authorizer
        self._write_audit_sink = write_audit_sink
        self._principal_id = principal_id
        if provenance_keyring is not None and not isinstance(provenance_keyring, HMACProvenanceKeyring):
            raise TypeError("provenance_keyring must be a trusted HMACProvenanceKeyring.")
        self._keyring = provenance_keyring

    def _canonical_provenance(self, record: VerifiedExecutionRecord) -> bytes:
        return _canonical_provenance_payload(
            principal_id=self._principal_id, task_id=record.task_id,
            agent_name=record.agent_name, classification=record.classification.value,
            source_provenance=record.source_provenance,
            authorization_reference=record.authorization_reference,
        )

    def _provenance_binding(self, record: VerifiedExecutionRecord) -> tuple[str, str, str]:
        if self._keyring is None:
            raise RuntimeError("Trusted provenance HMAC keyring is not configured.")
        canonical = self._canonical_provenance(record)
        key_id, signature = self._keyring.sign(canonical)
        return hashlib.sha256(canonical).hexdigest(), key_id, signature

    def _provenance_digest(self, record: VerifiedExecutionRecord) -> str:
        """Return the canonical SHA-256 digest; HMAC provides authenticity."""
        return hashlib.sha256(self._canonical_provenance(record)).hexdigest()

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

    def _audit(
        self, record: VerifiedExecutionRecord, outcome: str, reason: str,
        provenance_binding: tuple[str, str, str] | None = None,
    ) -> bool:
        if self._write_audit_sink is None:
            return False
        try:
            digest, key_id, signature = provenance_binding or (
                self._provenance_binding(record) if self._keyring is not None else ("", "", "")
            )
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
                provenance_digest=digest,
                provenance_key_id=key_id,
                provenance_signature=signature,
            ))
            return True
        except Exception:
            return False

    def store_verified(self, record: VerifiedExecutionRecord) -> MemoryWriteResult:
        if self._write_audit_sink is None:
            return MemoryWriteResult(False, reason="Durable Memory write audit is unavailable.")
        if self._keyring is None:
            return MemoryWriteResult(False, reason="Trusted provenance HMAC keyring is unavailable; Memory write denied.")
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

        # Pin one signing identity for the complete write transaction. A key
        # rotation during Memory persistence must not split pending/terminal audit
        # signatures from the metadata committed to Memory.
        try:
            provenance_binding = self._provenance_binding(record)
        except Exception:
            return MemoryWriteResult(False, reason="Could not create trusted provenance signature; Memory write denied.")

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
                    provenance_digest=provenance_binding[0],
                    provenance_key_id=provenance_binding[1],
                    provenance_signature=provenance_binding[2],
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
            if not self._audit(record, "pending", "authorized_write_intent", provenance_binding):
                return MemoryWriteResult(False, reason="Could not persist write-audit intent; Memory write not started.")

        provenance_digest, provenance_key_id, provenance_signature = provenance_binding
        metadata = dict(record.metadata)
        metadata.update({
            "task_id": record.task_id,
            "agent_name": record.agent_name,
            "trust_level": "VERIFIED",
            "classification": record.classification.value,
            "authorization_reference": record.authorization_reference,
            "source_provenance": record.source_provenance,
            "provenance_integrity_sha256": provenance_digest,
            "provenance_hmac_key_id": provenance_key_id,
            "provenance_hmac_signature": provenance_signature,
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
            self._audit(record, "failed", "memory_adapter_failed", provenance_binding)
            return MemoryWriteResult(False, reason="Memory adapter failed to store the record.")

        if not self._audit(record, "stored", "memory_persisted", provenance_binding):
            # The pending record remains durable for reconciliation. Never retry blindly.
            return MemoryWriteResult(
                False, memory_reference=reference,
                reason="Memory may be persisted, but terminal audit failed; reconciliation required.",
            )
        return MemoryWriteResult(True, memory_reference=reference)
