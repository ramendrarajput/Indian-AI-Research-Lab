"""Durable retry-safe Agent message delivery state machine (single SQLite DB)."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


_STATES = {"pending", "leased", "accepted", "rejected", "expired"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat()


def _parse(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("stored timestamp is not timezone-aware")
    return parsed.astimezone(timezone.utc)


class DeliveryStateError(PermissionError):
    """Invalid or stale state transition."""


class SQLiteAgentDeliveryStore:
    """Persistent delivery queue with expiring leases and bounded retries."""

    def __init__(self, *, database: str | Path):
        self.database = str(database)
        Path(self.database).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS agent_message_delivery (
                    message_id TEXT PRIMARY KEY,
                    recipient_agent TEXT NOT NULL,
                    body_json TEXT NOT NULL,
                    body_digest TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('pending','leased','accepted','rejected','expired')),
                    attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
                    max_attempts INTEGER NOT NULL CHECK(max_attempts > 0),
                    available_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    lease_token TEXT,
                    lease_until TEXT,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_agent_delivery_ready ON agent_message_delivery(state, available_at, expires_at)")

    def _connect(self):
        db = sqlite3.connect(self.database, timeout=10.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        return db

    def enqueue(self, *, message_id: str, recipient_agent: str,
                body: dict[str, Any], max_attempts: int = 5,
                expires_at: datetime | None = None) -> bool:
        if type(message_id) is not str or not message_id or message_id != message_id.strip():
            raise ValueError("message_id must be canonical")
        if type(recipient_agent) is not str or not recipient_agent or recipient_agent != recipient_agent.strip():
            raise ValueError("recipient_agent must be canonical")
        if type(body) is not dict:
            raise TypeError("body must be an object")
        if type(max_attempts) is not int or max_attempts < 1 or max_attempts > 100:
            raise ValueError("max_attempts must be between 1 and 100")
        try:
            body_json = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError, UnicodeError) as error:
            raise ValueError("body must contain bounded JSON-compatible values") from error
        digest = hashlib.sha256(body_json.encode("utf-8")).hexdigest()
        now = _now()
        expiry = expires_at or (now + timedelta(days=7))
        if expiry.tzinfo is None or expiry.utcoffset() is None or expiry <= now:
            raise ValueError("expires_at must be a future timezone-aware timestamp")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT recipient_agent,body_digest FROM agent_message_delivery WHERE message_id=?", (message_id,)).fetchone()
            if existing:
                db.execute("ROLLBACK")
                if existing["recipient_agent"] != recipient_agent or existing["body_digest"] != digest:
                    raise DeliveryStateError("message_id already exists with different delivery content")
                return False
            stamp = _stamp(now)
            db.execute(
                "INSERT INTO agent_message_delivery "
                "(message_id,recipient_agent,body_json,body_digest,state,attempts,max_attempts,available_at,expires_at,created_at,updated_at) "
                "VALUES (?,?,?,?,'pending',0,?,?,?,?,?)",
                (message_id, recipient_agent, body_json, digest, max_attempts, stamp, _stamp(expiry), stamp, stamp),
            )
            db.execute("COMMIT")
        return True

    def claim(self, *, recipient_agent: str, lease_seconds: int = 30) -> dict[str, Any] | None:
        if type(recipient_agent) is not str or not recipient_agent or recipient_agent != recipient_agent.strip():
            raise ValueError("recipient_agent must be canonical")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 1 and 3600")
        now = _now()
        now_s = _stamp(now)
        lease_until = _stamp(now + timedelta(seconds=lease_seconds))
        token = str(uuid.uuid4())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "UPDATE agent_message_delivery SET state='expired',lease_token=NULL,lease_until=NULL,updated_at=? "
                "WHERE state IN ('pending','leased') AND expires_at<=?",
                (now_s, now_s),
            )
            db.execute(
                "UPDATE agent_message_delivery SET state='pending',lease_token=NULL,lease_until=NULL,updated_at=? "
                "WHERE state='leased' AND lease_until<=? AND expires_at>?",
                (now_s, now_s, now_s),
            )
            row = db.execute(
                "SELECT * FROM agent_message_delivery WHERE recipient_agent=? AND state='pending' "
                "AND available_at<=? AND expires_at>? AND attempts<max_attempts "
                "ORDER BY available_at,created_at LIMIT 1",
                (recipient_agent, now_s, now_s),
            ).fetchone()
            if row is None:
                db.execute("COMMIT")
                return None
            attempts = int(row["attempts"]) + 1
            db.execute(
                "UPDATE agent_message_delivery SET state='leased',attempts=?,lease_token=?,lease_until=?,updated_at=? "
                "WHERE message_id=? AND state='pending'",
                (attempts, token, lease_until, now_s, row["message_id"]),
            )
            db.execute("COMMIT")
        return {
            "message_id": row["message_id"], "recipient_agent": row["recipient_agent"],
            "body": json.loads(row["body_json"]), "attempt": attempts,
            "lease_token": token, "lease_until": lease_until,
        }

    def acknowledge(self, *, message_id: str, lease_token: str) -> None:
        self._transition(message_id=message_id, lease_token=lease_token, state="accepted")

    def reject(self, *, message_id: str, lease_token: str, reason: str) -> None:
        if type(reason) is not str or not reason or len(reason) > 2048:
            raise ValueError("reason must be a non-empty string of at most 2048 characters")
        self._transition(message_id=message_id, lease_token=lease_token, state="rejected", error=reason)

    def retry(self, *, message_id: str, lease_token: str,
              delay_seconds: int = 5, reason: str = "delivery failed") -> str:
        if type(delay_seconds) is not int or not 0 <= delay_seconds <= 86400:
            raise ValueError("delay_seconds must be between 0 and 86400")
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT attempts,max_attempts,expires_at FROM agent_message_delivery "
                "WHERE message_id=? AND state='leased' AND lease_token=? AND lease_until>?",
                (message_id, lease_token, _stamp(now)),
            ).fetchone()
            if row is None:
                db.execute("ROLLBACK")
                raise DeliveryStateError("delivery lease is missing, stale, or expired")
            if int(row["attempts"]) >= int(row["max_attempts"]) or _parse(row["expires_at"]) <= now:
                state = "expired"
                available = _stamp(now)
            else:
                state = "pending"
                available = _stamp(now + timedelta(seconds=delay_seconds))
            db.execute(
                "UPDATE agent_message_delivery SET state=?,available_at=?,lease_token=NULL,lease_until=NULL,last_error=?,updated_at=? "
                "WHERE message_id=?",
                (state, available, reason[:2048], _stamp(now), message_id),
            )
            db.execute("COMMIT")
        return state

    def _transition(self, *, message_id: str, lease_token: str,
                    state: str, error: str | None = None) -> None:
        if state not in {"accepted", "rejected"}:
            raise ValueError("unsupported terminal state")
        now_s = _stamp(_now())
        with self._connect() as db:
            cursor = db.execute(
                "UPDATE agent_message_delivery SET state=?,lease_token=NULL,lease_until=NULL,last_error=?,updated_at=? "
                "WHERE message_id=? AND state='leased' AND lease_token=? AND lease_until>?",
                (state, error, now_s, message_id, lease_token, now_s),
            )
            if cursor.rowcount != 1:
                raise DeliveryStateError("delivery lease is missing, stale, or expired")

    def get(self, message_id: str) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM agent_message_delivery WHERE message_id=?", (message_id,)).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["body"] = json.loads(result.pop("body_json"))
        result.pop("lease_token", None)
        return result
