"""Root-authorized append-only lifecycle registry for Runtime audit signing keys."""
from __future__ import annotations

from dataclasses import dataclass
import base64
import json
import sqlite3
from pathlib import Path
from typing import Callable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


@dataclass(frozen=True, slots=True)
class AuditSigningKeyRecord:
    key_id: str
    version: int
    public_key: bytes
    valid_from: int
    valid_until: int
    action: str
    recorded_at: int

    def canonical_bytes(self) -> bytes:
        if (not isinstance(self.key_id, str) or not self.key_id.strip()
                or self.key_id != self.key_id.strip()
                or isinstance(self.version, bool) or not isinstance(self.version, int)
                or self.version < 1 or self.action not in {"REGISTER", "REVOKE"}
                or any(isinstance(v, bool) or not isinstance(v, int)
                       for v in (self.valid_from, self.valid_until, self.recorded_at))):
            raise ValueError("Audit signing key record fields are invalid.")
        if self.action == "REGISTER" and (len(self.public_key) != 32 or self.valid_until <= self.valid_from):
            raise ValueError("Registered Ed25519 key or validity window is invalid.")
        if self.action == "REVOKE" and len(self.public_key) != 32:
            raise ValueError("Revocation must retain the revoked public key.")
        return json.dumps({
            "schema_version": 1, "key_id": self.key_id, "key_version": self.version,
            "public_key": base64.b64encode(self.public_key).decode("ascii"),
            "valid_from": self.valid_from, "valid_until": self.valid_until,
            "action": self.action, "recorded_at": self.recorded_at,
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")


class AuditSigningKeyRegistry:
    """Root-signed key lifecycle ledger; private keys never enter this component."""

    def __init__(self, *, database: str | Path, root_public_key: bytes,
                 clock: Callable[[], int] | None = None,
                 trust_root_chain=None,
                 root_signature_timestamp_resolver: Callable[[bytes, bytes, int], int] | None = None) -> None:
        if not isinstance(root_public_key, bytes) or len(root_public_key) != 32:
            raise ValueError("A raw Ed25519 trust-root public key is required.")
        self._root = Ed25519PublicKey.from_public_bytes(root_public_key)
        if (trust_root_chain is None) != (root_signature_timestamp_resolver is None):
            raise ValueError("Trust-root chain and trusted timestamp resolver must be configured together.")
        if trust_root_chain is not None and trust_root_chain.bootstrap_root_public_key != root_public_key:
            raise ValueError("Trust-root chain bootstrap root does not match configured root.")
        self._trust_root_chain = trust_root_chain
        self._root_timestamp_resolver = root_signature_timestamp_resolver
        self._clock = clock or __import__("time").time
        self._database = str(database)
        Path(self._database).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            existing = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit_signing_key_events'"
            ).fetchone() is not None
            connection.execute("""
                CREATE TABLE IF NOT EXISTS audit_signing_key_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    key_id TEXT NOT NULL, key_version INTEGER NOT NULL,
                    action TEXT NOT NULL CHECK(action IN ('REGISTER','REVOKE')),
                    public_key BLOB NOT NULL, valid_from INTEGER NOT NULL,
                    valid_until INTEGER NOT NULL, recorded_at INTEGER NOT NULL,
                    payload BLOB NOT NULL, root_signature BLOB NOT NULL,
                    UNIQUE(key_id, key_version, action)
                )
            """)
            # Never auto-repair a missing immutability trigger on an existing
            # ledger: its absence is tamper evidence and must remain observable.
            if not existing:
                for action in ("UPDATE", "DELETE"):
                    connection.execute(f"""
                        CREATE TRIGGER audit_signing_key_events_no_{action.lower()}
                        BEFORE {action} ON audit_signing_key_events BEGIN
                            SELECT RAISE(ABORT, 'audit signing key history is immutable');
                        END
                    """)

    @property
    def trust_root_chain(self):
        """Configured trust-root chain, or None in legacy pinned-root mode."""
        return self._trust_root_chain

    def register_key(self, *, record: AuditSigningKeyRecord, root_signature: bytes) -> None:
        if record.action != "REGISTER":
            raise ValueError("register_key requires a REGISTER record.")
        self._verify_root(record.canonical_bytes(), root_signature, record.recorded_at)
        with self._connect() as connection:
            previous = connection.execute(
                "SELECT key_version, action, recorded_at FROM audit_signing_key_events "
                "WHERE key_id=? ORDER BY event_id DESC LIMIT 1", (record.key_id,),
            ).fetchone()
            expected = previous[0] + 1 if previous else 1
            if previous and record.recorded_at < previous[2]:
                raise ValueError("Audit signing key lifecycle timestamps must be monotonic.")
            if record.version != expected:
                raise ValueError("Audit signing key version must increase monotonically.")
            if previous and previous[1] != "REVOKE":
                raise ValueError("An active audit signing key must be revoked before rotation.")
            self._append(connection, record, root_signature)

    def revoke_key(self, *, record: AuditSigningKeyRecord, root_signature: bytes) -> None:
        if record.action != "REVOKE":
            raise ValueError("revoke_key requires a REVOKE record.")
        self._verify_root(record.canonical_bytes(), root_signature, record.recorded_at)
        with self._connect() as connection:
            previous = connection.execute(
                "SELECT key_version, action, public_key, valid_from, valid_until, recorded_at "
                "FROM audit_signing_key_events WHERE key_id=? ORDER BY event_id DESC LIMIT 1",
                (record.key_id,),
            ).fetchone()
            if (previous is None or previous[0] != record.version or previous[1] != "REGISTER"
                    or bytes(previous[2]) != record.public_key
                    or previous[3] != record.valid_from or previous[4] != record.valid_until):
                raise ValueError("Only the currently registered key version can be revoked.")
            if record.recorded_at < previous[5]:
                raise ValueError("Audit signing key lifecycle timestamps must be monotonic.")
            self._append(connection, record, root_signature)

    def resolve_public_key(self, *, key_id: str, now: int | None = None) -> bytes:
        moment = self._now() if now is None else now
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT key_version, action, public_key, valid_from, valid_until, recorded_at, payload, root_signature "
                "FROM audit_signing_key_events WHERE key_id=? ORDER BY event_id", (key_id,),
            ).fetchall()
        if not rows:
            raise ValueError("Unknown Runtime audit signing key.")
        for row in rows:
            self._verify_root(row[6], row[7], row[5])
            reconstructed = AuditSigningKeyRecord(
                key_id, row[0], bytes(row[2]), row[3], row[4], row[1], row[5]
            ).canonical_bytes()
            if reconstructed != row[6]:
                raise RuntimeError("Audit signing key registry row does not match its root-signed record.")
        latest = rows[-1]
        if latest[1] != "REGISTER":
            raise ValueError("Runtime audit signing key is revoked.")
        if moment < latest[3] or moment >= latest[4]:
            raise ValueError("Runtime audit signing key is outside its validity window.")
        return bytes(latest[2])

    def verify_checkpoint_signature(
        self, *, key_id: str, version: int, signed_at: int,
        payload: bytes, signature: bytes,
    ) -> None:
        """Verify a checkpoint using its root-authorized key version.

        Historical verification is permitted only when the checkpoint timestamp
        falls within that key's validity window and strictly before any revocation.
        """
        if (not isinstance(key_id, str) or not key_id.strip()
                or isinstance(version, bool) or not isinstance(version, int) or version < 1
                or isinstance(signed_at, bool) or not isinstance(signed_at, int)):
            raise ValueError("Checkpoint signing key reference is invalid.")
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT key_version, action, public_key, valid_from, valid_until, "
                "recorded_at, payload, root_signature FROM audit_signing_key_events "
                "WHERE key_id=? AND key_version=? ORDER BY event_id",
                (key_id, version),
            ).fetchall()
        if not rows:
            raise ValueError("Checkpoint references an unknown audit signing key version.")
        for row in rows:
            self._verify_root(row[6], row[7], row[5])
            reconstructed = AuditSigningKeyRecord(
                key_id, row[0], bytes(row[2]), row[3], row[4], row[1], row[5]
            ).canonical_bytes()
            if reconstructed != row[6]:
                raise RuntimeError("Audit signing key registry row does not match its root-signed record.")
        registered = rows[0]
        if registered[1] != "REGISTER":
            raise ValueError("Checkpoint signing key lifecycle is invalid.")
        if signed_at < registered[3] or signed_at >= registered[4] or signed_at < registered[5]:
            raise ValueError("Checkpoint timestamp is outside the signing key validity window.")
        if len(rows) > 1:
            revoked = rows[-1]
            if revoked[1] == "REVOKE" and signed_at >= revoked[5]:
                raise ValueError("Checkpoint was signed after its key was revoked.")
        try:
            Ed25519PublicKey.from_public_bytes(bytes(registered[2])).verify(signature, payload)
        except (InvalidSignature, TypeError, ValueError) as error:
            raise ValueError("Checkpoint signature does not match its registered key version.") from error

    def verify_integrity(self) -> None:
        with self._connect() as connection:
            check = connection.execute("PRAGMA quick_check").fetchall()
            rows = connection.execute(
                "SELECT key_id,key_version,action,public_key,valid_from,valid_until,"
                "recorded_at,payload,root_signature FROM audit_signing_key_events ORDER BY event_id"
            ).fetchall()
            triggers = {r[0] for r in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            )}
        if check != [("ok",)]:
            raise RuntimeError("Audit signing key registry integrity check failed.")
        if not {"audit_signing_key_events_no_update", "audit_signing_key_events_no_delete"} <= triggers:
            raise RuntimeError("Audit signing key registry immutability triggers are missing.")
        versions: dict[str, int] = {}
        actions: dict[str, str] = {}
        event_times: dict[str, int] = {}
        for row in rows:
            key_id, version, action, public_key, valid_from, valid_until, recorded_at, payload, signature = row
            expected = versions.get(key_id, 0) + (1 if action == "REGISTER" else 0)
            if (action == "REGISTER" and version != expected) or (
                action == "REVOKE" and (version != versions.get(key_id) or actions.get(key_id) != "REGISTER")
            ):
                raise RuntimeError("Audit signing key lifecycle sequence is invalid.")
            if key_id in event_times and recorded_at < event_times[key_id]:
                raise RuntimeError("Audit signing key lifecycle timestamps are not monotonic.")
            self._verify_root(payload, signature, recorded_at)
            reconstructed = AuditSigningKeyRecord(
                key_id, version, bytes(public_key), valid_from, valid_until, action, recorded_at
            ).canonical_bytes()
            if reconstructed != payload:
                raise RuntimeError("Audit signing key registry row does not match its root-signed record.")
            versions[key_id], actions[key_id] = version, action
            event_times[key_id] = recorded_at

    def _append(self, connection, record: AuditSigningKeyRecord, signature: bytes) -> None:
        payload = record.canonical_bytes()
        connection.execute(
            "INSERT INTO audit_signing_key_events "
            "(key_id,key_version,action,public_key,valid_from,valid_until,recorded_at,payload,root_signature) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (record.key_id, record.version, record.action, record.public_key,
             record.valid_from, record.valid_until, record.recorded_at, payload, signature),
        )

    def _verify_root(self, payload: bytes, signature: bytes, recorded_at: int) -> None:
        if self._trust_root_chain is not None:
            # recorded_at is metadata only. The resolver must independently
            # validate a trusted timestamp token binding this exact payload/signature.
            trusted_at = self._root_timestamp_resolver(payload, signature, recorded_at)
            if isinstance(trusted_at, bool) or not isinstance(trusted_at, int):
                raise ValueError("Trusted root-signature timestamp resolver returned an invalid time.")
            self._trust_root_chain.verify_signature(
                payload=payload, signature=signature, signed_at=trusted_at,
            )
            return
        try:
            self._root.verify(signature, payload)
        except (InvalidSignature, TypeError) as error:
            raise ValueError("Audit signing key root authorization is invalid.") from error

    def _now(self) -> int:
        value = self._clock()
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError("Audit signing key clock must return a timestamp.")
        return int(value)

    def _connect(self):
        return sqlite3.connect(self._database, timeout=10.0)
