"""Authenticated, versioned provenance-key revocation snapshots.

The control-plane HMAC key is independent of provenance signing keys. The
SQLite checkpoint provides durable version/digest state and irreversible
revocation merging across process restarts on the same trusted database.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import sqlite3
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True, slots=True)
class RevocationSnapshot:
    issuer: str
    version: int
    revoked_key_ids: tuple[str, ...]
    issued_at: int
    expires_at: int

    def canonical_bytes(self) -> bytes:
        if not isinstance(self.issuer, str) or not self.issuer.strip():
            raise ValueError("A non-empty revocation issuer is required.")
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version < 1:
            raise ValueError("Revocation snapshot version must be a positive integer.")
        if isinstance(self.issued_at, bool) or not isinstance(self.issued_at, int):
            raise ValueError("Snapshot issued_at must be an integer Unix timestamp.")
        if isinstance(self.expires_at, bool) or not isinstance(self.expires_at, int):
            raise ValueError("Snapshot expires_at must be an integer Unix timestamp.")
        if self.expires_at <= self.issued_at:
            raise ValueError("Snapshot expiry must be later than issue time.")
        if not isinstance(self.revoked_key_ids, tuple):
            raise ValueError("revoked_key_ids must be a tuple.")
        if any(not isinstance(item, str) or not item.strip() or item != item.strip()
               for item in self.revoked_key_ids):
            raise ValueError("Revoked key IDs must be non-empty normalized strings.")
        if len(set(self.revoked_key_ids)) != len(self.revoked_key_ids):
            raise ValueError("Duplicate revoked key IDs are not allowed.")
        payload = {
            "issuer": self.issuer,
            "version": self.version,
            "revoked_key_ids": sorted(self.revoked_key_ids),
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
        }
        return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


class RevocationSignatureVerifier(Protocol):
    """Public-key verification boundary for the revocation control plane."""

    def verify(self, payload: bytes, signature: bytes) -> None:
        """Return normally only when the signature is valid."""


class Ed25519SnapshotVerifier:
    """Verify Ed25519 snapshots using public key bytes only.

    The private signing key must remain in a separate control-plane service.
    """

    def __init__(self, public_key: bytes) -> None:
        if not isinstance(public_key, bytes) or len(public_key) != 32:
            raise ValueError("Ed25519 public key must be exactly 32 raw bytes.")
        try:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        except ImportError as exc:
            raise RuntimeError("Ed25519 verification requires the 'cryptography' package.") from exc
        self._public_key = Ed25519PublicKey.from_public_bytes(public_key)

    def verify(self, payload: bytes, signature: bytes) -> None:
        from cryptography.exceptions import InvalidSignature
        try:
            self._public_key.verify(signature, payload)
        except InvalidSignature:
            raise PermissionError("Revocation snapshot authentication failed.") from None


class AuthenticatedRevocationController:
    """Verifies snapshots and persists a monotonic anti-rollback checkpoint."""

    def __init__(
        self, *, issuer: str, checkpoint_database: str | Path, clock=None,
        signature_verifier: RevocationSignatureVerifier | None = None,
        verification_key: bytes | None = None,
    ) -> None:
        if not isinstance(issuer, str) or not issuer.strip():
            raise ValueError("A trusted issuer is required.")
        if signature_verifier is not None and verification_key is not None:
            raise ValueError("Supply either a signature verifier or legacy HMAC key, not both.")
        if signature_verifier is None and (
            not isinstance(verification_key, bytes) or len(verification_key) < 32
        ):
            raise ValueError("An Ed25519 verifier or legacy HMAC verification key is required.")
        if signature_verifier is not None and not callable(getattr(signature_verifier, "verify", None)):
            raise TypeError("signature_verifier must implement verify(payload, signature).")
        self._issuer = issuer
        self._signature_verifier = signature_verifier
        self._verification_key = bytes(verification_key) if verification_key is not None else None
        self._database = str(checkpoint_database)
        self._clock = clock or (lambda: int(datetime.now(timezone.utc).timestamp()))
        with sqlite3.connect(self._database, timeout=10.0) as connection:
            connection.execute("PRAGMA busy_timeout = 10000")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS provenance_revocation_checkpoint (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    version INTEGER NOT NULL,
                    snapshot_digest TEXT NOT NULL,
                    revoked_key_ids_json TEXT NOT NULL,
                    issued_at INTEGER NOT NULL DEFAULT 0,
                    expires_at INTEGER NOT NULL DEFAULT 0
                )
            """)
            columns = {
                row[1] for row in connection.execute(
                    "PRAGMA table_info(provenance_revocation_checkpoint)"
                )
            }
            if "issued_at" not in columns:
                connection.execute(
                    "ALTER TABLE provenance_revocation_checkpoint "
                    "ADD COLUMN issued_at INTEGER NOT NULL DEFAULT 0"
                )
            if "expires_at" not in columns:
                connection.execute(
                    "ALTER TABLE provenance_revocation_checkpoint "
                    "ADD COLUMN expires_at INTEGER NOT NULL DEFAULT 0"
                )
            connection.execute("""
                CREATE TABLE IF NOT EXISTS provenance_revocation_journal (
                    version INTEGER PRIMARY KEY,
                    payload BLOB NOT NULL,
                    signature BLOB NOT NULL,
                    signature_kind TEXT NOT NULL CHECK (signature_kind IN ('hmac-sha256', 'ed25519')),
                    snapshot_digest TEXT NOT NULL
                )
            """)
            connection.execute("""
                INSERT OR IGNORE INTO provenance_revocation_checkpoint
                (singleton, version, snapshot_digest, revoked_key_ids_json, issued_at, expires_at)
                VALUES (1, 0, '', '[]', 0, 0)
            """)

    def sign_for_testing_or_control_plane(self, snapshot: RevocationSnapshot) -> str:
        """Produce a signature for a trusted control-plane publisher.

        Production publishers should hold this key outside the Runtime process.
        """
        if self._verification_key is None:
            raise RuntimeError("Snapshot signing is unavailable in public-key verification mode.")
        return hmac.new(self._verification_key, snapshot.canonical_bytes(), hashlib.sha256).hexdigest()

    def accept(self, snapshot: RevocationSnapshot, signature: str | bytes) -> frozenset[str]:
        payload = snapshot.canonical_bytes()
        if snapshot.issuer != self._issuer:
            raise PermissionError("Revocation snapshot issuer is not trusted.")
        if self._signature_verifier is not None:
            if not isinstance(signature, bytes):
                raise PermissionError("Ed25519 snapshot signature must be raw bytes.")
            self._signature_verifier.verify(payload, signature)
        else:
            if not isinstance(signature, str) or not hmac.compare_digest(
                hmac.new(self._verification_key, payload, hashlib.sha256).hexdigest(), signature
            ):
                raise PermissionError("Revocation snapshot authentication failed.")
        now = int(self._clock())
        if snapshot.issued_at > now or snapshot.expires_at <= now:
            raise ValueError("Revocation snapshot is not currently valid.")
        digest = hashlib.sha256(payload).hexdigest()
        with sqlite3.connect(self._database, timeout=10.0, isolation_level=None) as connection:
            connection.execute("PRAGMA busy_timeout = 10000")
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT version, snapshot_digest, revoked_key_ids_json "
                "FROM provenance_revocation_checkpoint WHERE singleton = 1"
            ).fetchone()
            current_version, current_digest, current_json = row
            current_ids = set(json.loads(current_json))
            if snapshot.version < current_version:
                connection.rollback()
                raise ValueError("Revocation snapshot rollback detected.")
            if snapshot.version > current_version + 1:
                connection.rollback()
                raise ValueError("Revocation snapshot version gap detected.")
            if snapshot.version == current_version and snapshot.version != 0:
                if digest != current_digest:
                    connection.rollback()
                    raise ValueError("Revocation snapshot equivocation detected.")
                connection.commit()
                return frozenset(current_ids)
            merged = current_ids.union(snapshot.revoked_key_ids)
            signature_bytes = signature.encode("ascii") if isinstance(signature, str) else signature
            signature_kind = "hmac-sha256" if isinstance(signature, str) else "ed25519"
            connection.execute(
                "INSERT INTO provenance_revocation_journal "
                "(version, payload, signature, signature_kind, snapshot_digest) "
                "VALUES (?, ?, ?, ?, ?)",
                (snapshot.version, payload, signature_bytes, signature_kind, digest),
            )
            connection.execute(
                "UPDATE provenance_revocation_checkpoint SET version=?, snapshot_digest=?, "
                "revoked_key_ids_json=?, issued_at=?, expires_at=? WHERE singleton=1",
                (
                    snapshot.version, digest,
                    json.dumps(sorted(merged), separators=(",", ":")),
                    snapshot.issued_at, snapshot.expires_at,
                ),
            )
            connection.commit()
            return frozenset(merged)

    def verify_checkpoint_in_transaction(self, connection, *, now: int) -> frozenset[str]:
        """Authenticate the complete append-only snapshot history in caller transaction.

        The caller must hold BEGIN IMMEDIATE on this controller's database.
        Historical signatures are re-verified; only the current checkpoint's
        validity window is time-sensitive.
        """
        if not isinstance(now, int) or isinstance(now, bool):
            raise TypeError("now must be an integer Unix timestamp.")
        checkpoint = connection.execute(
            "SELECT version, snapshot_digest, revoked_key_ids_json, issued_at, expires_at "
            "FROM provenance_revocation_checkpoint WHERE singleton=1"
        ).fetchone()
        if checkpoint is None:
            raise PermissionError("Authenticated revocation checkpoint is unavailable.")
        if int(checkpoint["issued_at"]) > now or int(checkpoint["expires_at"]) <= now:
            raise PermissionError("Authenticated revocation checkpoint is stale or not currently valid.")

        revoked: set[str] = set()
        last_version = 0
        last_digest = ""
        last_issued_at = 0
        last_expires_at = 0
        rows = connection.execute(
            "SELECT version, payload, signature, signature_kind, snapshot_digest "
            "FROM provenance_revocation_journal ORDER BY version"
        ).fetchall()
        for row in rows:
            version = int(row["version"])
            payload = bytes(row["payload"])
            signature = bytes(row["signature"])
            kind = str(row["signature_kind"])
            digest = hashlib.sha256(payload).hexdigest()
            if version != last_version + 1 or digest != str(row["snapshot_digest"]):
                raise PermissionError("Revocation journal ordering, continuity or digest integrity failed.")
            try:
                data = json.loads(payload.decode("utf-8"))
                snapshot = RevocationSnapshot(
                    issuer=data["issuer"], version=data["version"],
                    revoked_key_ids=tuple(data["revoked_key_ids"]),
                    issued_at=data["issued_at"], expires_at=data["expires_at"],
                )
                if snapshot.canonical_bytes() != payload or snapshot.issuer != self._issuer:
                    raise ValueError("non-canonical or untrusted snapshot")
                if snapshot.version != version:
                    raise ValueError("journal version mismatch")
                if kind == "ed25519":
                    if self._signature_verifier is None:
                        raise PermissionError("Ed25519 journal requires a configured public-key verifier.")
                    self._signature_verifier.verify(payload, signature)
                elif kind == "hmac-sha256":
                    if self._verification_key is None:
                        raise PermissionError("HMAC journal cannot be verified in public-key mode.")
                    expected = hmac.new(
                        self._verification_key, payload, hashlib.sha256
                    ).hexdigest().encode("ascii")
                    if not hmac.compare_digest(expected, signature):
                        raise PermissionError("Revocation journal signature verification failed.")
                else:
                    raise PermissionError("Unknown revocation journal signature kind.")
            except (KeyError, TypeError, ValueError, UnicodeDecodeError) as exc:
                raise PermissionError("Revocation journal payload is invalid.") from exc
            revoked.update(snapshot.revoked_key_ids)
            last_version = version
            last_digest = digest
            last_issued_at = snapshot.issued_at
            last_expires_at = snapshot.expires_at

        if (last_version != int(checkpoint["version"])
                or last_digest != str(checkpoint["snapshot_digest"])
                or sorted(revoked) != sorted(json.loads(checkpoint["revoked_key_ids_json"]))
                or last_issued_at != int(checkpoint["issued_at"])
                or last_expires_at != int(checkpoint["expires_at"])):
            raise PermissionError("Revocation journal does not authenticate the durable checkpoint.")
        return frozenset(revoked)

    @contextmanager
    def key_use_transaction(self):
        """Hold a cross-process SQLite write reservation while a key is used.

        BEGIN IMMEDIATE serializes this operation with snapshot acceptance from
        every controller instance sharing this database. The caller must perform
        its cryptographic operation inside the context and must not do slow I/O.
        """
        connection = sqlite3.connect(
            self._database, timeout=10.0, isolation_level=None,
        )
        try:
            connection.execute("PRAGMA busy_timeout = 10000")
            connection.execute("BEGIN IMMEDIATE")
            connection.row_factory = sqlite3.Row
            revoked = self.verify_checkpoint_in_transaction(
                connection, now=int(self._clock())
            )
            yield revoked
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def revoked_key_ids(self) -> frozenset[str]:
        """Return revocations only after authenticating the durable journal.

        This convenience read is not a substitute for key_use_transaction()
        when a caller is about to use a protected key: security-sensitive
        operations must keep verification and key use in the same transaction.
        """
        with sqlite3.connect(
            self._database, timeout=10.0, isolation_level=None,
        ) as connection:
            connection.execute("PRAGMA busy_timeout = 10000")
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.row_factory = sqlite3.Row
                revoked = self.verify_checkpoint_in_transaction(
                    connection, now=int(self._clock())
                )
                connection.commit()
                return revoked
            except Exception:
                connection.rollback()
                raise

    def high_water_mark(self) -> tuple[int, str]:
        with sqlite3.connect(self._database, timeout=10.0) as connection:
            row = connection.execute(
                "SELECT version, snapshot_digest FROM provenance_revocation_checkpoint WHERE singleton=1"
            ).fetchone()
        if row is None:
            raise RuntimeError("Revocation checkpoint is unavailable.")
        return int(row[0]), str(row[1])
