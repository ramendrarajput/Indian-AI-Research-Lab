"""Persistent trust registry for Ed25519 external-anchor signing keys.

The registry stores public keys only. Private-key custody remains external
(KMS/HSM or deployment secret manager). Revocation is fail-closed: revoked
keys are not returned by the active-key resolver.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


class SQLiteEd25519TrustRegistry:
    """SQLite-backed registry with immutable key identity and audited lifecycle."""

    def __init__(self, database: str | Path, *, authorizer: Callable[..., Any],
                 principal_id: str) -> None:
        if not callable(authorizer):
            raise TypeError("authorizer must be callable")
        if not isinstance(principal_id, str) or not principal_id.strip():
            raise ValueError("principal_id must be a non-empty string")
        self.database = str(database)
        self.authorizer = authorizer
        self.principal_id = principal_id
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS brahma_ed25519_trusted_keys (
                    key_id TEXT PRIMARY KEY,
                    public_key BLOB NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('active','revoked')),
                    created_at TEXT NOT NULL,
                    revoked_at TEXT,
                    replaced_by TEXT
                );
                CREATE TABLE IF NOT EXISTS brahma_ed25519_key_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    key_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    principal_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    related_key_id TEXT
                );
                CREATE TRIGGER IF NOT EXISTS brahma_ed25519_key_identity_immutable
                BEFORE UPDATE OF key_id, public_key, created_at
                ON brahma_ed25519_trusted_keys
                BEGIN SELECT RAISE(ABORT, 'trusted key identity is immutable'); END;
                CREATE TRIGGER IF NOT EXISTS brahma_ed25519_key_events_no_update
                BEFORE UPDATE ON brahma_ed25519_key_events
                BEGIN SELECT RAISE(ABORT, 'key lifecycle events are append-only'); END;
                CREATE TRIGGER IF NOT EXISTS brahma_ed25519_key_events_no_delete
                BEFORE DELETE ON brahma_ed25519_key_events
                BEGIN SELECT RAISE(ABORT, 'key lifecycle events are append-only'); END;
            """)

    def _connect(self):
        db = sqlite3.connect(self.database, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        return db

    def _authorize(self, action: str, resource: str) -> None:
        decision = self.authorizer(principal_id=self.principal_id,
                                   action=action, resource=resource)
        if not bool(getattr(decision, "allowed", decision)):
            raise PermissionError(f"SAEL denied {action} on {resource}")

    @staticmethod
    def _validate_key(key_id: str, public_key: bytes) -> None:
        if not isinstance(key_id, str) or not key_id.strip():
            raise ValueError("key_id must be a non-empty string")
        if not isinstance(public_key, bytes):
            raise TypeError("public_key must be raw 32-byte Ed25519 encoding")
        Ed25519PublicKey.from_public_bytes(public_key)

    def _event(self, db, key_id: str, event_type: str, reason: str,
               related_key_id: str | None = None) -> None:
        db.execute(
            "INSERT INTO brahma_ed25519_key_events "
            "(key_id,event_type,principal_id,reason,created_at,related_key_id) "
            "VALUES (?,?,?,?,?,?)",
            (key_id, event_type, self.principal_id, reason,
             datetime.now(timezone.utc).isoformat(), related_key_id),
        )

    def register_key(self, *, key_id: str, public_key: bytes,
                     reason: str) -> dict[str, str]:
        self._validate_key(key_id, public_key)
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason must be non-empty")
        self._authorize("scientific_validation.revalidation.anchor_key.register",
                        f"brahma/signing-key/{key_id}")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO brahma_ed25519_trusted_keys "
                "(key_id,public_key,status,created_at) VALUES (?,?, 'active', ?)",
                (key_id, public_key, datetime.now(timezone.utc).isoformat()),
            )
            self._event(db, key_id, "registered", reason)
        return {"key_id": key_id, "status": "active"}

    def rotate_key(self, *, old_key_id: str, new_key_id: str,
                   new_public_key: bytes, reason: str) -> dict[str, str]:
        self._validate_key(new_key_id, new_public_key)
        if old_key_id == new_key_id:
            raise ValueError("rotation requires a new key_id")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason must be non-empty")
        self._authorize("scientific_validation.revalidation.anchor_key.rotate",
                        f"brahma/signing-key/{old_key_id}")
        self._authorize("scientific_validation.revalidation.anchor_key.register",
                        f"brahma/signing-key/{new_key_id}")
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute(
                "SELECT status FROM brahma_ed25519_trusted_keys WHERE key_id=?",
                (old_key_id,),
            ).fetchone()
            if old is None or old["status"] != "active":
                raise KeyError("old signing key is missing or not active")
            db.execute(
                "INSERT INTO brahma_ed25519_trusted_keys "
                "(key_id,public_key,status,created_at) VALUES (?,?, 'active', ?)",
                (new_key_id, new_public_key, now),
            )
            db.execute(
                "UPDATE brahma_ed25519_trusted_keys "
                "SET status='revoked', revoked_at=?, replaced_by=? WHERE key_id=?",
                (now, new_key_id, old_key_id),
            )
            self._event(db, new_key_id, "registered_by_rotation", reason, old_key_id)
            self._event(db, old_key_id, "rotated_and_revoked", reason, new_key_id)
        return {"old_key_id": old_key_id, "new_key_id": new_key_id,
                "old_status": "revoked", "new_status": "active"}

    def revoke_key(self, *, key_id: str, reason: str) -> dict[str, str]:
        if not isinstance(key_id, str) or not key_id.strip():
            raise ValueError("key_id must be non-empty")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason must be non-empty")
        self._authorize("scientific_validation.revalidation.anchor_key.revoke",
                        f"brahma/signing-key/{key_id}")
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT status FROM brahma_ed25519_trusted_keys WHERE key_id=?",
                (key_id,),
            ).fetchone()
            if row is None:
                raise KeyError("signing key not found")
            if row["status"] == "revoked":
                return {"key_id": key_id, "status": "revoked"}
            db.execute(
                "UPDATE brahma_ed25519_trusted_keys SET status='revoked', revoked_at=? "
                "WHERE key_id=?", (now, key_id),
            )
            self._event(db, key_id, "revoked", reason)
        return {"key_id": key_id, "status": "revoked"}

    def resolve_active_public_key(self, key_id: str) -> bytes:
        self._authorize("scientific_validation.revalidation.anchor_key.resolve",
                        f"brahma/signing-key/{key_id}")
        with self._connect() as db:
            row = db.execute(
                "SELECT public_key,status FROM brahma_ed25519_trusted_keys WHERE key_id=?",
                (key_id,),
            ).fetchone()
        if row is None or row["status"] != "active":
            raise KeyError("signing key is missing or revoked")
        return bytes(row["public_key"])

    def get_key_status(self, key_id: str) -> dict[str, Any] | None:
        self._authorize("scientific_validation.revalidation.anchor_key.read",
                        f"brahma/signing-key/{key_id}")
        with self._connect() as db:
            row = db.execute(
                "SELECT key_id,status,created_at,revoked_at,replaced_by "
                "FROM brahma_ed25519_trusted_keys WHERE key_id=?", (key_id,)
            ).fetchone()
        return dict(row) if row else None
