"""Durable SQLite registry for trusted Ed25519 Agent public keys.

This stores public verification material only. Private-key generation, custody,
backup, and signing remain deployment responsibilities. Registry approval is
not SAEL execution authorization.
"""
from __future__ import annotations

import hashlib
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _canonical_id(value: str, field: str) -> str:
    if type(value) is not str or not value or value != value.strip() or len(value) > 128:
        raise ValueError(f"{field} must be a canonical non-empty string")
    return value


def _public_bytes(key: Ed25519PublicKey) -> bytes:
    if not isinstance(key, Ed25519PublicKey):
        raise TypeError("public_key must be an Ed25519PublicKey")
    return key.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )


class SQLiteAgentKeyRegistry:
    """Transactional registry with explicit enrollment, rotation and revocation."""

    def __init__(self, *, database: str | Path):
        self.database = str(database)
        Path(self.database).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS agent_signing_keys (
                    key_id TEXT PRIMARY KEY,
                    agent_id TEXT NOT NULL,
                    public_key BLOB NOT NULL,
                    fingerprint TEXT NOT NULL UNIQUE,
                    key_version INTEGER NOT NULL CHECK(key_version > 0),
                    status TEXT NOT NULL CHECK(status IN ('active','revoked')),
                    created_at TEXT NOT NULL,
                    revoked_at TEXT
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_agent_signing_keys_agent_status
                ON agent_signing_keys(agent_id, status)
            """)

    def _connect(self):
        connection = sqlite3.connect(self.database, timeout=10.0)
        connection.row_factory = sqlite3.Row
        return connection

    def enroll(self, *, agent_id: str, key_id: str,
               public_key: Ed25519PublicKey) -> int:
        agent_id = _canonical_id(agent_id, "agent_id")
        key_id = _canonical_id(key_id, "key_id")
        raw = _public_bytes(public_key)
        fingerprint = hashlib.sha256(raw).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT agent_id,public_key,key_version,status FROM agent_signing_keys WHERE key_id=?",
                (key_id,),
            ).fetchone()
            if existing is not None:
                if (existing["agent_id"] == agent_id
                        and bytes(existing["public_key"]) == raw
                        and existing["status"] == "active"):
                    return int(existing["key_version"])
                raise ValueError("key_id is already registered with different or revoked material")
            active = db.execute(
                "SELECT 1 FROM agent_signing_keys WHERE agent_id=? AND status='active'",
                (agent_id,),
            ).fetchone()
            if active is not None:
                raise ValueError("Agent already has an active key; use rotate()")
            db.execute(
                "INSERT INTO agent_signing_keys "
                "(key_id,agent_id,public_key,fingerprint,key_version,status,created_at) "
                "VALUES (?,?,?,?,1,'active',?)",
                (key_id, agent_id, raw, fingerprint, _utc_now()),
            )
        return 1

    def rotate(self, *, agent_id: str, old_key_id: str, new_key_id: str,
               new_public_key: Ed25519PublicKey) -> int:
        agent_id = _canonical_id(agent_id, "agent_id")
        old_key_id = _canonical_id(old_key_id, "old_key_id")
        new_key_id = _canonical_id(new_key_id, "new_key_id")
        raw = _public_bytes(new_public_key)
        fingerprint = hashlib.sha256(raw).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute(
                "SELECT key_version,status FROM agent_signing_keys "
                "WHERE key_id=? AND agent_id=?",
                (old_key_id, agent_id),
            ).fetchone()
            if old is None or old["status"] != "active":
                raise PermissionError("old Agent key is not active for this identity")
            if new_key_id == old_key_id:
                raise ValueError("rotation requires a new key_id")
            if db.execute("SELECT 1 FROM agent_signing_keys WHERE key_id=?", (new_key_id,)).fetchone():
                raise ValueError("new key_id is already registered")
            version = int(old["key_version"]) + 1
            db.execute(
                "UPDATE agent_signing_keys SET status='revoked',revoked_at=? WHERE key_id=?",
                (_utc_now(), old_key_id),
            )
            db.execute(
                "INSERT INTO agent_signing_keys "
                "(key_id,agent_id,public_key,fingerprint,key_version,status,created_at) "
                "VALUES (?,?,?,?,?,'active',?)",
                (new_key_id, agent_id, raw, fingerprint, version, _utc_now()),
            )
        return version

    def revoke(self, *, agent_id: str, key_id: str) -> bool:
        agent_id = _canonical_id(agent_id, "agent_id")
        key_id = _canonical_id(key_id, "key_id")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                "UPDATE agent_signing_keys SET status='revoked',revoked_at=? "
                "WHERE key_id=? AND agent_id=? AND status='active'",
                (_utc_now(), key_id, agent_id),
            )
            return cursor.rowcount == 1

    @contextmanager
    def key_use_transaction(self, *, agent_id: str, key_id: str):
        """Hold a SQLite write reservation while a registered key is in use.

        Rotation and revocation use BEGIN IMMEDIATE on this same database.
        Therefore a protected verification either completes before a key
        lifecycle change, or observes the changed status and is denied.
        """
        agent_id = _canonical_id(agent_id, "agent_id")
        key_id = _canonical_id(key_id, "key_id")
        with self._connect() as db:
            db.execute("PRAGMA busy_timeout = 10000")
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT public_key FROM agent_signing_keys "
                "WHERE key_id=? AND agent_id=? AND status='active'",
                (key_id, agent_id),
            ).fetchone()
            if row is None:
                raise PermissionError("Agent signing key is unknown, mismatched, or revoked")
            yield Ed25519PublicKey.from_public_bytes(bytes(row["public_key"]))

    def resolve(self, *, agent_id: str, key_id: str) -> Ed25519PublicKey:
        agent_id = _canonical_id(agent_id, "agent_id")
        key_id = _canonical_id(key_id, "key_id")
        with self._connect() as db:
            row = db.execute(
                "SELECT public_key FROM agent_signing_keys "
                "WHERE key_id=? AND agent_id=? AND status='active'",
                (key_id, agent_id),
            ).fetchone()
        if row is None:
            raise PermissionError("Agent signing key is unknown, mismatched, or revoked")
        return Ed25519PublicKey.from_public_bytes(bytes(row["public_key"]))

    def active_key_id(self, *, agent_id: str) -> str:
        agent_id = _canonical_id(agent_id, "agent_id")
        with self._connect() as db:
            rows = db.execute(
                "SELECT key_id FROM agent_signing_keys "
                "WHERE agent_id=? AND status='active'",
                (agent_id,),
            ).fetchall()
        if len(rows) != 1:
            raise PermissionError("Agent must have exactly one active signing key")
        return str(rows[0]["key_id"])
