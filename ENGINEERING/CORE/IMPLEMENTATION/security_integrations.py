"""Durable audit and signed, single-use human approvals for BRAHMA."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from pathlib import Path

from .security_manager import AuditRecord


class SQLiteAuditSink:
    """Append-only application audit sink; protect the DB and backups operationally."""
    def __init__(self, database_path: str):
        self.path = str(database_path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS security_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                principal_id TEXT NOT NULL, action TEXT NOT NULL,
                resource TEXT NOT NULL, allowed INTEGER NOT NULL,
                reason TEXT NOT NULL, timestamp TEXT NOT NULL
            )""")

    def __call__(self, record: AuditRecord) -> None:
        with sqlite3.connect(self.path, timeout=10) as db:
            db.execute("""INSERT INTO security_audit
                (principal_id, action, resource, allowed, reason, timestamp)
                VALUES (?, ?, ?, ?, ?, ?)""",
                (record.principal_id, record.action, record.resource,
                 int(record.allowed), record.reason, record.timestamp.isoformat()))


class SignedApprovalProvider:
    """HMAC-signed approvals bound to subject/action/resource and consumed once."""
    def __init__(self, database_path: str, signing_key: str):
        if len(signing_key.encode()) < 32:
            raise ValueError("Approval signing key must be at least 32 bytes")
        self.path = str(database_path)
        self.key = signing_key.encode()
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS security_approvals (
                nonce_hash TEXT PRIMARY KEY, expires_at INTEGER NOT NULL,
                consumed_at INTEGER
            )""")

    def verify(self, *, principal_id: str, action: str, resource: str,
               approval_reference: str) -> bool:
        try:
            encoded, signature = approval_reference.split(".", 1)
            raw = bytes.fromhex(encoded)
            expected = hmac.new(self.key, raw, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(expected, signature):
                return False
            payload = json.loads(raw)
            if (payload.get("sub") != principal_id or payload.get("action") != action
                    or payload.get("resource") != resource
                    or not isinstance(payload.get("exp"), int)
                    or payload["exp"] <= int(time.time())):
                return False
            nonce_hash = hashlib.sha256(payload["nonce"].encode()).hexdigest()
            with sqlite3.connect(self.path, timeout=10, isolation_level=None) as db:
                db.execute("BEGIN IMMEDIATE")
                cursor = db.execute("""UPDATE security_approvals SET consumed_at = ?
                    WHERE nonce_hash = ? AND expires_at > ? AND consumed_at IS NULL""",
                    (int(time.time()), nonce_hash, int(time.time())))
                ok = cursor.rowcount == 1
                db.commit()
                return ok
        except Exception:
            return False


class TrustedApprovalIssuer:
    """Operator-side approval issuer. Never expose this object to agents or public APIs."""
    def __init__(self, database_path: str, signing_key: str):
        if len(signing_key.encode()) < 32:
            raise ValueError("Approval signing key must be at least 32 bytes")
        self.path = str(database_path)
        self.key = signing_key.encode()
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS security_approvals (
                nonce_hash TEXT PRIMARY KEY, expires_at INTEGER NOT NULL,
                consumed_at INTEGER
            )""")

    def issue(self, *, principal_id: str, action: str, resource: str,
              ttl_seconds: int = 300) -> str:
        if ttl_seconds < 1 or ttl_seconds > 900:
            raise ValueError("Approval lifetime must be 1..900 seconds")
        payload = {
            "sub": principal_id, "action": action, "resource": resource,
            "exp": int(time.time()) + ttl_seconds, "nonce": secrets.token_urlsafe(24)
        }
        raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
        encoded = raw.hex()
        signature = hmac.new(self.key, raw, hashlib.sha256).hexdigest()
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT INTO security_approvals VALUES (?, ?, NULL)",
                       (hashlib.sha256(payload["nonce"].encode()).hexdigest(), payload["exp"]))
        return encoded + "." + signature

