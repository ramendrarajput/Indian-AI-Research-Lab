"""Durable, authenticated revocation of exact principal/action/resource tuples.

Runtime instances receive only an Ed25519 public-key verifier. A trusted
control-plane publisher signs snapshots outside the Runtime process. Accepted
revocations are merged monotonically into SQLite and are visible to every
instance sharing that database.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Protocol

from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import (
    RevocationSignatureVerifier,
)


@dataclass(frozen=True, slots=True)
class AuthorityRevocationSnapshot:
    issuer: str
    version: int
    revoked_authorities: tuple[tuple[str, str, str], ...]
    issued_at: int
    expires_at: int

    def canonical_bytes(self) -> bytes:
        if not isinstance(self.issuer, str) or not self.issuer.strip():
            raise ValueError("A non-empty authority snapshot issuer is required.")
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version < 1:
            raise ValueError("Authority snapshot version must be a positive integer.")
        if isinstance(self.issued_at, bool) or not isinstance(self.issued_at, int):
            raise ValueError("issued_at must be an integer Unix timestamp.")
        if isinstance(self.expires_at, bool) or not isinstance(self.expires_at, int):
            raise ValueError("expires_at must be an integer Unix timestamp.")
        if self.expires_at <= self.issued_at:
            raise ValueError("Snapshot expiry must be later than issue time.")
        if not isinstance(self.revoked_authorities, tuple):
            raise ValueError("revoked_authorities must be a tuple.")
        normalized = []
        for authority in self.revoked_authorities:
            if not isinstance(authority, tuple) or len(authority) != 3:
                raise ValueError("Each revoked authority must be a (principal, action, resource) tuple.")
            if any(not isinstance(value, str) or not value.strip() or value != value.strip()
                   for value in authority):
                raise ValueError("Authority tuple values must be non-empty normalized strings.")
            normalized.append(list(authority))
        if len({tuple(item) for item in normalized}) != len(normalized):
            raise ValueError("Duplicate authority tuples are not allowed.")
        payload = {
            "issuer": self.issuer,
            "version": self.version,
            "revoked_authorities": sorted(normalized),
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
        }
        return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


class AuthorityRevocationStore:
    """Verify signed snapshots and expose durable exact-tuple revocation checks."""

    def __init__(
        self, *, issuer: str, checkpoint_database: str | Path,
        signature_verifier: RevocationSignatureVerifier, clock=None,
    ) -> None:
        if not isinstance(issuer, str) or not issuer.strip():
            raise ValueError("A trusted authority revocation issuer is required.")
        if not callable(getattr(signature_verifier, "verify", None)):
            raise TypeError("signature_verifier must implement verify(payload, signature).")
        self._issuer = issuer
        self._database = str(checkpoint_database)
        self._verifier = signature_verifier
        self._clock = clock or (lambda: int(datetime.now(timezone.utc).timestamp()))
        with sqlite3.connect(self._database, timeout=10.0) as connection:
            connection.execute("PRAGMA busy_timeout = 10000")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS authority_revocation_checkpoint (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    version INTEGER NOT NULL,
                    snapshot_digest TEXT NOT NULL,
                    revoked_authorities_json TEXT NOT NULL
                )
            """)
            connection.execute("""
                INSERT OR IGNORE INTO authority_revocation_checkpoint
                (singleton, version, snapshot_digest, revoked_authorities_json)
                VALUES (1, 0, '', '[]')
            """)

    def accept(
        self, snapshot: AuthorityRevocationSnapshot, signature: bytes,
    ) -> frozenset[tuple[str, str, str]]:
        payload = snapshot.canonical_bytes()
        if snapshot.issuer != self._issuer:
            raise PermissionError("Authority revocation snapshot issuer is not trusted.")
        if not isinstance(signature, bytes):
            raise PermissionError("Authority revocation signature must be raw bytes.")
        self._verifier.verify(payload, signature)
        now = int(self._clock())
        if snapshot.issued_at > now or snapshot.expires_at <= now:
            raise ValueError("Authority revocation snapshot is not currently valid.")
        digest = hashlib.sha256(payload).hexdigest()
        with sqlite3.connect(self._database, timeout=10.0, isolation_level=None) as connection:
            connection.execute("PRAGMA busy_timeout = 10000")
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT version, snapshot_digest, revoked_authorities_json "
                "FROM authority_revocation_checkpoint WHERE singleton=1"
            ).fetchone()
            if row is None:
                connection.rollback()
                raise RuntimeError("Authority revocation checkpoint is unavailable.")
            current_version, current_digest, current_json = row
            current = {tuple(item) for item in json.loads(current_json)}
            if snapshot.version < current_version:
                connection.rollback()
                raise ValueError("Authority revocation snapshot rollback detected.")
            if snapshot.version == current_version and current_version != 0:
                if digest != current_digest:
                    connection.rollback()
                    raise ValueError("Authority revocation snapshot equivocation detected.")
                connection.commit()
                return frozenset(current)
            merged = current.union(snapshot.revoked_authorities)
            connection.execute(
                "UPDATE authority_revocation_checkpoint SET version=?, snapshot_digest=?, "
                "revoked_authorities_json=? WHERE singleton=1",
                (snapshot.version, digest,
                 json.dumps(sorted([list(item) for item in merged]), separators=(",", ":"))),
            )
            connection.commit()
            return frozenset(merged)

    def is_revoked(self, *, principal_id: str, action: str, resource: str) -> bool:
        """Read the durable checkpoint on every authorization decision."""
        values = (principal_id, action, resource)
        if any(not isinstance(value, str) or not value.strip() for value in values):
            raise ValueError("principal_id, action, and resource must be non-empty strings.")
        with sqlite3.connect(self._database, timeout=10.0) as connection:
            connection.execute("PRAGMA busy_timeout = 10000")
            row = connection.execute(
                "SELECT revoked_authorities_json FROM authority_revocation_checkpoint "
                "WHERE singleton=1"
            ).fetchone()
        if row is None:
            raise RuntimeError("Authority revocation checkpoint is unavailable.")
        return values in {tuple(item) for item in json.loads(row[0])}

    def high_water_mark(self) -> tuple[int, str]:
        with sqlite3.connect(self._database, timeout=10.0) as connection:
            row = connection.execute(
                "SELECT version, snapshot_digest FROM authority_revocation_checkpoint "
                "WHERE singleton=1"
            ).fetchone()
        if row is None:
            raise RuntimeError("Authority revocation checkpoint is unavailable.")
        return int(row[0]), str(row[1])
