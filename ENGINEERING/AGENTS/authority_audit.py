"""Tamper-evident audit ledger and fail-closed execution authority controls.

The SQLite ledger stores metadata and task hashes, never raw user prompts or API keys.
Hash chaining plus append-only triggers make accidental/ordinary edits detectable;
this is tamper-evident, not cryptographic protection against a host administrator.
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


GENESIS_HASH = "0" * 64


class AuditIntegrityError(RuntimeError):
    pass


class ExecutionDisabledError(PermissionError):
    pass


class AuditLedger:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = str(path or os.getenv("BRAHMA_AGENT_AUDIT_DB", "./brahma_agent_audit.sqlite3"))
        self._lock = threading.RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        parent = Path(self.path).expanduser().resolve().parent
        parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS audit_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_uuid TEXT NOT NULL UNIQUE,
                    occurred_at REAL NOT NULL,
                    run_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    previous_hash TEXT NOT NULL,
                    event_hash TEXT NOT NULL UNIQUE
                )
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS audit_events_no_update
                BEFORE UPDATE ON audit_events BEGIN
                    SELECT RAISE(ABORT, 'audit ledger is append-only');
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS audit_events_no_delete
                BEFORE DELETE ON audit_events BEGIN
                    SELECT RAISE(ABORT, 'audit ledger is append-only');
                END
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS authority_state (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    execution_enabled INTEGER NOT NULL,
                    updated_at REAL NOT NULL
                )
            """)
            db.execute(
                "INSERT OR IGNORE INTO authority_state(singleton, execution_enabled, updated_at) VALUES (1, 1, ?)",
                (time.time(),),
            )
            db.commit()

    @staticmethod
    def _hash(event: dict[str, Any]) -> str:
        encoded = json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def record(self, run_id: str, event_type: str, payload: dict[str, Any]) -> str:
        if not run_id or not event_type:
            raise ValueError("run_id and event_type are required")
        safe_payload = json.loads(json.dumps(payload, sort_keys=True, ensure_ascii=False))
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                "SELECT event_hash FROM audit_events ORDER BY event_id DESC LIMIT 1"
            ).fetchone()
            previous_hash = previous["event_hash"] if previous else GENESIS_HASH
            event = {
                "event_uuid": str(uuid4()),
                "occurred_at": time.time(),
                "run_id": run_id,
                "event_type": event_type,
                "payload_json": json.dumps(safe_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
                "previous_hash": previous_hash,
            }
            event_hash = self._hash(event)
            db.execute(
                """INSERT INTO audit_events
                   (event_uuid, occurred_at, run_id, event_type, payload_json, previous_hash, event_hash)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (event["event_uuid"], event["occurred_at"], run_id, event_type,
                 event["payload_json"], previous_hash, event_hash),
            )
            db.commit()
            return event_hash


    def record_run_feedback(self, run_id: str, rating: str, category: str) -> dict[str, Any]:
        """Append one bounded quality signal for a completed run; never stores free text."""
        if not isinstance(run_id, str) or not run_id.strip() or len(run_id) > 80:
            raise ValueError("run_id must be 1-80 characters")
        if rating not in {"helpful", "unhelpful"}:
            raise ValueError("rating must be helpful or unhelpful")
        if category not in {"accuracy", "relevance", "completeness", "safety", "other"}:
            raise ValueError("unsupported feedback category")
        with self._lock, self._connect() as db:
            events = db.execute("SELECT event_type FROM audit_events WHERE run_id=? ORDER BY event_id ASC", (run_id,)).fetchall()
            completed = any(row["event_type"] == "run_completed" for row in events)
            existing = any(row["event_type"] == "run_feedback_recorded" for row in events)
            if not completed:
                raise ValueError("feedback is allowed only for a completed run")
            if existing:
                raise ValueError("feedback has already been recorded for this run")
            self.record(run_id, "run_feedback_recorded", {"rating": rating, "category": category})
        return {"run_id": run_id, "rating": rating, "category": category, "recorded": True}

    def get_experience_state(self, run_id: str) -> dict[str, Any]:
        """Return latest audited lifecycle state for a completed run."""
        if not isinstance(run_id, str) or not run_id.strip() or len(run_id) > 80:
            raise ValueError("run_id must be 1-80 characters")
        with self._lock, self._connect() as db:
            rows = db.execute("SELECT event_type, payload_json FROM audit_events WHERE run_id=? ORDER BY event_id ASC", (run_id,)).fetchall()
        if not any(row["event_type"] == "run_completed" for row in rows):
            raise ValueError("completed experience not found")
        state, reason, actor = "active", None, None
        for row in rows:
            if row["event_type"] == "memory_governance_changed":
                payload = json.loads(row["payload_json"])
                state, reason, actor = payload["state"], payload["reason"], payload["actor"]
        return {"run_id": run_id, "state": state, "reason": reason, "actor": actor}

    def set_experience_state(self, run_id: str, state: str, reason: str, actor: str) -> dict[str, Any]:
        """Append an audited quarantine/release/deactivation decision."""
        if not isinstance(run_id, str) or not run_id.strip() or len(run_id) > 80:
            raise ValueError("run_id must be 1-80 characters")
        if state not in {"active", "quarantined", "deactivated"}:
            raise ValueError("state must be active, quarantined or deactivated")
        if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 240:
            raise ValueError("reason must be 1-240 characters")
        if not isinstance(actor, str) or not actor.strip() or len(actor.strip()) > 80:
            raise ValueError("actor must be 1-80 characters")
        with self._lock, self._connect() as db:
            rows = db.execute("SELECT event_type, payload_json FROM audit_events WHERE run_id=? ORDER BY event_id ASC", (run_id,)).fetchall()
            if not any(row["event_type"] == "run_completed" for row in rows):
                raise ValueError("completed experience not found")
            current = "active"
            for row in rows:
                if row["event_type"] == "memory_governance_changed":
                    current = json.loads(row["payload_json"])["state"]
            if current == "deactivated":
                raise ValueError("deactivated experience is terminal")
            if current == state:
                raise ValueError("experience already has requested state")
            self.record(run_id, "memory_governance_changed", {
                "state": state, "previous_state": current,
                "reason": reason.strip(), "actor": actor.strip(),
            })
        return {"run_id": run_id, "state": state, "previous_state": current, "recorded": True}

    def approve_knowledge_entry(self, title: str, statement: str, source_ref: str, evidence_summary: str, review_due: str, actor: str) -> dict[str, Any]:
        """Append an explicitly human-approved knowledge record."""
        from datetime import date
        limits = {"title": (title, 1, 160), "statement": (statement, 1, 3000), "source_ref": (source_ref, 1, 500), "evidence_summary": (evidence_summary, 1, 1200), "actor": (actor, 1, 80)}
        for name, (value, low, high) in limits.items():
            if not isinstance(value, str) or not low <= len(value.strip()) <= high:
                raise ValueError(f"{name} must be {low}-{high} characters")
        try:
            due = date.fromisoformat(review_due)
        except (TypeError, ValueError) as exc:
            raise ValueError("review_due must be an ISO date (YYYY-MM-DD)") from exc
        if due < date.today():
            raise ValueError("review_due cannot be in the past")
        entry_id = str(uuid4())
        payload = {"entry_id": entry_id, "title": title.strip(), "statement": statement.strip(), "source_ref": source_ref.strip(), "evidence_summary": evidence_summary.strip(), "review_due": due.isoformat(), "approved_by": actor.strip(), "status": "approved", "verified_knowledge": True, "content_sha256": hashlib.sha256(statement.strip().encode("utf-8")).hexdigest()}
        self.record(f"knowledge:{entry_id}", "knowledge_entry_approved", payload)
        return payload

    def update_knowledge_entry(self, entry_id: str, title: str, statement: str, source_ref: str, evidence_summary: str, review_due: str, actor: str) -> dict[str, Any]:
        """Append a corrected version; prior versions remain in the audit ledger."""
        from datetime import date
        if not isinstance(entry_id, str) or not entry_id.strip() or len(entry_id) > 80:
            raise ValueError("entry_id must be 1-80 characters")
        fields = {"title": (title, 1, 160), "statement": (statement, 1, 3000), "source_ref": (source_ref, 1, 500), "evidence_summary": (evidence_summary, 1, 1200), "actor": (actor, 1, 80)}
        for name, (value, low, high) in fields.items():
            if not isinstance(value, str) or not low <= len(value.strip()) <= high:
                raise ValueError(f"{name} must be {low}-{high} characters")
        try:
            due = date.fromisoformat(review_due)
        except (TypeError, ValueError) as exc:
            raise ValueError("review_due must be an ISO date (YYYY-MM-DD)") from exc
        if due < date.today():
            raise ValueError("review_due cannot be in the past")
        current = next((item for item in self.list_verified_knowledge(100) if item["entry_id"] == entry_id), None)
        if current is None:
            raise ValueError("knowledge entry not found")
        if current["status"] in {"suspended", "revoked"}:
            raise ValueError("suspended or revoked knowledge cannot be edited")
        payload = dict(current)
        payload.update({"title": title.strip(), "statement": statement.strip(), "source_ref": source_ref.strip(), "evidence_summary": evidence_summary.strip(), "review_due": due.isoformat(), "approved_by": actor.strip(), "version": int(current.get("version", 1)) + 1, "status": "approved", "verified_knowledge": True, "content_sha256": hashlib.sha256(statement.strip().encode("utf-8")).hexdigest()})
        self.record(f"knowledge:{entry_id}", "knowledge_entry_updated", payload)
        return payload

    def set_knowledge_status(self, entry_id: str, status: str, reason: str, actor: str) -> dict[str, Any]:
        """Append a human governance decision for an approved knowledge entry."""
        if status not in {"suspended", "revoked"}:
            raise ValueError("status must be suspended or revoked")
        if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 240:
            raise ValueError("reason must be 1-240 characters")
        if not isinstance(actor, str) or not 1 <= len(actor.strip()) <= 80:
            raise ValueError("actor must be 1-80 characters")
        current = next((item for item in self.list_verified_knowledge(100) if item["entry_id"] == entry_id), None)
        if current is None:
            raise ValueError("knowledge entry not found")
        if current["status"] == "revoked":
            raise ValueError("revoked knowledge is terminal")
        if current["status"] == status:
            raise ValueError("knowledge already has requested status")
        payload = {"entry_id": entry_id, "status": status, "reason": reason.strip(), "actor": actor.strip(), "version": int(current.get("version", 1))}
        self.record(f"knowledge:{entry_id}", "knowledge_entry_status_changed", payload)
        return payload

    @staticmethod
    def _knowledge_review_is_stale(review_due: str, today=None) -> bool:
        from datetime import date
        current_date = today or date.today()
        return date.fromisoformat(review_due) < current_date

    def list_verified_knowledge(self, limit: int = 50) -> list[dict[str, Any]]:
        """List latest approved knowledge versions; overdue entries are marked stale."""
        from datetime import date
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        with self._lock, self._connect() as db:
            rows = db.execute("SELECT event_type, payload_json FROM audit_events WHERE event_type IN (?, ?, ?) ORDER BY event_id ASC", ("knowledge_entry_approved", "knowledge_entry_updated", "knowledge_entry_status_changed")).fetchall()
        latest = {}
        for row in rows:
            payload = json.loads(row["payload_json"])
            entry_id = payload.get("entry_id")
            if not entry_id:
                continue
            if row["event_type"] in {"knowledge_entry_approved", "knowledge_entry_updated"}:
                latest[entry_id] = payload
            elif entry_id in latest:
                latest[entry_id]["status"] = payload["status"]
                latest[entry_id]["governance_reason"] = payload.get("reason")
                latest[entry_id]["governance_actor"] = payload.get("actor")
        result = []
        for item in latest.values():
            item = dict(item)
            if item.get("status") == "approved" and self._knowledge_review_is_stale(item["review_due"]):
                item["status"] = "stale"
            item["verified_knowledge"] = item.get("status") == "approved"
            result.append(item)
        result.sort(key=lambda item: item.get("entry_id", ""), reverse=True)
        return result[:limit]

    def find_prior_experiences(self, task_sha256: str, limit: int = 5) -> list[dict[str, Any]]:
        """Rank exact-task experiences using bounded metadata-only signals."""
        if not isinstance(task_sha256, str) or len(task_sha256) != 64:
            raise ValueError("task_sha256 must be a 64-character SHA-256 hex digest")
        try:
            int(task_sha256, 16)
        except ValueError as exc:
            raise ValueError("task_sha256 must be hexadecimal") from exc
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 20:
            raise ValueError("limit must be between 1 and 20")
        with self._lock, self._connect() as db:
            rows = db.execute("SELECT event_id, run_id, event_type, payload_json FROM audit_events WHERE event_type IN ('request_authorized', 'run_completed', 'run_feedback_recorded') ORDER BY event_id DESC").fetchall()
        requests, completed, feedback = {}, {}, {}
        for row in rows:
            payload = json.loads(row["payload_json"])
            rid = row["run_id"]
            if row["event_type"] == "request_authorized" and payload.get("task_sha256") == task_sha256:
                requests[rid] = row["event_id"]
            elif row["event_type"] == "run_completed" and rid not in completed:
                completed[rid] = payload
            elif row["event_type"] == "run_feedback_recorded" and rid not in feedback:
                feedback[rid] = payload
        run_ids = [rid for rid in requests if rid in completed]
        ratings = {feedback[rid].get("rating") for rid in run_ids if rid in feedback}
        has_conflicting_feedback = "helpful" in ratings and "unhelpful" in ratings
        run_ids.sort(key=lambda rid: requests[rid], reverse=True)
        result = []
        for recency_index, rid in enumerate(run_ids):
            outcome, signal = completed[rid], feedback.get(rid, {})
            rating, category = signal.get("rating"), signal.get("category")
            memory_state = self.get_experience_state(rid)["state"]
            if memory_state != "active":
                continue
            score = 50
            if rating == "helpful":
                score += 10
            elif rating == "unhelpful":
                score -= 10
            if rating == "unhelpful" and category in {"accuracy", "safety"}:
                score -= 15
            score -= min(recency_index, 10) * 2
            score = max(0, min(100, score))
            if has_conflicting_feedback:
                trust_state = "conflicting_feedback_review_required"
            elif rating == "unhelpful" and category in {"accuracy", "safety"}:
                trust_state = "negative_feedback_review_required"
            elif rating == "helpful":
                trust_state = "positive_feedback_unverified"
            elif rating == "unhelpful":
                trust_state = "negative_feedback_unverified"
            else:
                trust_state = "unrated_unverified"
            result.append({
                "workflow": outcome.get("workflow"),
                "status": outcome.get("status"),
                "selected_agent": outcome.get("selected_agent"),
                "subtask_count": outcome.get("subtask_count", 0),
                "feedback_rating": rating,
                "feedback_category": category,
                "trust_state": trust_state,
                "relevance_score": score,
                "relevance_basis": "exact_task_hash_feedback_and_recency_metadata",
                "conflicting_feedback_detected": has_conflicting_feedback,
                "memory_state": memory_state,
                "may_be_used_as_verified_knowledge": False,
            })
        result.sort(key=lambda item: item["relevance_score"], reverse=True)
        return result

    def execution_enabled(self) -> bool:
        with self._lock, self._connect() as db:
            row = db.execute("SELECT execution_enabled FROM authority_state WHERE singleton=1").fetchone()
        return bool(row["execution_enabled"]) if row else False

    def set_execution_enabled(self, enabled: bool) -> None:
        with self._lock, self._connect() as db:
            db.execute(
                "UPDATE authority_state SET execution_enabled=?, updated_at=? WHERE singleton=1",
                (1 if enabled else 0, time.time()),
            )
            db.commit()

    def verify(self) -> dict[str, Any]:
        with self._lock, self._connect() as db:
            rows = db.execute("SELECT * FROM audit_events ORDER BY event_id ASC").fetchall()
        previous = GENESIS_HASH
        for row in rows:
            event = {
                "event_uuid": row["event_uuid"],
                "occurred_at": row["occurred_at"],
                "run_id": row["run_id"],
                "event_type": row["event_type"],
                "payload_json": row["payload_json"],
                "previous_hash": row["previous_hash"],
            }
            expected = self._hash(event)
            if row["previous_hash"] != previous or row["event_hash"] != expected:
                raise AuditIntegrityError(f"audit chain integrity failure at event_id={row['event_id']}")
            previous = row["event_hash"]
        return {"valid": True, "event_count": len(rows), "head_hash": previous}


class ExecutionAuthority:
    """Process-level emergency stop and strict request limits."""

    def __init__(self, audit: AuditLedger | None = None) -> None:
        self.audit = audit or AuditLedger()
        self._stopped = threading.Event()
        env_enabled = os.getenv("BRAHMA_AGENT_EXECUTION_ENABLED", "true").strip().lower() in {"1", "true", "yes"}
        if not env_enabled or not self.audit.execution_enabled():
            self._stopped.set()

    @property
    def enabled(self) -> bool:
        if self._stopped.is_set():
            return False
        if not self.audit.execution_enabled():
            self._stopped.set()
            return False
        return True

    def assert_enabled(self) -> None:
        # Read the persisted switch on every request so all API workers honour stop.
        if self._stopped.is_set() or not self.audit.execution_enabled():
            self._stopped.set()
            raise ExecutionDisabledError("Agent execution is disabled by BRAHMA emergency stop.")

    def emergency_stop(self, actor: str = "admin") -> None:
        self.audit.set_execution_enabled(False)
        self._stopped.set()
        self.audit.record("system", "emergency_stop", {"actor": actor})

    def resume(self, actor: str = "admin") -> None:
        # The deployment-level kill switch cannot be overridden by an API call.
        if os.getenv("BRAHMA_AGENT_EXECUTION_ENABLED", "true").strip().lower() not in {"1", "true", "yes"}:
            raise ExecutionDisabledError("BRAHMA_AGENT_EXECUTION_ENABLED is disabled by deployment policy.")
        self.audit.verify()
        self.audit.record("system", "execution_resumed", {"actor": actor})
        self.audit.set_execution_enabled(True)
        self._stopped.clear()

    def authorize_request(self, *, run_id: str, task: str, workflow: str) -> None:
        self.assert_enabled()
        # Fail closed if the persisted audit chain has been modified or corrupted.
        self.audit.verify()
        if workflow not in {"single", "multi_agent"}:
            raise PermissionError("workflow is not allowed")
        if not isinstance(task, str) or not task.strip() or len(task) > 8000:
            raise ValueError("task must be between 1 and 8000 characters")
        self.audit.record(run_id, "request_authorized", {
            "workflow": workflow,
            "task_sha256": hashlib.sha256(task.encode("utf-8")).hexdigest(),
            "task_characters": len(task),
            "max_specialist_subtasks": 3 if workflow == "multi_agent" else 1,
            "external_tools_allowed": False,
            "human_approval_required_for_side_effects": True,
        })
