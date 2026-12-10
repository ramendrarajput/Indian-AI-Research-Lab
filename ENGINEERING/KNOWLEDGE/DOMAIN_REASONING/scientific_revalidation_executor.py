"""SAEL-approved lease executor for the scientific revalidation queue."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from uuid import uuid4


class ScientificRevalidationExecutor:
    """Claims one queue job atomically and runs a trusted Runtime callback.

    The queue database is shared; execution authorization is requested for every
    claim and requires a human approval reference through SecurityManager.
    """

    def __init__(self, *, queue: Any, runner: Callable[[dict[str, Any]], Any]):
        if queue is None or not callable(runner):
            raise TypeError("queue and trusted runner are required")
        self.queue = queue
        self.runner = runner
        with self.queue._connect() as connection:
            columns = {row[1] for row in connection.execute(
                "PRAGMA table_info(scientific_revalidation_jobs)"
            )}
            migrations = {
                "lease_owner": "ALTER TABLE scientific_revalidation_jobs ADD COLUMN lease_owner TEXT",
                "lease_expires_at": "ALTER TABLE scientific_revalidation_jobs ADD COLUMN lease_expires_at TEXT",
                "lease_generation": "ALTER TABLE scientific_revalidation_jobs ADD COLUMN lease_generation INTEGER NOT NULL DEFAULT 0",
                "attempt_count": "ALTER TABLE scientific_revalidation_jobs ADD COLUMN attempt_count INTEGER NOT NULL DEFAULT 0",
                "max_attempts": "ALTER TABLE scientific_revalidation_jobs ADD COLUMN max_attempts INTEGER NOT NULL DEFAULT 3",
                "result_json": "ALTER TABLE scientific_revalidation_jobs ADD COLUMN result_json TEXT",
                "last_error": "ALTER TABLE scientific_revalidation_jobs ADD COLUMN last_error TEXT",
            }
            for name, sql in migrations.items():
                if name not in columns:
                    connection.execute(sql)

    def _authorize(self, action: str, resource: str, approval_reference: str | None = None):
        decision = self.queue.authorizer(
            principal_id=self.queue.principal_id,
            action=action,
            resource=resource,
            approval_reference=approval_reference,
        )
        if not bool(getattr(decision, "allowed", decision)):
            raise PermissionError(f"SAEL denied {action} on {resource}")

    def claim_next(
        self, *, approval_reference: str, lease_seconds: int = 120,
        max_attempts: int = 3,
    ) -> dict[str, Any] | None:
        if not isinstance(approval_reference, str) or not approval_reference.strip():
            raise PermissionError("human approval reference is required")
        if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int) or not 5 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be from 5 to 3600")
        if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or not 1 <= max_attempts <= 10:
            raise ValueError("max_attempts must be from 1 to 10")

        now = datetime.now(timezone.utc)
        now_text = now.isoformat()
        with self.queue._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            expired = db.execute(
                "SELECT * FROM scientific_revalidation_jobs WHERE status='running' AND lease_expires_at <= ? ORDER BY priority, created_at, job_id",
                (now_text,),
            ).fetchall()
            # Lease recovery is itself a privileged state transition. Authorize
            # each affected model before changing any durable queue state,
            # including the no-queued-job/dead-letter path.
            authorized_expired_ids = set()
            for old in expired:
                integrity = self.queue._verify_event_chain_in_connection(
                    db, job_id=old["job_id"]
                )
                if not integrity["valid"]:
                    raise RuntimeError(
                        "revalidation event journal integrity check failed at sequence "
                        f"{integrity.get('failed_sequence')}"
                    )
                resource = "scientific-validation/model/{}/revalidation-execution".format(old["model_id"])
                self._authorize(
                    "scientific_validation.revalidation.execute",
                    resource,
                    approval_reference,
                )
                authorized_expired_ids.add(old["job_id"])
                status = "dead_letter" if old["attempt_count"] >= old["max_attempts"] else "queued"
                db.execute(
                    "UPDATE scientific_revalidation_jobs SET status=?, lease_owner=NULL, lease_expires_at=NULL, last_error='execution_lease_expired' WHERE job_id=?",
                    (status, old["job_id"]),
                )
                self.queue.append_event(
                    db, job_id=old["job_id"], event_type="lease_expired",
                    previous_status="running", new_status=status,
                    principal_id=self.queue.principal_id,
                    authorization_reason="lease_recovery", created_at=now_text,
                    lease_generation=old["lease_generation"],
                )
            row = db.execute(
                "SELECT * FROM scientific_revalidation_jobs WHERE status='queued' ORDER BY priority, created_at, job_id LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            integrity = self.queue._verify_event_chain_in_connection(
                db, job_id=row["job_id"]
            )
            if not integrity["valid"]:
                raise RuntimeError(
                    "revalidation event journal integrity check failed at sequence "
                    f"{integrity.get('failed_sequence')}"
                )
            resource = "scientific-validation/model/{}/revalidation-execution".format(row["model_id"])
            if row["job_id"] not in authorized_expired_ids:
                self._authorize("scientific_validation.revalidation.execute", resource, approval_reference)
            owner = str(uuid4())
            expiry = (now + timedelta(seconds=lease_seconds)).isoformat()
            updated = db.execute(
                "UPDATE scientific_revalidation_jobs SET status='running', lease_owner=?, lease_expires_at=?, lease_generation=lease_generation+1, attempt_count=attempt_count+1, max_attempts=? WHERE job_id=? AND status='queued'",
                (owner, expiry, max_attempts, row["job_id"]),
            ).rowcount
            if updated != 1:
                raise RuntimeError("atomic claim lost; retry")
            self.queue.append_event(
                db, job_id=row["job_id"], event_type="claimed",
                previous_status="queued", new_status="running",
                principal_id=self.queue.principal_id,
                authorization_reason="sael_approved_execution", created_at=now_text,
                lease_generation=row["lease_generation"] + 1,
            )
            job = dict(db.execute(
                "SELECT * FROM scientific_revalidation_jobs WHERE job_id=?", (row["job_id"],)
            ).fetchone())
            job["plan"] = json.loads(job["plan_json"])
            return job

    def _finish(self, job: dict[str, Any], *, status: str, event: str,
                reason: str, result: Any = None, error: str | None = None):
        job_id = job["job_id"]
        self._authorize(
            "scientific_validation.revalidation.complete",
            "scientific-validation/revalidation-job/{}".format(job_id),
        )
        now = datetime.now(timezone.utc).isoformat()
        with self.queue._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM scientific_revalidation_jobs WHERE job_id=?", (job_id,)
            ).fetchone()
            if (
                row is None
                or row["status"] != "running"
                or row["lease_owner"] != job["lease_owner"]
                or row["lease_generation"] != job["lease_generation"]
            ):
                raise PermissionError("worker no longer owns this execution lease")
            if row["lease_expires_at"] <= now:
                raise PermissionError("execution lease expired before completion")
            # Validate and serialize before changing durable job state. A malformed
            # runner result must not leave the job marked completed without a result.
            result_json = (
                json.dumps(
                    result, sort_keys=True, separators=(",", ":"),
                    ensure_ascii=False, allow_nan=False,
                )
                if result is not None else None
            )
            db.execute(
                "UPDATE scientific_revalidation_jobs SET status=?, result_json=?, last_error=?, lease_owner=NULL, lease_expires_at=NULL WHERE job_id=? AND status='running' AND lease_owner=? AND lease_generation=?",
                (status, result_json, error[:2000] if error else None, job_id, job["lease_owner"], job["lease_generation"]),
            )
            if db.execute("SELECT changes()").fetchone()[0] != 1:
                raise PermissionError("lease fencing rejected stale completion")
            self.queue.append_event(
                db, job_id=job_id, event_type=event,
                previous_status="running", new_status=status,
                principal_id=self.queue.principal_id,
                authorization_reason=reason, created_at=now,
                lease_generation=job["lease_generation"],
            )
            return dict(db.execute(
                "SELECT * FROM scientific_revalidation_jobs WHERE job_id=?", (job_id,)
            ).fetchone())

    def execute_next(
        self, *, approval_reference: str, lease_seconds: int = 120,
        max_attempts: int = 3,
    ) -> dict[str, Any] | None:
        job = self.claim_next(
            approval_reference=approval_reference,
            lease_seconds=lease_seconds,
            max_attempts=max_attempts,
        )
        if job is None:
            return None
        try:
            result = self.runner(job["plan"])
            # Validate inside the runner failure boundary so bad output is
            # recorded as a retryable failure instead of stranding the lease.
            json.dumps(
                result, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            )
        except Exception as exc:
            retryable = job["attempt_count"] < job["max_attempts"]
            status = "queued" if retryable else "dead_letter"
            finished = self._finish(
                job, status=status, event="execution_failed",
                reason="retryable_failure" if retryable else "retry_exhausted",
                error="{}: {}".format(type(exc).__name__, exc),
            )
            return {"status": status, "job": finished, "error": str(exc)}
        finished = self._finish(
            job, status="completed", event="completed",
            reason="lease_owner_completed", result=result,
        )
        return {"status": "completed", "job": finished, "result": result}
