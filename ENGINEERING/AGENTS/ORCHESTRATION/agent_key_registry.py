"""Durable SQLite registry for trusted Ed25519 Agent public keys.

This stores public verification material only. Private-key generation, custody,
backup, and signing remain deployment responsibilities. Registry approval is
not SAEL execution authorization.
"""
from __future__ import annotations

import hashlib
import json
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
            db.execute("""
                CREATE TABLE IF NOT EXISTS agent_key_audit_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_type TEXT NOT NULL CHECK(event_type IN ('ENROLLED','ROTATED','REVOKED')),
                    agent_id TEXT NOT NULL,
                    key_id TEXT NOT NULL,
                    related_key_id TEXT,
                    fingerprint TEXT NOT NULL,
                    key_version INTEGER NOT NULL CHECK(key_version > 0),
                    occurred_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_agent_key_audit_agent_event
                ON agent_key_audit_events(agent_id, event_id)
            """)
            columns = {row["name"] for row in db.execute(
                "PRAGMA table_info(agent_key_audit_events)"
            ).fetchall()}
            needs_chain_migration = (
                "previous_digest" not in columns or "event_digest" not in columns
            )
            if needs_chain_migration:
                if "previous_digest" not in columns:
                    db.execute("ALTER TABLE agent_key_audit_events ADD COLUMN previous_digest TEXT")
                if "event_digest" not in columns:
                    db.execute("ALTER TABLE agent_key_audit_events ADD COLUMN event_digest TEXT")
                # Only legacy databases are backfilled. Never drop append-only
                # triggers or rewrite an established chain during normal startup.
                db.execute("DROP TRIGGER IF EXISTS agent_key_audit_no_update")
                db.execute("DROP TRIGGER IF EXISTS agent_key_audit_no_delete")
                previous = "0" * 64
                legacy_rows = db.execute(
                    "SELECT event_id,event_type,agent_id,key_id,related_key_id,"
                    "fingerprint,key_version,occurred_at FROM agent_key_audit_events "
                    "ORDER BY event_id ASC"
                ).fetchall()
                for event in legacy_rows:
                    payload = {
                        "event_id": int(event["event_id"]),
                        "event_type": str(event["event_type"]),
                        "agent_id": str(event["agent_id"]),
                        "key_id": str(event["key_id"]),
                        "related_key_id": event["related_key_id"],
                        "fingerprint": str(event["fingerprint"]),
                        "key_version": int(event["key_version"]),
                        "occurred_at": str(event["occurred_at"]),
                        "previous_digest": previous,
                    }
                    digest = hashlib.sha256(json.dumps(
                        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
                    ).encode("utf-8")).hexdigest()
                    db.execute(
                        "UPDATE agent_key_audit_events SET previous_digest=?,event_digest=? "
                        "WHERE event_id=?", (previous, digest, int(event["event_id"]))
                    )
                    previous = digest
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS agent_key_audit_no_update
                BEFORE UPDATE ON agent_key_audit_events
                WHEN NOT (
                    OLD.previous_digest IS NULL AND OLD.event_digest IS NULL
                    AND NEW.previous_digest IS NOT NULL AND NEW.event_digest IS NOT NULL
                    AND NEW.event_id = OLD.event_id
                    AND NEW.event_type = OLD.event_type
                    AND NEW.agent_id = OLD.agent_id
                    AND NEW.key_id = OLD.key_id
                    AND NEW.related_key_id IS OLD.related_key_id
                    AND NEW.fingerprint = OLD.fingerprint
                    AND NEW.key_version = OLD.key_version
                    AND NEW.occurred_at = OLD.occurred_at
                )
                BEGIN SELECT RAISE(ABORT, 'Agent key audit events are append-only'); END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS agent_key_audit_no_delete
                BEFORE DELETE ON agent_key_audit_events
                BEGIN SELECT RAISE(ABORT, 'Agent key audit events are append-only'); END
            """)

    def _connect(self):
        connection = sqlite3.connect(self.database, timeout=10.0)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def _verify_audit_chain(db: sqlite3.Connection) -> str:
        previous = "0" * 64
        rows = db.execute(
            "SELECT event_id,event_type,agent_id,key_id,related_key_id,"
            "fingerprint,key_version,occurred_at,previous_digest,event_digest "
            "FROM agent_key_audit_events ORDER BY event_id ASC"
        ).fetchall()
        for row in rows:
            payload = {
                "event_id": int(row["event_id"]),
                "event_type": str(row["event_type"]),
                "agent_id": str(row["agent_id"]),
                "key_id": str(row["key_id"]),
                "related_key_id": row["related_key_id"],
                "fingerprint": str(row["fingerprint"]),
                "key_version": int(row["key_version"]),
                "occurred_at": str(row["occurred_at"]),
                "previous_digest": previous,
            }
            expected = hashlib.sha256(json.dumps(
                payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")).hexdigest()
            if row["previous_digest"] != previous or row["event_digest"] != expected:
                raise PermissionError("Agent key audit journal integrity verification failed")
            previous = expected
        return previous

    @staticmethod
    def _append_audit_event(
        db: sqlite3.Connection, *, event_type: str, agent_id: str,
        key_id: str, related_key_id: str | None, fingerprint: str,
        key_version: int,
    ) -> None:
        occurred_at = _utc_now()
        # Never extend an already-tampered journal.
        previous = SQLiteAgentKeyRegistry._verify_audit_chain(db)
        cursor = db.execute(
            "INSERT INTO agent_key_audit_events "
            "(event_type,agent_id,key_id,related_key_id,fingerprint,key_version,"
            "occurred_at,previous_digest,event_digest) VALUES (?,?,?,?,?,?,?,NULL,NULL)",
            (event_type, agent_id, key_id, related_key_id, fingerprint,
             key_version, occurred_at),
        )
        event_id = int(cursor.lastrowid)
        payload = {
            "event_id": event_id, "event_type": event_type, "agent_id": agent_id,
            "key_id": key_id, "related_key_id": related_key_id,
            "fingerprint": fingerprint, "key_version": key_version,
            "occurred_at": occurred_at, "previous_digest": previous,
        }
        digest = hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")).hexdigest()
        db.execute(
            "UPDATE agent_key_audit_events SET previous_digest=?,event_digest=? "
            "WHERE event_id=?", (previous, digest, event_id)
        )
        # If this Registry shares the trusted Runtime authority database, mirror
        # the event into Runtime's independently checkpointable audit chain in
        # the SAME SQLite transaction as the key lifecycle mutation.
        runtime_chain = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='runtime_audit_chain'"
        ).fetchone()
        if runtime_chain is not None:
            from ENGINEERING.CORE.IMPLEMENTATION.runtime_session_registry import (
                RuntimeSessionRegistry,
            )
            RuntimeSessionRegistry._append_audit_chain_event(
                db, domain="agent_key_registry", source_event_id=event_id,
                payload={
                    "event_id": event_id, "event_type": event_type,
                    "agent_id": agent_id, "key_id": key_id,
                    "related_key_id": related_key_id,
                    "fingerprint": fingerprint, "key_version": key_version,
                    "occurred_at": occurred_at, "previous_digest": previous,
                    "event_digest": digest,
                },
            )

    def audit_events(
        self, *, agent_id: str, after_event_id: int = 0, limit: int = 100,
    ) -> list[dict[str, object]]:
        """Read the append-only lifecycle audit trail; newest events are not rewritten."""
        agent_id = _canonical_id(agent_id, "agent_id")
        if type(after_event_id) is not int or after_event_id < 0:
            raise ValueError("after_event_id must be a non-negative integer")
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        with self._connect() as db:
            self._verify_audit_chain(db)
            rows = db.execute(
                "SELECT event_id,event_type,agent_id,key_id,related_key_id,"
                "fingerprint,key_version,occurred_at,previous_digest,event_digest "
                "FROM agent_key_audit_events WHERE agent_id=? AND event_id>? "
                "ORDER BY event_id ASC LIMIT ?",
                (agent_id, after_event_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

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
            self._append_audit_event(
                db, event_type="ENROLLED", agent_id=agent_id,
                key_id=key_id, related_key_id=None, fingerprint=fingerprint,
                key_version=1,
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
            self._append_audit_event(
                db, event_type="ROTATED", agent_id=agent_id,
                key_id=new_key_id, related_key_id=old_key_id,
                fingerprint=fingerprint, key_version=version,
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
            if cursor.rowcount == 1:
                row = db.execute(
                    "SELECT fingerprint,key_version FROM agent_signing_keys WHERE key_id=?",
                    (key_id,),
                ).fetchone()
                self._append_audit_event(
                    db, event_type="REVOKED", agent_id=agent_id,
                    key_id=key_id, related_key_id=None,
                    fingerprint=str(row["fingerprint"]),
                    key_version=int(row["key_version"]),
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
