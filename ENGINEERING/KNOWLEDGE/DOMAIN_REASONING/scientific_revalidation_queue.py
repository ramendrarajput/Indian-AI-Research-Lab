"""Durable, authorization-gated scientific revalidation work queue.

The queue stores plans only. It never executes models or grants execution authority.
A trusted caller must authorize enqueueing and separately authorize any later
execution attempt at the Runtime/SAEL boundary.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping
from uuid import uuid4


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


class SQLiteScientificRevalidationQueue:
    """SQLite-backed idempotent queue with an append-only transition journal."""

    def __init__(
        self,
        database: str | Path,
        *,
        authorizer: Callable[..., Any],
        principal_id: str,
    ) -> None:
        if not callable(authorizer):
            raise TypeError("authorizer must be callable")
        if not isinstance(principal_id, str) or not principal_id.strip():
            raise ValueError("principal_id must be a non-empty string")
        self.database = str(database)
        self.authorizer = authorizer
        self.principal_id = principal_id
        with self._connect() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS scientific_revalidation_jobs (
                    job_id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    model_id TEXT NOT NULL,
                    priority INTEGER NOT NULL,
                    plan_json TEXT NOT NULL,
                    plan_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS scientific_revalidation_job_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    previous_status TEXT,
                    new_status TEXT NOT NULL,
                    principal_id TEXT NOT NULL,
                    authorization_reason TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(job_id) REFERENCES scientific_revalidation_jobs(job_id)
                );
            """)

    def _connect(self):
        connection = sqlite3.connect(self.database, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        return connection

    def _authorize(self, *, action: str, resource: str) -> None:
        decision = self.authorizer(
            principal_id=self.principal_id, action=action, resource=resource
        )
        if not bool(getattr(decision, "allowed", decision)):
            raise PermissionError(f"SAEL denied {action} on {resource}")

    @staticmethod
    def _job_resource(model_id: str) -> str:
        return f"scientific-validation/model/{model_id}/revalidation-queue"

    def enqueue_plan(self, impact_plan: Mapping[str, Any], *, idempotency_key: str) -> dict[str, Any]:
        if not isinstance(impact_plan, Mapping):
            raise TypeError("impact_plan must be a mapping")
        if impact_plan.get("execution_started") is not False:
            raise ValueError("impact plan must explicitly state execution_started=false")
        plan = impact_plan.get("revalidation_plan")
        if not isinstance(plan, list):
            raise ValueError("impact plan revalidation_plan must be a list")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("idempotency_key must be a non-empty string")

        prepared = []
        seen_models = set()
        for item in plan:
            if not isinstance(item, Mapping):
                raise TypeError("each revalidation plan entry must be a mapping")
            model_id = item.get("model_id")
            priority = item.get("priority")
            if not isinstance(model_id, str) or not model_id.strip():
                raise ValueError("plan model_id must be a non-empty string")
            if model_id in seen_models:
                raise ValueError(f"duplicate model_id in revalidation plan: {model_id}")
            seen_models.add(model_id)
            if isinstance(priority, bool) or not isinstance(priority, int) or priority < 0:
                raise ValueError("plan priority must be a non-negative integer")
            if item.get("execution_authorized") is not False:
                raise ValueError("impact plan entries must not claim execution authorization")
            plan_json = _canonical(dict(item))
            prepared.append({
                "model_id": model_id,
                "priority": priority,
                "plan_json": plan_json,
                "plan_hash": hashlib.sha256(plan_json.encode("utf-8")).hexdigest(),
                "idempotency_key": hashlib.sha256(
                    f"{idempotency_key}:{model_id}".encode()
                ).hexdigest(),
            })

        prepared.sort(key=lambda value: (value["priority"], value["model_id"]))
        # Authorize the complete batch before opening a write transaction. A denied
        # model therefore cannot leave earlier models partially enqueued.
        for item in prepared:
            self._authorize(
                action="scientific_validation.revalidation.enqueue",
                resource=self._job_resource(item["model_id"]),
            )

        results = []
        # One transaction covers every model and journal row. Any conflict or
        # database error rolls the entire batch back.
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            for item in prepared:
                existing = connection.execute(
                    "SELECT * FROM scientific_revalidation_jobs WHERE idempotency_key=?",
                    (item["idempotency_key"],),
                ).fetchone()
                if existing:
                    if existing["plan_sha256"] != item["plan_hash"]:
                        raise ValueError("idempotency key reused with a different plan")
                    results.append(dict(existing) | {"created": False})
                    continue

                job_id = str(uuid4())
                now = datetime.now(timezone.utc).isoformat()
                connection.execute(
                    """INSERT INTO scientific_revalidation_jobs
                    (job_id,idempotency_key,model_id,priority,plan_json,plan_sha256,status,created_at)
                    VALUES (?,?,?,?,?,?,?,?)""",
                    (job_id, item["idempotency_key"], item["model_id"],
                     item["priority"], item["plan_json"], item["plan_hash"],
                     "queued", now),
                )
                connection.execute(
                    """INSERT INTO scientific_revalidation_job_events
                    (job_id,event_type,previous_status,new_status,principal_id,authorization_reason,created_at)
                    VALUES (?,?,?,?,?,?,?)""",
                    (job_id, "enqueued", None, "queued", self.principal_id,
                     "sael_authorized", now),
                )
                row = connection.execute(
                    "SELECT * FROM scientific_revalidation_jobs WHERE job_id=?",
                    (job_id,),
                ).fetchone()
                results.append(dict(row) | {"created": True})

        return {
            "status": "queued" if results else "empty_plan",
            "jobs": results,
            "execution_started": False,
            "requires_separate_sael_execution_authorization": True,
        }

    def list_jobs(self, *, status: str | None = None) -> list[dict[str, Any]]:
        self._authorize(action="scientific_validation.revalidation.queue.read",
                        resource="scientific-validation/revalidation-queue")
        with self._connect() as connection:
            if status is None:
                rows = connection.execute(
                    "SELECT * FROM scientific_revalidation_jobs ORDER BY priority,created_at,job_id"
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM scientific_revalidation_jobs WHERE status=? ORDER BY priority,created_at,job_id",
                    (status,),
                ).fetchall()
            return [dict(row) for row in rows]

    def list_events(self, *, job_id: str) -> list[dict[str, Any]]:
        if not isinstance(job_id, str) or not job_id.strip():
            raise ValueError("job_id must be a non-empty string")
        self._authorize(action="scientific_validation.revalidation.queue.read",
                        resource=f"scientific-validation/revalidation-job/{job_id}")
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM scientific_revalidation_job_events WHERE job_id=? ORDER BY sequence",
                (job_id,),
            ).fetchall()
            return [dict(row) for row in rows]
