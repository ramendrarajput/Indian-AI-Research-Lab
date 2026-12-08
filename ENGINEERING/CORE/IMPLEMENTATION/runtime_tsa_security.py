"""TSA key lifecycle and PostgreSQL-backed remote nonce anti-replay adapter."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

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


class TimestampAuthorityKeyRegistry:
    """TSA-specific lifecycle facade backed by the root-signed immutable registry."""

    def __init__(self, *, database, root_public_key: bytes,
                 clock: Callable[[], int] | None = None) -> None:
        self._registry = AuditSigningKeyRegistry(
            database=database, root_public_key=root_public_key, clock=clock,
        )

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

    def verify_attestation(self, *, authority_id: str, version: int,
                           signed_at: int, payload: bytes, signature: bytes) -> None:
        self._registry.verify_checkpoint_signature(
            key_id=authority_id, version=version, signed_at=signed_at,
            payload=payload, signature=signature,
        )

    def verify_integrity(self) -> None:
        self._registry.verify_integrity()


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
        connection = self._connect()
        try:
            cursor = connection.cursor()
            cursor.execute(
                f"CREATE TABLE IF NOT EXISTS {self._table} ("
                "authority_id TEXT NOT NULL, nonce TEXT NOT NULL, "
                "consumed_at BIGINT NOT NULL, PRIMARY KEY(authority_id, nonce))"
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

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
        except Exception as error:
            connection.rollback()
            # PostgreSQL unique_violation. Do not disguise network, permission,
            # timeout, or other storage failures as replay.
            if getattr(error, "sqlstate", None) == "23505":
                raise ValueError("Timestamp attestation nonce replay detected.") from error
            raise
        finally:
            connection.close()
