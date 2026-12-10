"""TSA key lifecycle and PostgreSQL-backed remote nonce anti-replay adapter."""
from __future__ import annotations

from dataclasses import dataclass
import json
import sqlite3
from pathlib import Path
from typing import Callable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .runtime_audit_key_registry import AuditSigningKeyRecord, AuditSigningKeyRegistry


@dataclass(frozen=True, slots=True)
class TimestampAuthorityKey:
    authority_id: str
    version: int
    public_key: bytes
    valid_from: int
    valid_until: int
    action: str
    recorded_at: int

    def to_audit_record(self) -> AuditSigningKeyRecord:
        return AuditSigningKeyRecord(
            key_id=self.authority_id,
            version=self.version,
            public_key=self.public_key,
            valid_from=self.valid_from,
            valid_until=self.valid_until,
            action=self.action,
            recorded_at=self.recorded_at,
        )


@dataclass(frozen=True, slots=True)
class TimestampAuthorityKeyCompromise:
    """Root-authorized emergency distrust event for one TSA key version."""

    authority_id: str
    version: int
    compromised_at: int
    reason_code: str
    historical_policy: str = "REJECT_ALL"
    effective_at: int | None = None

    def canonical_bytes(self) -> bytes:
        if (not isinstance(self.authority_id, str) or not self.authority_id.strip()
                or isinstance(self.version, bool) or not isinstance(self.version, int)
                or self.version < 1
                or isinstance(self.compromised_at, bool) or not isinstance(self.compromised_at, int)
                or not isinstance(self.reason_code, str) or not self.reason_code.strip()
                or len(self.reason_code) > 64
                or self.historical_policy not in {"REJECT_ALL", "PRESERVE_PRE_COMPROMISE"}):
            raise ValueError("TSA compromise record fields are invalid.")
        if self.historical_policy == "REJECT_ALL" and self.effective_at is not None:
            raise ValueError("REJECT_ALL policy must not define an effective_at timestamp.")
        if self.historical_policy == "PRESERVE_PRE_COMPROMISE":
            if (isinstance(self.effective_at, bool) or not isinstance(self.effective_at, int)
                    or self.effective_at > self.compromised_at):
                raise ValueError("Historical preservation requires an effective_at no later than compromised_at.")
        return json.dumps({
            "schema_version": 2, "authority_id": self.authority_id,
            "key_version": self.version, "compromised_at": self.compromised_at,
            "reason_code": self.reason_code, "historical_policy": self.historical_policy,
            "effective_at": self.effective_at,
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")


class TimestampAuthorityKeyRegistry:
    """TSA lifecycle facade with root-signed emergency compromise quarantine."""

    def __init__(self, *, database, root_public_key: bytes,
                 clock: Callable[[], int] | None = None,
                 trust_root_chain=None,
                 root_signature_timestamp_resolver: Callable[[bytes, bytes, int], int] | None = None) -> None:
        self._registry = AuditSigningKeyRegistry(
            database=database, root_public_key=root_public_key, clock=clock,
            trust_root_chain=trust_root_chain,
            root_signature_timestamp_resolver=root_signature_timestamp_resolver,
        )
        if not isinstance(root_public_key, bytes) or len(root_public_key) != 32:
            raise ValueError("A raw Ed25519 trust-root public key is required.")
        self._root = Ed25519PublicKey.from_public_bytes(root_public_key)
        self._trust_root_chain = trust_root_chain
        self._root_timestamp_resolver = root_signature_timestamp_resolver
        self._database = str(database)
        with sqlite3.connect(self._database) as connection:
            existing = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tsa_key_compromise_events'"
            ).fetchone() is not None
            connection.execute("""
                CREATE TABLE IF NOT EXISTS tsa_key_compromise_events (
                    authority_id TEXT NOT NULL,
                    key_version INTEGER NOT NULL,
                    compromised_at INTEGER NOT NULL,
                    reason_code TEXT NOT NULL,
                    historical_policy TEXT NOT NULL DEFAULT 'REJECT_ALL',
                    effective_at INTEGER,
                    payload BLOB NOT NULL,
                    root_signature BLOB NOT NULL,
                    PRIMARY KEY(authority_id, key_version)
                )
            """)
            columns = {row[1] for row in connection.execute(
                "PRAGMA table_info(tsa_key_compromise_events)"
            )}
            if "historical_policy" not in columns:
                connection.execute(
                    "ALTER TABLE tsa_key_compromise_events ADD COLUMN "
                    "historical_policy TEXT NOT NULL DEFAULT 'REJECT_ALL'"
                )
            if "effective_at" not in columns:
                connection.execute(
                    "ALTER TABLE tsa_key_compromise_events ADD COLUMN effective_at INTEGER"
                )
            # Existing-ledger trigger absence is evidence, not a migration
            # opportunity. verify_integrity() must report it without repair.
            if not existing:
                for action in ("UPDATE", "DELETE"):
                    connection.execute(f"""
                        CREATE TRIGGER tsa_key_compromise_no_{action.lower()}
                        BEFORE {action} ON tsa_key_compromise_events BEGIN
                            SELECT RAISE(ABORT, 'TSA compromise history is immutable');
                        END
                    """)

    @property
    def trust_root_chain(self):
        """Configured trust-root chain, or None in legacy pinned-root mode."""
        return self._trust_root_chain

    def register(self, *, record: TimestampAuthorityKey, root_signature: bytes) -> None:
        if record.action != "REGISTER":
            raise ValueError("TSA key registration requires REGISTER action.")
        self._registry.register_key(
            record=record.to_audit_record(), root_signature=root_signature,
        )

    def revoke(self, *, record: TimestampAuthorityKey, root_signature: bytes) -> None:
        if record.action != "REVOKE":
            raise ValueError("TSA key revocation requires REVOKE action.")
        self._registry.revoke_key(
            record=record.to_audit_record(), root_signature=root_signature,
        )

    def resolve_public_key(self, *, authority_id: str, now: int | None = None) -> bytes:
        return self._registry.resolve_public_key(key_id=authority_id, now=now)

    def compromise(self, *, record: TimestampAuthorityKeyCompromise,
                   root_signature: bytes) -> None:
        """Permanently quarantine a key version after suspected/confirmed compromise."""
        payload = record.canonical_bytes()
        self._verify_root_payload(
            payload, root_signature, record.compromised_at,
            error_message="TSA compromise root authorization is invalid.",
        )
        with sqlite3.connect(self._database) as connection:
            known = connection.execute(
                "SELECT 1 FROM audit_signing_key_events "
                "WHERE key_id=? AND key_version=? AND action='REGISTER'",
                (record.authority_id, record.version),
            ).fetchone()
            if known is None:
                raise ValueError("Cannot quarantine an unknown TSA key version.")
            connection.execute(
                "INSERT INTO tsa_key_compromise_events "
                "(authority_id,key_version,compromised_at,reason_code,historical_policy,"
                "effective_at,payload,root_signature) VALUES (?,?,?,?,?,?,?,?)",
                (record.authority_id, record.version, record.compromised_at,
                 record.reason_code, record.historical_policy, record.effective_at,
                 payload, root_signature),
            )

    def verify_attestation(self, *, authority_id: str, version: int,
                           signed_at: int, payload: bytes, signature: bytes) -> None:
        with sqlite3.connect(self._database) as connection:
            row = connection.execute(
                "SELECT historical_policy,effective_at,payload,root_signature "
                "FROM tsa_key_compromise_events WHERE authority_id=? AND key_version=?",
                (authority_id, version),
            ).fetchone()
        if row is not None:
            self._verify_root_payload(
                bytes(row[2]), bytes(row[3]), row[0] if False else self._recorded_time_from_payload(bytes(row[2])),
                error_message="TSA compromise registry authorization is invalid.",
                runtime_error=True,
            )
            if row[0] == "REJECT_ALL" or signed_at >= row[1]:
                raise ValueError("TSA key version is quarantined due to compromise.")
            # Historical preservation is permitted only before the root-authorized
            # effective compromise time; normal key validity/revocation checks still apply.
        self._registry.verify_checkpoint_signature(
            key_id=authority_id, version=version, signed_at=signed_at,
            payload=payload, signature=signature,
        )

    def _recorded_time_from_payload(self, payload: bytes) -> int:
        try:
            decoded = json.loads(payload.decode("utf-8"))
            value = decoded.get("compromised_at")
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError
            return value
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError, AttributeError) as error:
            raise RuntimeError("TSA compromise record has no valid timestamp metadata.") from error

    def _verify_root_payload(self, payload: bytes, signature: bytes, recorded_at: int,
                             *, error_message: str, runtime_error: bool = False) -> None:
        try:
            if self._trust_root_chain is not None:
                trusted_at = self._root_timestamp_resolver(payload, signature, recorded_at)
                if isinstance(trusted_at, bool) or not isinstance(trusted_at, int):
                    raise ValueError("Trusted root-signature timestamp resolver returned an invalid time.")
                self._trust_root_chain.verify_signature(
                    payload=payload, signature=signature, signed_at=trusted_at,
                )
            else:
                self._root.verify(signature, payload)
        except (InvalidSignature, TypeError, ValueError) as error:
            exception = RuntimeError if runtime_error else ValueError
            raise exception(error_message) from error

    def verify_integrity(self) -> None:
        self._registry.verify_integrity()
        with sqlite3.connect(self._database) as connection:
            rows = connection.execute(
                "SELECT authority_id,key_version,compromised_at,reason_code,"
                "historical_policy,effective_at,payload,root_signature "
                "FROM tsa_key_compromise_events"
            ).fetchall()
            triggers = {row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            )}
        if not {"tsa_key_compromise_no_update", "tsa_key_compromise_no_delete"} <= triggers:
            raise RuntimeError("TSA compromise history immutability triggers are missing.")
        for authority_id, version, compromised_at, reason_code, historical_policy, effective_at, payload, signature in rows:
            record = TimestampAuthorityKeyCompromise(
                authority_id, version, compromised_at, reason_code,
                historical_policy, effective_at,
            )
            try:
                decoded = json.loads(bytes(payload).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise RuntimeError("TSA compromise registry payload is not valid JSON.") from error
            if decoded.get("schema_version") == 1:
                # Preserve verification of immutable records written before the
                # historical-policy fields were introduced. Migrated columns
                # default to REJECT_ALL, so legacy records remain fail-closed.
                legacy_payload = json.dumps({
                    "schema_version": 1, "authority_id": authority_id,
                    "key_version": version, "compromised_at": compromised_at,
                    "reason_code": reason_code,
                }, sort_keys=True, separators=(",", ":")).encode("utf-8")
                if legacy_payload != bytes(payload) or historical_policy != "REJECT_ALL" or effective_at is not None:
                    raise RuntimeError("Legacy TSA compromise record migration is inconsistent.")
            elif decoded.get("schema_version") == 2:
                if record.canonical_bytes() != bytes(payload):
                    raise RuntimeError("TSA compromise registry row does not match its signed record.")
            else:
                raise RuntimeError("Unsupported TSA compromise record schema version.")
            self._verify_root_payload(
                bytes(payload), bytes(signature), compromised_at,
                error_message="TSA compromise registry root signature is invalid.",
                runtime_error=True,
            )


class PostgreSQLTimestampNonceReplayStore:
    """Remote nonce store using PostgreSQL unique constraints and atomic INSERT.

    Supply a trusted connection factory (for example psycopg.connect configured
    with TLS certificate verification). The table must be provisioned with a
    primary key on (authority_id, nonce). No driver is imported by this module.
    """

    def __init__(self, *, connection_factory: Callable[[], object],
                 table_name: str = "brahma_timestamp_nonces") -> None:
        if not callable(connection_factory):
            raise TypeError("connection_factory must be callable.")
        if (not isinstance(table_name, str) or not table_name.isidentifier()):
            raise ValueError("table_name must be a simple SQL identifier.")
        self._connect = connection_factory
        self._table = table_name
        # Runtime credentials are intentionally not used for schema migration.
        # Provision the table with a separate deployment/migration identity.

    def consume(self, *, authority_id: str, nonce: str, consumed_at: int) -> None:
        if not isinstance(authority_id, str) or not authority_id.strip():
            raise ValueError("authority_id is required.")
        if not isinstance(nonce, str) or not nonce.strip():
            raise ValueError("nonce is required.")
        if isinstance(consumed_at, bool) or not isinstance(consumed_at, int):
            raise TypeError("consumed_at must be an integer Unix timestamp.")
        connection = self._connect()
        try:
            cursor = connection.cursor()
            cursor.execute(
                f"INSERT INTO {self._table} (authority_id, nonce, consumed_at) "
                "VALUES (%s, %s, %s) "
                "ON CONFLICT (authority_id, nonce) DO NOTHING RETURNING nonce",
                (authority_id, nonce, consumed_at),
            )
            if cursor.fetchone() is None:
                raise ValueError("Timestamp attestation nonce replay detected.")
            connection.commit()
        except Exception:
            # The explicit ON CONFLICT target handles only the nonce uniqueness
            # constraint. Every other database error must remain distinguishable.
            connection.rollback()
            raise
        finally:
            connection.close()
