"""Human approval gate and least-privilege specialist permission profiles.

Approvals are scoped, expiring, one-time grants for a proposed action. This
module records authorization only; it never performs the approved action.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from ENGINEERING.AGENTS.authority_audit import AuditLedger


AGENT_PERMISSIONS: dict[str, dict[str, Any]] = {
    agent_id: {
        "agent_id": agent_id,
        "allowed": ["reasoning", "drafting", "analysis", "propose_action"],
        "denied": [
            "shell", "filesystem_write", "git_commit", "deployment",
            "browser_control", "email_send", "financial_transaction",
            "device_control", "arbitrary_external_api",
        ],
        "approval_required_for": [
            "filesystem_write", "code_commit", "deployment", "external_api",
            "email_send", "financial_transaction", "device_control", "other",
        ],
    }
    for agent_id in (
        "ai", "engineering", "research", "math", "finance", "data",
        "education", "legal", "health", "science", "creative", "security",
    )
}

ACTION_RISK = {
    "filesystem_write": "high",
    "code_commit": "high",
    "deployment": "critical",
    "external_api": "high",
    "email_send": "high",
    "financial_transaction": "critical",
    "device_control": "critical",
    "other": "high",
}
ACTION_TYPES = frozenset(ACTION_RISK)


class ApprovalError(RuntimeError):
    pass


class ApprovalNotFound(ApprovalError):
    pass


class ApprovalExpired(ApprovalError):
    pass


class ApprovalStore:
    def __init__(
        self,
        path: str | Path | None = None,
        audit: AuditLedger | None = None,
    ) -> None:
        self.path = str(path or os.getenv("BRAHMA_AGENT_AUDIT_DB", "./brahma_agent_audit.sqlite3"))
        self.audit = audit or AuditLedger(self.path)
        self._lock = threading.RLock()
        Path(self.path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS approval_requests (
                    approval_id TEXT PRIMARY KEY,
                    requester_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    action_type TEXT NOT NULL,
                    action_summary TEXT NOT NULL,
                    action_sha256 TEXT NOT NULL,
                    risk_level TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    decided_at REAL,
                    decided_by TEXT,
                    decision_note TEXT,
                    consumed_at REAL
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_approval_status_created ON approval_requests(status, created_at)")
            db.commit()

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def _public(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "approval_id": row["approval_id"],
            "requester_id": row["requester_id"],
            "agent_id": row["agent_id"],
            "action_type": row["action_type"],
            "action_summary": row["action_summary"],
            "risk_level": row["risk_level"],
            "status": row["status"],
            "created_at": row["created_at"],
            "expires_at": row["expires_at"],
            "decided_at": row["decided_at"],
            "decided_by": row["decided_by"],
            "decision_note": row["decision_note"],
            "consumed_at": row["consumed_at"],
        }

    def create(
        self,
        *,
        requester_id: str,
        agent_id: str,
        action_type: str,
        action_summary: str,
        expires_in_minutes: int = 60,
    ) -> dict[str, Any]:
        if agent_id not in AGENT_PERMISSIONS:
            raise ValueError("Unknown specialist agent.")
        if action_type not in ACTION_TYPES:
            raise ValueError("Unsupported action type.")
        summary = action_summary.strip() if isinstance(action_summary, str) else ""
        if not summary or len(summary) > 500:
            raise ValueError("Action summary must be between 1 and 500 characters.")
        if not isinstance(expires_in_minutes, int) or not 5 <= expires_in_minutes <= 1440:
            raise ValueError("Approval expiry must be between 5 and 1440 minutes.")
        now = time.time()
        approval_id = str(uuid4())
        digest = hashlib.sha256(summary.encode("utf-8")).hexdigest()
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                """INSERT INTO approval_requests
                   (approval_id, requester_id, agent_id, action_type, action_summary,
                    action_sha256, risk_level, status, created_at, expires_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)""",
                (approval_id, requester_id, agent_id, action_type, summary, digest,
                 ACTION_RISK[action_type], now, now + expires_in_minutes * 60),
            )
            db.commit()
        self.audit.record(approval_id, "approval_requested", {
            "requester_id": requester_id,
            "agent_id": agent_id,
            "action_type": action_type,
            "risk_level": ACTION_RISK[action_type],
            "action_sha256": digest,
            "expires_in_minutes": expires_in_minutes,
        })
        return self.get(approval_id)

    def get(self, approval_id: str) -> dict[str, Any]:
        with self._lock, self._connect() as db:
            row = db.execute(
                "SELECT * FROM approval_requests WHERE approval_id=?",
                (approval_id,),
            ).fetchone()
        if not row:
            raise ApprovalNotFound("Approval request not found.")
        return self._public(row)

    def list(self, *, requester_id: str | None = None, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        query = "SELECT * FROM approval_requests WHERE 1=1"
        args: list[Any] = []
        if requester_id is not None:
            query += " AND requester_id=?"
            args.append(requester_id)
        if status is not None:
            query += " AND status=?"
            args.append(status)
        query += " ORDER BY created_at DESC LIMIT ?"
        args.append(max(1, min(int(limit), 100)))
        with self._lock, self._connect() as db:
            rows = db.execute(query, args).fetchall()
        return [self._public(row) for row in rows]

    def decide(self, approval_id: str, *, decision: str, actor: str, note: str = "") -> dict[str, Any]:
        if decision not in {"approve", "reject", "revoke"}:
            raise ValueError("Decision must be approve, reject or revoke.")
        if len(note) > 500:
            raise ValueError("Decision note cannot exceed 500 characters.")
        now = time.time()
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM approval_requests WHERE approval_id=?",
                (approval_id,),
            ).fetchone()
            if not row:
                raise ApprovalNotFound("Approval request not found.")
            status = row["status"]
            if decision == "revoke":
                if status != "approved":
                    raise ApprovalError("Only an approved, unused request can be revoked.")
                new_status = "revoked"
            else:
                if status != "pending":
                    raise ApprovalError("Only pending requests can be decided.")
                if row["expires_at"] <= now:
                    db.execute(
                        "UPDATE approval_requests SET status='expired' WHERE approval_id=? AND status='pending'",
                        (approval_id,),
                    )
                    db.commit()
                    self.audit.record(approval_id, "approval_expired", {"actor": actor})
                    raise ApprovalExpired("Approval request has expired.")
                new_status = "approved" if decision == "approve" else "rejected"
            db.execute(
                """UPDATE approval_requests SET status=?, decided_at=?, decided_by=?, decision_note=?
                   WHERE approval_id=?""",
                (new_status, now, actor, note.strip(), approval_id),
            )
            db.commit()
        self.audit.record(approval_id, "approval_" + new_status, {
            "actor": actor,
            "decision_note_sha256": hashlib.sha256(note.encode("utf-8")).hexdigest() if note else None,
        })
        return self.get(approval_id)

    def consume(
        self,
        approval_id: str,
        *,
        agent_id: str,
        action_type: str,
        action_summary: str,
    ) -> dict[str, Any]:
        """Atomically consume an exact, approved, unexpired grant once.

        Reserved for a future explicitly authorized action adapter. No current
        agent endpoint invokes this method or performs external side effects.
        """
        digest = hashlib.sha256(action_summary.strip().encode("utf-8")).hexdigest()
        now = time.time()
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM approval_requests WHERE approval_id=?",
                (approval_id,),
            ).fetchone()
            if not row:
                raise ApprovalNotFound("Approval request not found.")
            if row["status"] != "approved":
                raise ApprovalError("Approval is not in approved state.")
            if row["expires_at"] <= now:
                db.execute(
                    "UPDATE approval_requests SET status='expired' WHERE approval_id=? AND status='approved'",
                    (approval_id,),
                )
                db.commit()
                self.audit.record(approval_id, "approval_expired", {"actor": "consume_gate"})
                raise ApprovalExpired("Approval request has expired.")
            if row["agent_id"] != agent_id or row["action_type"] != action_type or row["action_sha256"] != digest:
                raise ApprovalError("Approval scope does not match the requested action.")
            db.execute(
                "UPDATE approval_requests SET status='consumed', consumed_at=? WHERE approval_id=? AND status='approved'",
                (now, approval_id),
            )
            if db.total_changes < 1:
                raise ApprovalError("Approval could not be consumed.")
            db.commit()
        self.audit.record(approval_id, "approval_consumed", {
            "agent_id": agent_id,
            "action_type": action_type,
            "action_sha256": digest,
        })
        return self.get(approval_id)
