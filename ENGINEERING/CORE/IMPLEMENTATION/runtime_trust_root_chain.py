"""Cross-signed, append-only trust-root transition chain for BRAHMA Runtime."""
from __future__ import annotations

from dataclasses import dataclass
import base64
import hashlib
import json
import sqlite3
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey


def _raw_key(value: bytes) -> Ed25519PublicKey:
    if not isinstance(value, bytes) or len(value) != 32:
        raise ValueError("Trust roots must be raw Ed25519 public keys.")
    return Ed25519PublicKey.from_public_bytes(value)


@dataclass(frozen=True, slots=True)
class TrustRootTransition:
    sequence: int
    previous_root_sha256: str
    new_root_public_key: bytes
    effective_at: int
    recorded_at: int

    def canonical_bytes(self) -> bytes:
        if (isinstance(self.sequence, bool) or not isinstance(self.sequence, int) or self.sequence < 1
                or not isinstance(self.previous_root_sha256, str)
                or len(self.previous_root_sha256) != 64
                or isinstance(self.effective_at, bool) or not isinstance(self.effective_at, int)
                or isinstance(self.recorded_at, bool) or not isinstance(self.recorded_at, int)):
            raise ValueError("Trust-root transition fields are invalid.")
        _raw_key(self.new_root_public_key)
        try:
            int(self.previous_root_sha256, 16)
        except ValueError as error:
            raise ValueError("Previous root digest must be hexadecimal SHA-256.") from error
        return json.dumps({
            "schema_version": 1, "sequence": self.sequence,
            "previous_root_sha256": self.previous_root_sha256,
            "new_root_public_key": base64.b64encode(self.new_root_public_key).decode("ascii"),
            "effective_at": self.effective_at, "recorded_at": self.recorded_at,
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")


class TrustRootTransitionChain:
    """Pinned-genesis trust chain; transitions require old-root authorization and new-root possession."""

    def __init__(self, *, database: str | Path, bootstrap_root_public_key: bytes):
        _raw_key(bootstrap_root_public_key)
        self._database = str(database)
        self._bootstrap = bootstrap_root_public_key
        Path(self._database).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self._database) as connection:
            existing = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='trust_root_transitions'"
            ).fetchone() is not None
            connection.execute("""
                CREATE TABLE IF NOT EXISTS trust_root_transitions (
                    sequence INTEGER PRIMARY KEY,
                    previous_root_sha256 TEXT NOT NULL,
                    new_root_public_key BLOB NOT NULL,
                    effective_at INTEGER NOT NULL,
                    recorded_at INTEGER NOT NULL,
                    payload BLOB NOT NULL,
                    old_root_signature BLOB NOT NULL,
                    new_root_signature BLOB NOT NULL,
                    transition_sha256 TEXT NOT NULL UNIQUE
                )
            """)
            if not existing:
                for action in ("UPDATE", "DELETE"):
                    connection.execute(f"""
                        CREATE TRIGGER trust_root_transitions_no_{action.lower()}
                        BEFORE {action} ON trust_root_transitions BEGIN
                            SELECT RAISE(ABORT, 'trust-root transition history is immutable');
                        END
                    """)

    @property
    def bootstrap_root_public_key(self) -> bytes:
        return self._bootstrap

    @staticmethod
    def root_digest(public_key: bytes) -> str:
        _raw_key(public_key)
        return hashlib.sha256(public_key).hexdigest()

    @staticmethod
    def _transition_digest(payload: bytes, old_signature: bytes, new_signature: bytes) -> str:
        return hashlib.sha256(
            payload + b"\x00" + old_signature + b"\x00" + new_signature
        ).hexdigest()

    def current_root(self) -> bytes:
        self.verify_integrity()
        with sqlite3.connect(self._database) as connection:
            row = connection.execute(
                "SELECT new_root_public_key FROM trust_root_transitions ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
        return self._bootstrap if row is None else bytes(row[0])

    def root_for_timestamp(self, timestamp: int) -> bytes:
        """Resolve the root authorized at a signed record's trusted timestamp."""
        if isinstance(timestamp, bool) or not isinstance(timestamp, int):
            raise ValueError("Trust-root lookup timestamp must be an integer.")
        self.verify_integrity()
        with sqlite3.connect(self._database) as connection:
            row = connection.execute(
                "SELECT new_root_public_key FROM trust_root_transitions "
                "WHERE effective_at <= ? ORDER BY sequence DESC LIMIT 1",
                (timestamp,),
            ).fetchone()
        return self._bootstrap if row is None else bytes(row[0])

    def verify_signature(self, *, payload: bytes, signature: bytes, signed_at: int) -> None:
        """Verify a root-authorized record against the root active at signed_at."""
        try:
            _raw_key(self.root_for_timestamp(signed_at)).verify(signature, payload)
        except InvalidSignature as error:
            raise ValueError("Trust-root chain signature verification failed.") from error

    def append_transition(self, *, transition: TrustRootTransition,
                          old_root_signature: bytes, new_root_signature: bytes) -> str:
        payload = transition.canonical_bytes()
        with sqlite3.connect(self._database, timeout=10.0) as connection:
            self._verify_connection(connection)
            previous = connection.execute(
                "SELECT sequence, new_root_public_key, effective_at, recorded_at "
                "FROM trust_root_transitions ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            current_root = self._bootstrap if previous is None else bytes(previous[1])
            expected_sequence = 1 if previous is None else previous[0] + 1
            previous_effective = -1 if previous is None else previous[2]
            previous_recorded = -1 if previous is None else previous[3]
            if transition.sequence != expected_sequence:
                raise ValueError("Trust-root transition sequence must be contiguous.")
            if transition.previous_root_sha256 != self.root_digest(current_root):
                raise ValueError("Trust-root transition does not extend the current root.")
            if transition.effective_at <= previous_effective or transition.recorded_at < previous_recorded:
                raise ValueError("Trust-root transition times must be monotonic.")
            try:
                _raw_key(current_root).verify(old_root_signature, payload)
                _raw_key(transition.new_root_public_key).verify(new_root_signature, payload)
            except (InvalidSignature, TypeError, ValueError) as error:
                raise ValueError("Trust-root transition cross-signature is invalid.") from error
            digest = self._transition_digest(payload, old_root_signature, new_root_signature)
            connection.execute(
                "INSERT INTO trust_root_transitions "
                "(sequence,previous_root_sha256,new_root_public_key,effective_at,recorded_at,"
                "payload,old_root_signature,new_root_signature,transition_sha256) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (transition.sequence, transition.previous_root_sha256,
                 transition.new_root_public_key, transition.effective_at,
                 transition.recorded_at, payload, old_root_signature,
                 new_root_signature, digest),
            )
        return digest

    def verify_integrity(self) -> None:
        with sqlite3.connect(self._database) as connection:
            self._verify_connection(connection)

    def _verify_connection(self, connection) -> None:
        check = connection.execute("PRAGMA quick_check").fetchall()
        triggers = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger'"
        )}
        if check != [("ok",)]:
            raise RuntimeError("Trust-root transition database integrity check failed.")
        required = {"trust_root_transitions_no_update", "trust_root_transitions_no_delete"}
        if not required <= triggers:
            raise RuntimeError("Trust-root transition immutability triggers are missing.")
        rows = connection.execute(
            "SELECT sequence,previous_root_sha256,new_root_public_key,effective_at,recorded_at,"
            "payload,old_root_signature,new_root_signature,transition_sha256 "
            "FROM trust_root_transitions ORDER BY sequence"
        ).fetchall()
        current = self._bootstrap
        last_effective = last_recorded = -1
        for expected, row in enumerate(rows, 1):
            sequence, previous_digest, new_root, effective, recorded, payload, old_sig, new_sig, digest = row
            transition = TrustRootTransition(
                sequence, previous_digest, bytes(new_root), effective, recorded,
            )
            canonical = transition.canonical_bytes()
            if sequence != expected or previous_digest != self.root_digest(current):
                raise RuntimeError("Trust-root transition chain sequence or predecessor is invalid.")
            if effective <= last_effective or recorded < last_recorded:
                raise RuntimeError("Trust-root transition timestamps are not monotonic.")
            if canonical != payload:
                raise RuntimeError("Trust-root transition row differs from its signed payload.")
            try:
                _raw_key(current).verify(bytes(old_sig), bytes(payload))
                _raw_key(bytes(new_root)).verify(bytes(new_sig), bytes(payload))
            except (InvalidSignature, TypeError, ValueError) as error:
                raise RuntimeError("Trust-root transition signature verification failed.") from error
            if digest != self._transition_digest(bytes(payload), bytes(old_sig), bytes(new_sig)):
                raise RuntimeError("Trust-root transition digest is invalid.")
            current = bytes(new_root)
            last_effective, last_recorded = effective, recorded
