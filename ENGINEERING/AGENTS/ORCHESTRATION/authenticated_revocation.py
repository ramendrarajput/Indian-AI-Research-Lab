"""Authenticated, versioned provenance-key revocation snapshots.

The control-plane HMAC key is independent of provenance signing keys. The
SQLite checkpoint provides durable version/digest state and irreversible
revocation merging across process restarts on the same trusted database.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import sqlite3
from pathlib import Path
from typing import Iterable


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


class AuthenticatedRevocationController:
    """Verifies snapshots and persists a monotonic anti-rollback checkpoint."""

    def __init__(
        self, *, issuer: str, verification_key: bytes,
        checkpoint_database: str | Path, clock=None,
    ) -> None:
        if not isinstance(issuer, str) or not issuer.strip():
            raise ValueError("A trusted issuer is required.")
        if not isinstance(verification_key, bytes) or len(verification_key) < 32:
            raise ValueError("Independent revocation verification key must be at least 32 bytes.")
        self._issuer = issuer
        self._verification_key = bytes(verification_key)
        self._database = str(checkpoint_database)
        self._clock = clock or (lambda: int(datetime.now(timezone.utc).timestamp()))
        with sqlite3.connect(self._database, timeout=10.0) as connection:
            connection.execute("PRAGMA busy_timeout = 10000")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS provenance_revocation_checkpoint (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    version INTEGER NOT NULL,
                    snapshot_digest TEXT NOT NULL,
                    revoked_key_ids_json TEXT NOT NULL
                )
            """)
            connection.execute("""
                INSERT OR IGNORE INTO provenance_revocation_checkpoint
                (singleton, version, snapshot_digest, revoked_key_ids_json)
                VALUES (1, 0, '', '[]')
            """)

    def sign_for_testing_or_control_plane(self, snapshot: RevocationSnapshot) -> str:
        """Produce a signature for a trusted control-plane publisher.

        Production publishers should hold this key outside the Runtime process.
        """
        return hmac.new(self._verification_key, snapshot.canonical_bytes(), hashlib.sha256).hexdigest()

    def accept(self, snapshot: RevocationSnapshot, signature: str) -> frozenset[str]:
        payload = snapshot.canonical_bytes()
        if snapshot.issuer != self._issuer:
            raise PermissionError("Revocation snapshot issuer is not trusted.")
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
            if snapshot.version == current_version and snapshot.version != 0:
                if digest != current_digest:
                    connection.rollback()
                    raise ValueError("Revocation snapshot equivocation detected.")
                connection.commit()
                return frozenset(current_ids)
            merged = current_ids.union(snapshot.revoked_key_ids)
            connection.execute(
                "UPDATE provenance_revocation_checkpoint SET version=?, snapshot_digest=?, "
                "revoked_key_ids_json=? WHERE singleton=1",
                (snapshot.version, digest, json.dumps(sorted(merged), separators=(",", ":"))),
            )
            connection.commit()
            return frozenset(merged)

    def revoked_key_ids(self) -> frozenset[str]:
        with sqlite3.connect(self._database, timeout=10.0) as connection:
            row = connection.execute(
                "SELECT revoked_key_ids_json FROM provenance_revocation_checkpoint WHERE singleton=1"
            ).fetchone()
        if row is None:
            raise RuntimeError("Revocation checkpoint is unavailable.")
        return frozenset(json.loads(row[0]))

    def high_water_mark(self) -> tuple[int, str]:
        with sqlite3.connect(self._database, timeout=10.0) as connection:
            row = connection.execute(
                "SELECT version, snapshot_digest FROM provenance_revocation_checkpoint WHERE singleton=1"
            ).fetchone()
        if row is None:
            raise RuntimeError("Revocation checkpoint is unavailable.")
        return int(row[0]), str(row[1])
