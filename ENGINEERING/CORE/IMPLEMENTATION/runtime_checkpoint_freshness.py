"""Trusted timestamp attestation and freshness policy for Runtime audit checkpoints.

The timestamp authority key is deployment-pinned out of band. This module
provides cryptographic timestamp binding and optional durable nonce replay
protection; it is not a substitute for an independently operated TSA or
remote monotonic store.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import sqlite3
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


@dataclass(frozen=True, slots=True)
class CheckpointTimestampAttestation:
    authority_id: str
    checkpoint_hash: str
    timestamp: int
    nonce: str
    policy_version: int = 1
    key_version: int = 1

    def canonical_bytes(self) -> bytes:
        if (not isinstance(self.authority_id, str) or not self.authority_id.strip()
                or not isinstance(self.checkpoint_hash, str) or len(self.checkpoint_hash) != 64
                or any(ch not in "0123456789abcdef" for ch in self.checkpoint_hash)
                or isinstance(self.timestamp, bool) or not isinstance(self.timestamp, int)
                or not isinstance(self.nonce, str) or not self.nonce.strip()
                or isinstance(self.policy_version, bool) or self.policy_version != 1
                or isinstance(self.key_version, bool) or not isinstance(self.key_version, int)
                or self.key_version < 1):
            raise ValueError("Checkpoint timestamp attestation fields are invalid.")
        return json.dumps({
            "schema_version": 2, "authority_id": self.authority_id,
            "checkpoint_hash": self.checkpoint_hash, "timestamp": self.timestamp,
            "nonce": self.nonce, "policy_version": self.policy_version,
            "key_version": self.key_version,
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")


class TimestampNonceReplayStore:
    """Durably consume each TSA nonce once per authority using SQLite uniqueness."""

    def __init__(self, database: str | Path, *, busy_timeout_seconds: float = 10.0) -> None:
        if (isinstance(busy_timeout_seconds, bool)
                or not isinstance(busy_timeout_seconds, (int, float))
                or busy_timeout_seconds <= 0):
            raise ValueError("busy_timeout_seconds must be positive.")
        self._database = str(database)
        self._timeout = float(busy_timeout_seconds)
        Path(self._database).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS consumed_timestamp_nonces (
                    authority_id TEXT NOT NULL,
                    nonce TEXT NOT NULL,
                    consumed_at INTEGER NOT NULL,
                    PRIMARY KEY(authority_id, nonce)
                )
            """)

    def _connect(self):
        return sqlite3.connect(self._database, timeout=self._timeout, isolation_level=None)

    def consume(self, *, authority_id: str, nonce: str, consumed_at: int) -> None:
        if not isinstance(authority_id, str) or not authority_id.strip():
            raise ValueError("authority_id is required.")
        if not isinstance(nonce, str) or not nonce.strip():
            raise ValueError("nonce is required.")
        if isinstance(consumed_at, bool) or not isinstance(consumed_at, int):
            raise TypeError("consumed_at must be an integer Unix timestamp.")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute(
                    "INSERT INTO consumed_timestamp_nonces(authority_id, nonce, consumed_at) VALUES (?, ?, ?)",
                    (authority_id, nonce, consumed_at),
                )
                connection.commit()
            except sqlite3.IntegrityError as error:
                connection.rollback()
                raise ValueError("Timestamp attestation nonce replay detected.") from error
            except Exception:
                connection.rollback()
                raise


class RuntimeClockHighWaterMark:
    """Persist a local non-decreasing observed-time watermark."""

    def __init__(self, database: str | Path, *, tolerance_seconds: int = 0) -> None:
        if (isinstance(tolerance_seconds, bool) or not isinstance(tolerance_seconds, int)
                or tolerance_seconds < 0):
            raise ValueError("Clock rollback tolerance must be a non-negative integer.")
        self._database = str(database)
        self._tolerance = tolerance_seconds
        Path(self._database).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS runtime_clock_high_water (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    last_seen INTEGER NOT NULL
                )
            """)

    def observe(self, now: int) -> None:
        if isinstance(now, bool) or not isinstance(now, int):
            raise TypeError("Runtime clock must return an integer Unix timestamp.")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT last_seen FROM runtime_clock_high_water WHERE singleton=1"
            ).fetchone()
            if row is not None and now + self._tolerance < row[0]:
                raise RuntimeError("Runtime clock rollback detected.")
            if row is None:
                connection.execute(
                    "INSERT INTO runtime_clock_high_water(singleton,last_seen) VALUES(1,?)",
                    (now,),
                )
            elif now > row[0]:
                connection.execute(
                    "UPDATE runtime_clock_high_water SET last_seen=? WHERE singleton=1",
                    (now,),
                )

    def _connect(self):
        return sqlite3.connect(self._database, timeout=10.0, isolation_level=None)


class RuntimeCheckpointFreshnessVerifier:
    """Verify TSA attestation, checkpoint binding, freshness and replay status."""

    def __init__(self, *, authority_id: str, authority_public_key: bytes,
                 maximum_age_seconds: int, maximum_future_skew_seconds: int = 30,
                 clock_high_water: RuntimeClockHighWaterMark | None = None,
                 nonce_replay_store: TimestampNonceReplayStore | None = None,
                 authority_key_registry=None) -> None:
        if authority_key_registry is None and (not isinstance(authority_public_key, bytes) or len(authority_public_key) != 32):
            raise ValueError("A pinned Ed25519 timestamp-authority public key or trusted key registry is required.")
        if authority_key_registry is not None and not callable(getattr(authority_key_registry, "verify_attestation", None)):
            raise TypeError("authority_key_registry must implement verify_attestation().")
        if not isinstance(authority_id, str) or not authority_id.strip():
            raise ValueError("A trusted timestamp authority ID is required.")
        for name, value in (("maximum_age_seconds", maximum_age_seconds),
                            ("maximum_future_skew_seconds", maximum_future_skew_seconds)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer.")
        if maximum_age_seconds < 1:
            raise ValueError("maximum_age_seconds must be positive.")
        if nonce_replay_store is not None and not callable(getattr(nonce_replay_store, "consume", None)):
            raise TypeError("nonce_replay_store must implement consume().")
        self._authority_id = authority_id
        self._authority_key = Ed25519PublicKey.from_public_bytes(authority_public_key) if authority_public_key is not None else None
        self._authority_key_registry = authority_key_registry
        self._maximum_age = maximum_age_seconds
        self._future_skew = maximum_future_skew_seconds
        self._clock_high_water = clock_high_water
        self._nonce_replay_store = nonce_replay_store

    def assert_security_dependencies(self, *, authority_key_registry, nonce_replay_store) -> None:
        """Ensure RuntimeBuilder's configured trust and replay stores are the verifier's actual dependencies."""
        if authority_key_registry is None or nonce_replay_store is None:
            raise ValueError("Production freshness enforcement requires TSA key registry and remote nonce replay store.")
        if self._authority_key_registry is not authority_key_registry:
            raise ValueError("Freshness verifier is not bound to the configured TSA key registry.")
        if self._nonce_replay_store is not nonce_replay_store:
            raise ValueError("Freshness verifier is not bound to the configured nonce replay store.")

    @staticmethod
    def checkpoint_digest(checkpoint_payload: bytes, checkpoint_signature: bytes) -> str:
        if not isinstance(checkpoint_payload, bytes) or not isinstance(checkpoint_signature, bytes):
            raise TypeError("Checkpoint payload and signature must be bytes.")
        return hashlib.sha256(checkpoint_payload + checkpoint_signature).hexdigest()

    def verify(self, *, checkpoint_payload: bytes, checkpoint_signature: bytes,
               attestation: CheckpointTimestampAttestation,
               attestation_signature: bytes, now: int) -> None:
        if isinstance(now, bool) or not isinstance(now, int):
            raise TypeError("Verifier clock must return an integer Unix timestamp.")
        if self._clock_high_water is not None:
            self._clock_high_water.observe(now)
        if attestation.authority_id != self._authority_id:
            raise ValueError("Checkpoint timestamp authority is not trusted.")
        expected_hash = self.checkpoint_digest(checkpoint_payload, checkpoint_signature)
        if attestation.checkpoint_hash != expected_hash:
            raise ValueError("Timestamp attestation is not bound to this checkpoint.")
        try:
            if self._authority_key_registry is not None:
                self._authority_key_registry.verify_attestation(
                    authority_id=attestation.authority_id,
                    version=attestation.key_version,
                    signed_at=attestation.timestamp,
                    payload=attestation.canonical_bytes(),
                    signature=attestation_signature,
                )
            else:
                self._authority_key.verify(attestation_signature, attestation.canonical_bytes())
        except (InvalidSignature, TypeError, ValueError) as error:
            raise ValueError("Checkpoint timestamp attestation signature is invalid or its TSA key is not authorized.") from error
        if attestation.timestamp > now + self._future_skew:
            raise ValueError("Checkpoint timestamp is too far in the future.")
        if now - attestation.timestamp > self._maximum_age:
            raise ValueError("Checkpoint timestamp is stale.")
        if self._nonce_replay_store is not None:
            self._nonce_replay_store.consume(
                authority_id=attestation.authority_id,
                nonce=attestation.nonce,
                consumed_at=now,
            )
