"""Signed Runtime session leases and durable local expiry/revocation.

A session UUID is only an identifier. This module requires a signed lease
issued by a trusted control plane and verifies its principal binding and
validity window before a session is admitted. SQLite provides local durable
revocation, not distributed consensus.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import sqlite3
from threading import RLock
from pathlib import Path
from typing import Protocol


class SessionSignatureVerifier(Protocol):
    def verify(self, payload: bytes, signature: bytes) -> None:
        """Return normally only when the signature is valid."""


@dataclass(frozen=True, slots=True)
class RuntimeSessionLease:
    issuer: str
    session_id: str
    principal_id: str
    issued_at: int
    expires_at: int
    authority_epoch: int = 0
    contract_version: int = 2

    def canonical_bytes(self) -> bytes:
        values = (self.issuer, self.session_id, self.principal_id)
        if any(not isinstance(value, str) or not value.strip() or value != value.strip()
               for value in values):
            raise ValueError("Lease issuer, session_id and principal_id must be normalized non-empty strings.")
        for name, value in (("issued_at", self.issued_at), ("expires_at", self.expires_at)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{name} must be an integer Unix timestamp.")
        if self.expires_at <= self.issued_at:
            raise ValueError("Session lease expiry must be later than issue time.")
        if isinstance(self.authority_epoch, bool) or not isinstance(self.authority_epoch, int) or self.authority_epoch < 0:
            raise ValueError("authority_epoch must be a non-negative integer.")
        if self.contract_version != 2 or isinstance(self.contract_version, bool):
            raise ValueError("Only Runtime session lease contract version 2 is accepted.")
        payload = {
            "issuer": self.issuer,
            "session_id": self.session_id,
            "principal_id": self.principal_id,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "authority_epoch": self.authority_epoch,
            "contract_version": self.contract_version,
        }
        return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


class SessionLeaseSigner(Protocol):
    def sign(self, payload: bytes) -> bytes:
        """Return a signature produced by the trusted control-plane key."""


class RuntimeSessionLeaseIssuer:
    """Issue v2 leases using a deployment-owned signing key and trusted Registry.

    This class never creates or stores private keys. Its signer must be injected
    by the deployment's control plane after Principal authentication.
    """

    def __init__(self, *, issuer: str, registry: "RuntimeSessionRegistry",
                 signer: SessionLeaseSigner, clock=None,
                 maximum_lifetime_seconds: int = 3600) -> None:
        if not isinstance(issuer, str) or not issuer.strip():
            raise ValueError("A trusted lease issuer is required.")
        if not callable(getattr(signer, "sign", None)):
            raise TypeError("signer must implement sign(payload).")
        if not callable(getattr(registry, "initialize_principal", None)):
            raise TypeError("registry must support Principal epoch initialization.")
        if (isinstance(maximum_lifetime_seconds, bool)
                or not isinstance(maximum_lifetime_seconds, int)
                or maximum_lifetime_seconds < 1):
            raise ValueError("maximum_lifetime_seconds must be positive.")
        self._issuer = issuer
        self._registry = registry
        self._signer = signer
        self._clock = clock or registry.current_time
        self._maximum_lifetime = maximum_lifetime_seconds

    def issue(self, *, session_id: str, principal_id: str,
              lifetime_seconds: int = 900) -> tuple[RuntimeSessionLease, bytes]:
        """Create a signed lease for a Principal already authenticated upstream."""
        for name, value in (("session_id", session_id), ("principal_id", principal_id)):
            if not isinstance(value, str) or not value.strip() or value != value.strip():
                raise ValueError(f"{name} must be a normalized non-empty string.")
        if (isinstance(lifetime_seconds, bool) or not isinstance(lifetime_seconds, int)
                or lifetime_seconds < 1 or lifetime_seconds > self._maximum_lifetime):
            raise ValueError("Requested lease lifetime is outside the issuer policy.")
        now = self._clock()
        if isinstance(now, bool) or not isinstance(now, int):
            raise TypeError("Lease issuer clock must return an integer Unix timestamp.")
        epoch = self._registry.initialize_principal(principal_id=principal_id)
        lease = RuntimeSessionLease(
            issuer=self._issuer, session_id=session_id, principal_id=principal_id,
            issued_at=now, expires_at=now + lifetime_seconds,
            authority_epoch=epoch, contract_version=2,
        )
        signature = self._signer.sign(lease.canonical_bytes())
        if not isinstance(signature, bytes) or not signature:
            raise TypeError("Lease signer must return non-empty signature bytes.")
        return lease, signature


@dataclass(frozen=True, slots=True)
class RuntimeAuditCheckpoint:
    """Portable signed commitment to a verified prefix of the local audit chain."""
    chain_id: int
    chain_hash: str
    event_count: int
    created_at: int
    signature: bytes
    sequence_number: int = 1
    previous_checkpoint_hash: str = "0" * 64
    signing_key_id: str = ""
    signing_key_version: int = 0

    def canonical_bytes(self) -> bytes:
        if (isinstance(self.chain_id, bool) or not isinstance(self.chain_id, int)
                or self.chain_id < 0 or isinstance(self.event_count, bool)
                or not isinstance(self.event_count, int) or self.event_count < 0
                or isinstance(self.created_at, bool) or not isinstance(self.created_at, int)
                or isinstance(self.sequence_number, bool) or not isinstance(self.sequence_number, int)
                or self.sequence_number < 1
                or not isinstance(self.previous_checkpoint_hash, str)
                or len(self.previous_checkpoint_hash) != 64
                or not isinstance(self.chain_hash, str) or len(self.chain_hash) != 64
                or not isinstance(self.signing_key_id, str)
                or isinstance(self.signing_key_version, bool)
                or not isinstance(self.signing_key_version, int) or self.signing_key_version < 0
                or bool(self.signing_key_id) != (self.signing_key_version > 0)):
            raise ValueError("Audit checkpoint fields are invalid.")
        try:
            bytes.fromhex(self.chain_hash)
        except ValueError as error:
            raise ValueError("Audit checkpoint chain_hash must be hexadecimal.") from error
        return json.dumps({
            "version": 2, "sequence_number": self.sequence_number,
            "previous_checkpoint_hash": self.previous_checkpoint_hash,
            "chain_id": self.chain_id, "chain_hash": self.chain_hash,
            "event_count": self.event_count, "created_at": self.created_at,
            "signing_key_id": self.signing_key_id,
            "signing_key_version": self.signing_key_version,
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")

    def checkpoint_hash(self) -> str:
        if not isinstance(self.signature, bytes) or not self.signature:
            raise ValueError("Checkpoint signature is required to calculate its identity.")
        return hashlib.sha256(self.canonical_bytes() + self.signature).hexdigest()


class RuntimeAuditCheckpointStore(Protocol):
    """Deployment-owned independent store for the latest trusted audit checkpoint.

    Implementations must provide monotonic, authenticated reads and writes.
    A local file beside the SQLite database is not an independent trust anchor.
    """

    def load_latest(self) -> RuntimeAuditCheckpoint | None:
        """Return the latest independently retained checkpoint, or None."""

    def store_latest(self, checkpoint: RuntimeAuditCheckpoint) -> None:
        """Atomically retain checkpoint, rejecting rollback to an older position."""

class RuntimeSessionRegistry:
    """Verify signed session leases and persist expiry/revocation state."""

    def __init__(
        self, *, issuer: str, database: str | Path,
        signature_verifier: SessionSignatureVerifier, clock=None,
        maximum_lifetime_seconds: int = 86400,
        busy_timeout_seconds: float = 10.0,
    ) -> None:
        if not isinstance(issuer, str) or not issuer.strip():
            raise ValueError("A trusted Runtime session issuer is required.")
        if not callable(getattr(signature_verifier, "verify", None)):
            raise TypeError("signature_verifier must implement verify(payload, signature).")
        if (isinstance(maximum_lifetime_seconds, bool)
                or not isinstance(maximum_lifetime_seconds, int)
                or maximum_lifetime_seconds < 1):
            raise ValueError("maximum_lifetime_seconds must be a positive integer.")
        self._issuer = issuer
        self._database = str(database)
        self._verifier = signature_verifier
        self._clock = clock or (lambda: int(datetime.now(timezone.utc).timestamp()))
        self._maximum_lifetime = maximum_lifetime_seconds
        if (isinstance(busy_timeout_seconds, bool) or not isinstance(busy_timeout_seconds, (int, float)) or busy_timeout_seconds <= 0 or busy_timeout_seconds > 60):
            raise ValueError("busy_timeout_seconds must be greater than 0 and at most 60.")
        self._busy_timeout_seconds = float(busy_timeout_seconds)
        self._busy_timeout_ms = int(self._busy_timeout_seconds * 1000)
        self._terminal_listener_lock = RLock()
        self._terminal_listeners: dict[str, list] = {}
        Path(self._database).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("""
                CREATE TABLE IF NOT EXISTS runtime_sessions (
                    session_id TEXT PRIMARY KEY,
                    principal_id TEXT NOT NULL,
                    issuer TEXT NOT NULL,
                    issued_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL,
                    lease_digest TEXT NOT NULL,
                    state TEXT NOT NULL CHECK (state IN ('ACTIVE', 'REVOKED', 'EXPIRED')),
                    revocation_reason TEXT
                )
            """)
            session_columns = {row["name"] for row in connection.execute("PRAGMA table_info(runtime_sessions)")}
            if "authority_epoch" not in session_columns:
                connection.execute("ALTER TABLE runtime_sessions ADD COLUMN authority_epoch INTEGER NOT NULL DEFAULT 0")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS principal_authority_epochs (
                    principal_id TEXT PRIMARY KEY,
                    authority_epoch INTEGER NOT NULL CHECK (authority_epoch >= 0),
                    updated_at INTEGER NOT NULL
                )
            """)
            connection.execute("""
                INSERT OR IGNORE INTO principal_authority_epochs(principal_id, authority_epoch, updated_at)
                SELECT DISTINCT principal_id, 0, 0 FROM runtime_sessions
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS principal_authority_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    principal_id TEXT NOT NULL,
                    previous_epoch INTEGER NOT NULL,
                    new_epoch INTEGER NOT NULL,
                    event_time INTEGER NOT NULL,
                    reason TEXT NOT NULL
                )
            """)
            connection.execute("""
                CREATE TRIGGER IF NOT EXISTS principal_authority_events_no_update
                BEFORE UPDATE ON principal_authority_events BEGIN
                    SELECT RAISE(ABORT, 'principal authority events are immutable');
                END
            """)
            connection.execute("""
                CREATE TRIGGER IF NOT EXISTS principal_authority_events_no_delete
                BEFORE DELETE ON principal_authority_events BEGIN
                    SELECT RAISE(ABORT, 'principal authority events are immutable');
                END
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS runtime_session_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    principal_id TEXT NOT NULL,
                    event_type TEXT NOT NULL CHECK (
                        event_type IN ('SESSION_REGISTERED', 'SESSION_EXPIRED', 'SESSION_REVOKED')
                    ),
                    event_time INTEGER NOT NULL,
                    lease_digest TEXT,
                    detail TEXT
                )
            """)
            connection.execute("""
                CREATE TRIGGER IF NOT EXISTS runtime_session_events_no_update
                BEFORE UPDATE ON runtime_session_events
                BEGIN
                    SELECT RAISE(ABORT, 'runtime session audit events are immutable');
                END
            """)
            connection.execute("""
                CREATE TRIGGER IF NOT EXISTS runtime_session_events_no_delete
                BEFORE DELETE ON runtime_session_events
                BEGIN
                    SELECT RAISE(ABORT, 'runtime session audit events are immutable');
                END
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS runtime_audit_chain (
                    chain_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    domain TEXT NOT NULL,
                    source_event_id INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    previous_hash TEXT NOT NULL,
                    event_hash TEXT NOT NULL UNIQUE
                )
            """)
            connection.execute("""
                CREATE TRIGGER IF NOT EXISTS runtime_audit_chain_no_update
                BEFORE UPDATE ON runtime_audit_chain BEGIN
                    SELECT RAISE(ABORT, 'runtime audit chain is immutable');
                END
            """)
            connection.execute("""
                CREATE TRIGGER IF NOT EXISTS runtime_audit_chain_no_delete
                BEFORE DELETE ON runtime_audit_chain BEGIN
                    SELECT RAISE(ABORT, 'runtime audit chain is immutable');
                END
            """)

    def verify_integrity(self) -> None:
        """Fail closed unless SQLite and the required registry schema are intact.

        Deployments should call this during protected Runtime startup before
        accepting sessions. SQLite errors are deliberately allowed to
        propagate; a failed integrity check is never treated as authorization.
        """
        required_columns = {
            "runtime_sessions": {
                "session_id", "principal_id", "issuer", "issued_at", "expires_at",
                "lease_digest", "state", "revocation_reason", "authority_epoch",
            },
            "runtime_session_events": {
                "event_id", "session_id", "principal_id", "event_type",
                "event_time", "lease_digest", "detail",
            },
            "principal_authority_epochs": {
                "principal_id", "authority_epoch", "updated_at",
            },
            "principal_authority_events": {
                "event_id", "principal_id", "previous_epoch", "new_epoch",
                "event_time", "reason",
            },
        }
        required_columns["runtime_audit_chain"] = {
            "chain_id", "domain", "source_event_id", "payload", "previous_hash", "event_hash",
        }
        required_immutable_triggers = {
            "runtime_session_events_no_update",
            "runtime_session_events_no_delete",
            "principal_authority_events_no_update",
            "principal_authority_events_no_delete",
            "runtime_audit_chain_no_update",
            "runtime_audit_chain_no_delete",
        }
        with self._connect() as connection:
            integrity_rows = connection.execute("PRAGMA quick_check").fetchall()
            if len(integrity_rows) != 1 or integrity_rows[0][0] != "ok":
                raise RuntimeError("Runtime session database integrity check failed.")
            for table, expected_columns in required_columns.items():
                present_columns = {
                    row[1] for row in connection.execute(
                        f"PRAGMA table_info({table})"
                    ).fetchall()
                }
                missing_columns = expected_columns - present_columns
                if missing_columns:
                    raise RuntimeError(
                        f"Runtime session database schema is incomplete: {table} "
                        + ", ".join(sorted(missing_columns))
                    )
            present_triggers = {
                row[0] for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='trigger'"
                ).fetchall()
            }
            missing_triggers = required_immutable_triggers - present_triggers
            if missing_triggers:
                raise RuntimeError(
                    "Runtime session database immutable audit protections are incomplete: "
                    + ", ".join(sorted(missing_triggers))
                )
        self.verify_audit_chain()

    @staticmethod
    def _append_audit_chain_event(connection, *, domain: str, source_event_id: int,
                                  payload: dict) -> str:
        """Append one canonical event to the local SHA-256 tamper-evident chain."""
        canonical = json.dumps(
            {"domain": domain, "source_event_id": source_event_id, "payload": payload},
            sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        )
        previous = connection.execute(
            "SELECT event_hash FROM runtime_audit_chain ORDER BY chain_id DESC LIMIT 1"
        ).fetchone()
        previous_hash = previous[0] if previous else ("0" * 64)
        event_hash = hashlib.sha256(
            (previous_hash + canonical).encode("utf-8")
        ).hexdigest()
        connection.execute(
            "INSERT INTO runtime_audit_chain(domain, source_event_id, payload, previous_hash, event_hash) "
            "VALUES (?, ?, ?, ?, ?)",
            (domain, source_event_id, canonical, previous_hash, event_hash),
        )
        return event_hash

    def create_signed_audit_checkpoint(
        self, signer: SessionLeaseSigner, *,
        previous_checkpoint: RuntimeAuditCheckpoint | None = None,
        signing_key_id: str = "", signing_key_version: int = 0,
    ) -> RuntimeAuditCheckpoint:
        """Create a signed, sequenced checkpoint linked to the prior checkpoint."""
        if not callable(getattr(signer, "sign", None)):
            raise TypeError("signer must implement sign(payload).")
        self.verify_audit_chain()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT chain_id, event_hash FROM runtime_audit_chain ORDER BY chain_id DESC LIMIT 1"
            ).fetchone()
            count = connection.execute("SELECT COUNT(*) FROM runtime_audit_chain").fetchone()[0]
        sequence = previous_checkpoint.sequence_number + 1 if previous_checkpoint else 1
        previous_hash = previous_checkpoint.checkpoint_hash() if previous_checkpoint else ("0" * 64)
        checkpoint = RuntimeAuditCheckpoint(
            chain_id=int(row[0]) if row else 0,
            chain_hash=row[1] if row else ("0" * 64),
            event_count=int(count), created_at=self._current_time(),
            signature=b"", sequence_number=sequence,
            previous_checkpoint_hash=previous_hash,
            signing_key_id=signing_key_id, signing_key_version=signing_key_version,
        )
        signature = signer.sign(checkpoint.canonical_bytes())
        if not isinstance(signature, bytes) or not signature:
            raise TypeError("Checkpoint signer must return non-empty signature bytes.")
        return RuntimeAuditCheckpoint(
            chain_id=checkpoint.chain_id, chain_hash=checkpoint.chain_hash,
            event_count=checkpoint.event_count, created_at=checkpoint.created_at,
            signature=signature, sequence_number=checkpoint.sequence_number,
            previous_checkpoint_hash=checkpoint.previous_checkpoint_hash,
            signing_key_id=checkpoint.signing_key_id,
            signing_key_version=checkpoint.signing_key_version,
        )

    def create_and_store_signed_audit_checkpoint(
        self, *, signer: SessionLeaseSigner, checkpoint_store: RuntimeAuditCheckpointStore,
        signing_key_id: str = "", signing_key_version: int = 0,
        previous_checkpoint_verifier: SessionSignatureVerifier | None = None,
        previous_checkpoint_key_registry=None,
    ) -> RuntimeAuditCheckpoint:
        """Create a checkpoint only after authenticating the prior external checkpoint."""
        if not callable(getattr(checkpoint_store, "store_latest", None)) or not callable(
            getattr(checkpoint_store, "load_latest", None)
        ):
            raise TypeError("checkpoint_store must implement load_latest() and store_latest().")
        previous = checkpoint_store.load_latest()
        if previous is not None:
            if not callable(getattr(previous_checkpoint_verifier, "verify", None)):
                raise RuntimeError(
                    "A trusted verifier is required before extending an existing audit checkpoint."
                )
            # Do not let a corrupt, forged, or locally inconsistent checkpoint become
            # the predecessor of a newly signed checkpoint.
            self.verify_signed_audit_checkpoint(
                previous, previous_checkpoint_verifier,
                key_registry=previous_checkpoint_key_registry,
            )
        checkpoint = self.create_signed_audit_checkpoint(
            signer, previous_checkpoint=previous,
            signing_key_id=signing_key_id, signing_key_version=signing_key_version,
        )
        checkpoint_store.store_latest(checkpoint)
        return checkpoint

    def verify_external_audit_checkpoint(
        self, *, checkpoint_store: RuntimeAuditCheckpointStore,
        signature_verifier: SessionSignatureVerifier,
        key_registry=None,
    ) -> RuntimeAuditCheckpoint:
        """Require a trusted external checkpoint and verify its local chain prefix."""
        if not callable(getattr(checkpoint_store, "load_latest", None)):
            raise TypeError("checkpoint_store must implement load_latest().")
        checkpoint = checkpoint_store.load_latest()
        if checkpoint is None:
            raise RuntimeError("No trusted external Runtime audit checkpoint is available.")
        self.verify_signed_audit_checkpoint(
            checkpoint, signature_verifier, key_registry=key_registry,
        )
        return checkpoint

    def verify_signed_audit_checkpoint(
        self, checkpoint: RuntimeAuditCheckpoint,
        signature_verifier: SessionSignatureVerifier, key_registry=None,
    ) -> None:
        """Verify checkpoint signature and that its anchored chain prefix exists locally."""
        if not isinstance(checkpoint, RuntimeAuditCheckpoint):
            raise TypeError("checkpoint must be a RuntimeAuditCheckpoint.")
        if not callable(getattr(signature_verifier, "verify", None)):
            raise TypeError("signature_verifier must implement verify(payload, signature).")
        if key_registry is not None:
            if not checkpoint.signing_key_id or checkpoint.signing_key_version < 1:
                raise RuntimeError("Audit checkpoint is missing its trusted signing key identity.")
            key_registry.verify_checkpoint_signature(
                key_id=checkpoint.signing_key_id,
                version=checkpoint.signing_key_version,
                signed_at=checkpoint.created_at,
                payload=checkpoint.canonical_bytes(),
                signature=checkpoint.signature,
            )
        else:
            signature_verifier.verify(checkpoint.canonical_bytes(), checkpoint.signature)
        self.verify_audit_chain()
        with self._connect() as connection:
            if checkpoint.chain_id == 0:
                actual_hash = "0" * 64
                actual_count = 0
            else:
                row = connection.execute(
                    "SELECT event_hash FROM runtime_audit_chain WHERE chain_id=?",
                    (checkpoint.chain_id,),
                ).fetchone()
                actual_hash = row[0] if row else None
                actual_count = connection.execute(
                    "SELECT COUNT(*) FROM runtime_audit_chain WHERE chain_id<=?",
                    (checkpoint.chain_id,),
                ).fetchone()[0]
        if (actual_hash != checkpoint.chain_hash
                or actual_count != checkpoint.event_count):
            raise RuntimeError("Runtime audit checkpoint does not match the local chain.")

    def verify_audit_chain(self) -> None:
        """Verify every chained event and reject altered, missing, or reordered rows."""
        previous_hash = "0" * 64
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT chain_id, domain, source_event_id, payload, previous_hash, event_hash "
                "FROM runtime_audit_chain ORDER BY chain_id"
            ).fetchall()
            for row in rows:
                canonical = row[3]
                expected = hashlib.sha256(
                    (previous_hash + canonical).encode("utf-8")
                ).hexdigest()
                try:
                    decoded = json.loads(canonical)
                except (TypeError, json.JSONDecodeError) as error:
                    raise RuntimeError("Runtime audit chain payload is invalid.") from error
                if (not isinstance(decoded, dict)
                        or decoded.get("domain") != row[1]
                        or decoded.get("source_event_id") != row[2]
                        or row[4] != previous_hash
                        or row[5] != expected):
                    raise RuntimeError("Runtime audit hash chain verification failed.")
                previous_hash = row[5]

    def _connect(self, *, isolation_level=""):
        """Open a SQLite connection using the registry-wide bounded lock timeout."""
        connection = sqlite3.connect(
            self._database,
            timeout=self._busy_timeout_seconds,
            isolation_level=isolation_level,
        )
        connection.execute(f"PRAGMA busy_timeout = {self._busy_timeout_ms}")
        return connection

    def _current_time(self) -> int:
        """Return a validated integer Unix timestamp from the injected clock."""
        value = self._clock()
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError("Runtime session clock must return an integer Unix timestamp.")
        return value

    def register_terminal_listener(self, *, session_id: str, callback) -> None:
        """Register a process-local callback for a session's terminal transition.

        Durable session state remains authoritative across processes. Listeners
        only eagerly burn local pending work; every consumer must still call
        assert_active() before dispatch.
        """
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id is required.")
        if not callable(callback):
            raise TypeError("terminal callback must be callable.")
        with self._terminal_listener_lock:
            self._terminal_listeners.setdefault(session_id, []).append(callback)

    def _notify_terminal(self, *, session_id: str, event: str) -> None:
        with self._terminal_listener_lock:
            callbacks = tuple(self._terminal_listeners.pop(session_id, ()))
        for callback in callbacks:
            try:
                callback(session_id=session_id, event=event)
            except Exception:
                # Durable terminal state already committed. Callback failure
                # cannot restore authority; consumers recheck the registry.
                continue

    def register(self, lease: RuntimeSessionLease, signature: bytes) -> None:
        payload = lease.canonical_bytes()
        if lease.issuer != self._issuer:
            raise PermissionError("Runtime session lease issuer is not trusted.")
        if not isinstance(signature, bytes):
            raise PermissionError("Runtime session signature must be raw bytes.")
        self._verifier.verify(payload, signature)
        now = self._current_time()
        if lease.issued_at > now or lease.expires_at <= now:
            raise ValueError("Runtime session lease is not currently valid.")
        if lease.expires_at - lease.issued_at > self._maximum_lifetime:
            raise ValueError("Runtime session lease exceeds the maximum lifetime.")
        digest = hashlib.sha256(payload).hexdigest()
        with self._connect(isolation_level=None) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute(
                    "INSERT OR IGNORE INTO principal_authority_epochs(principal_id, authority_epoch, updated_at) VALUES (?, 0, ?)",
                    (lease.principal_id, now),
                )
                epoch_row = connection.execute(
                    "SELECT authority_epoch FROM principal_authority_epochs WHERE principal_id=?",
                    (lease.principal_id,),
                ).fetchone()
                if epoch_row is None or int(epoch_row[0]) != lease.authority_epoch:
                    raise PermissionError("Runtime session lease carries a stale Principal authority epoch.")
                connection.execute(
                    "INSERT INTO runtime_sessions(session_id, principal_id, issuer, issued_at, expires_at, lease_digest, state, authority_epoch) "
                    "VALUES (?, ?, ?, ?, ?, ?, 'ACTIVE', ?)",
                    (lease.session_id, lease.principal_id, lease.issuer, lease.issued_at,
                     lease.expires_at, digest, lease.authority_epoch),
                )
                event_cursor = connection.execute(
                    "INSERT INTO runtime_session_events(session_id, principal_id, event_type, "
                    "event_time, lease_digest, detail) VALUES (?, ?, 'SESSION_REGISTERED', ?, ?, NULL)",
                    (lease.session_id, lease.principal_id, now, digest),
                )
                self._append_audit_chain_event(
                    connection, domain="session",
                    source_event_id=event_cursor.lastrowid,
                    payload={"session_id": lease.session_id, "principal_id": lease.principal_id,
                             "event_type": "SESSION_REGISTERED", "event_time": now,
                             "lease_digest": digest, "detail": None},
                )
                connection.commit()
            except sqlite3.IntegrityError as error:
                connection.rollback()
                if "UNIQUE constraint failed: runtime_sessions.session_id" in str(error):
                    raise ValueError("Runtime session ID has already been registered.") from None
                raise
            except Exception:
                connection.rollback()
                raise

    def is_active(self, *, session_id: str, principal_id: str) -> bool:
        if any(not isinstance(value, str) or not value.strip()
               for value in (session_id, principal_id)):
            return False
        now = self._current_time()
        with self._connect(isolation_level=None) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT principal_id, expires_at, state, authority_epoch FROM runtime_sessions WHERE session_id=?",
                    (session_id,),
                ).fetchone()
                if row is None or row[0] != principal_id or row[2] != "ACTIVE":
                    connection.rollback()
                    return False
                epoch_row = connection.execute(
                    "SELECT authority_epoch FROM principal_authority_epochs WHERE principal_id=?",
                    (principal_id,),
                ).fetchone()
                if epoch_row is None or int(row[3]) != int(epoch_row[0]):
                    connection.rollback()
                    return False
                if int(row[1]) <= now:
                    cursor = connection.execute(
                        "UPDATE runtime_sessions SET state='EXPIRED' WHERE session_id=? AND state='ACTIVE'",
                        (session_id,),
                    )
                    if cursor.rowcount == 1:
                        event_cursor = connection.execute(
                            "INSERT INTO runtime_session_events(session_id, principal_id, event_type, "
                            "event_time, lease_digest, detail) "
                            "SELECT session_id, principal_id, 'SESSION_EXPIRED', ?, lease_digest, NULL "
                            "FROM runtime_sessions WHERE session_id=?",
                            (now, session_id),
                        )
                        self._append_audit_chain_event(
                            connection, domain="session",
                            source_event_id=event_cursor.lastrowid,
                            payload={"session_id": session_id, "principal_id": row[0],
                                     "event_type": "SESSION_EXPIRED", "event_time": now,
                                     "lease_digest": connection.execute(
                                         "SELECT lease_digest FROM runtime_sessions WHERE session_id=?",
                                         (session_id,),
                                     ).fetchone()[0], "detail": None},
                        )
                    connection.commit()
                    self._notify_terminal(session_id=session_id, event="EXPIRED")
                    return False
                connection.commit()
                return True
            except Exception:
                connection.rollback()
                raise

    def assert_active(self, *, session_id: str, principal_id: str) -> None:
        if not self.is_active(session_id=session_id, principal_id=principal_id):
            raise PermissionError("Runtime session is unknown, expired, revoked, or bound to another Principal.")

    def revoke(self, *, session_id: str, reason: str) -> bool:
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id is required.")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("A non-empty revocation reason is required.")
        now = self._current_time()
        with self._connect(isolation_level=None) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                cursor = connection.execute(
                    "UPDATE runtime_sessions SET state='REVOKED', revocation_reason=? "
                    "WHERE session_id=? AND state='ACTIVE'",
                    (reason, session_id),
                )
                if cursor.rowcount == 1:
                    event_cursor = connection.execute(
                        "INSERT INTO runtime_session_events(session_id, principal_id, event_type, "
                        "event_time, lease_digest, detail) "
                        "SELECT session_id, principal_id, 'SESSION_REVOKED', ?, lease_digest, ? "
                        "FROM runtime_sessions WHERE session_id=?",
                        (now, reason, session_id),
                    )
                    session_row = connection.execute(
                        "SELECT principal_id, lease_digest FROM runtime_sessions WHERE session_id=?",
                        (session_id,),
                    ).fetchone()
                    self._append_audit_chain_event(
                        connection, domain="session",
                        source_event_id=event_cursor.lastrowid,
                        payload={"session_id": session_id, "principal_id": session_row[0],
                                 "event_type": "SESSION_REVOKED", "event_time": now,
                                 "lease_digest": session_row[1], "detail": reason},
                    )
                connection.commit()
                revoked = cursor.rowcount == 1
                if revoked:
                    self._notify_terminal(session_id=session_id, event="REVOKED")
                return revoked
            except Exception:
                connection.rollback()
                raise



    def initialize_principal(self, *, principal_id: str) -> int:
        """Create an epoch-zero ledger entry if absent; return its current epoch."""
        if not isinstance(principal_id, str) or not principal_id.strip() or principal_id != principal_id.strip():
            raise ValueError("principal_id must be a normalized non-empty string.")
        now = self._current_time()
        with self._connect(isolation_level=None) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute(
                    "INSERT OR IGNORE INTO principal_authority_epochs(principal_id, authority_epoch, updated_at) VALUES (?, 0, ?)",
                    (principal_id, now),
                )
                row = connection.execute(
                    "SELECT authority_epoch FROM principal_authority_epochs WHERE principal_id=?",
                    (principal_id,),
                ).fetchone()
                if row is None:
                    raise RuntimeError("Principal authority epoch initialization failed.")
                connection.commit()
                return int(row[0])
            except Exception:
                connection.rollback()
                raise

    def authority_epoch(self, *, principal_id: str) -> int:
        """Return the current durable Principal authority epoch."""
        if not isinstance(principal_id, str) or not principal_id.strip():
            raise ValueError("principal_id is required.")
        with self._connect() as connection:
            row = connection.execute("SELECT authority_epoch FROM principal_authority_epochs WHERE principal_id=?",
                                     (principal_id,)).fetchone()
        if row is None:
            raise PermissionError("Principal authority epoch is not initialized.")
        return int(row[0])

    def revoke_principal(self, *, principal_id: str, reason: str) -> int:
        """Atomically advance a Principal-wide epoch and append its immutable audit event."""
        if not isinstance(principal_id, str) or not principal_id.strip():
            raise ValueError("principal_id is required.")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("A non-empty Principal revocation reason is required.")
        now = self._current_time()
        with self._connect(isolation_level=None) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute(
                    "INSERT OR IGNORE INTO principal_authority_epochs(principal_id, authority_epoch, updated_at) VALUES (?, 0, ?)",
                    (principal_id, now),
                )
                row = connection.execute("SELECT authority_epoch FROM principal_authority_epochs WHERE principal_id=?",
                                         (principal_id,)).fetchone()
                if row is None:
                    raise RuntimeError("Principal authority epoch ledger is unavailable.")
                previous = int(row[0])
                current = previous + 1
                cursor = connection.execute(
                    "UPDATE principal_authority_epochs SET authority_epoch=?, updated_at=? WHERE principal_id=? AND authority_epoch=?",
                    (current, now, principal_id, previous),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("Principal authority epoch changed unexpectedly.")
                event_cursor = connection.execute(
                    "INSERT INTO principal_authority_events(principal_id, previous_epoch, new_epoch, event_time, reason) VALUES (?, ?, ?, ?, ?)",
                    (principal_id, previous, current, now, reason),
                )
                self._append_audit_chain_event(
                    connection, domain="authority",
                    source_event_id=event_cursor.lastrowid,
                    payload={"principal_id": principal_id, "previous_epoch": previous,
                             "new_epoch": current, "event_time": now, "reason": reason},
                )
                connection.commit()
                return current
            except Exception:
                connection.rollback()
                raise

    def list_principal_authority_events(self, *, principal_id: str) -> list[dict[str, object]]:
        if not isinstance(principal_id, str) or not principal_id.strip():
            raise ValueError("principal_id is required.")
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT event_id, principal_id, previous_epoch, new_epoch, event_time, reason "
                "FROM principal_authority_events WHERE principal_id=? ORDER BY event_id",
                (principal_id,),
            ).fetchall()
        return [dict(row) for row in rows]


    @property
    def database(self) -> str:
        """Return the authoritative SQLite database path used by this registry."""
        return self._database

    def current_time(self) -> int:
        """Expose the registry's validated clock for same-transaction liveness checks."""
        return self._current_time()

    def session_authority_epoch(self, *, session_id: str, principal_id: str) -> int:
        """Return the epoch embedded in a registered session after verifying its binding."""
        self.assert_active(session_id=session_id, principal_id=principal_id)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT authority_epoch FROM runtime_sessions WHERE session_id=? AND principal_id=?",
                (session_id, principal_id),
            ).fetchone()
        if row is None:
            raise PermissionError("Runtime session authority binding is unavailable.")
        return int(row[0])

    def list_events(self, *, session_id: str) -> list[dict[str, object]]:
        """Return the append-only local lifecycle audit trail for one session."""
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id is required.")
        with self._connect() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT event_id, session_id, principal_id, event_type, event_time, "
                "lease_digest, detail FROM runtime_session_events "
                "WHERE session_id=? ORDER BY event_id",
                (session_id,),
            ).fetchall()
        return [dict(row) for row in rows]
