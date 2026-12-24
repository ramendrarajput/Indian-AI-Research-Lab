"""SQLite-backed durable task state journal for orchestration recovery.

The journal stores lifecycle metadata, not task inputs or outputs. Callers must
not blindly replay RUNNING tasks after restart: their external side effects may
be unknown and require reconciliation using the task's idempotency key.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any


VALID_STATES = frozenset({"PENDING", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED", "SKIPPED", "RECONCILIATION_REQUIRED"})


class SQLiteTaskStateStore:
    """Small transactional task journal backed by SQLite."""

    def __init__(self, database: str | Path) -> None:
        self.database = str(database)
        self._memory_connection = (
            sqlite3.connect(":memory:", timeout=5.0)
            if self.database == ":memory:" else None
        )
        if self._memory_connection is None:
            Path(self.database).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS task_state (
                    task_id TEXT PRIMARY KEY,
                    state TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
                    idempotency_key TEXT,
                    error TEXT,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            columns = {
                row["name"] for row in connection.execute("PRAGMA table_info(task_state)")
            }
            for name in ("orchestration_session_id", "principal_id"):
                if name not in columns:
                    connection.execute(f"ALTER TABLE task_state ADD COLUMN {name} TEXT")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS task_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT,
                    agent_name TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    detail TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = self._memory_connection or sqlite3.connect(self.database, timeout=5.0)
        connection.row_factory = sqlite3.Row
        return connection

    def create_pending(
        self, *, task_id: str, idempotency_key: str | None = None,
        orchestration_session_id: str | None = None, principal_id: str | None = None,
    ) -> bool:
        """Create a task identity once; never reset or overwrite an existing task."""
        if not task_id:
            raise ValueError("task_id is required.")
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO task_state(
                    task_id, state, attempts, idempotency_key, error,
                    orchestration_session_id, principal_id, updated_at
                ) VALUES (?, 'PENDING', 0, ?, NULL, ?, ?, CURRENT_TIMESTAMP)
                """,
                (task_id, idempotency_key, orchestration_session_id, principal_id),
            )
        return cursor.rowcount == 1

    def create_pending_batch(
        self, tasks: list[tuple[str, str | None]], *,
        orchestration_session_id: str | None = None,
        principal_id: str | None = None,
    ) -> str | None:
        """Atomically register a fresh schedule; return the conflicting task ID."""
        if not tasks or any(not task_id for task_id, _ in tasks):
            raise ValueError("A non-empty batch of task IDs is required.")
        task_ids = [task_id for task_id, _ in tasks]
        if len(task_ids) != len(set(task_ids)):
            raise ValueError("Task IDs in a batch must be unique.")
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            for task_id in task_ids:
                exists = connection.execute(
                    "SELECT 1 FROM task_state WHERE task_id=?", (task_id,)
                ).fetchone()
                if exists is not None:
                    connection.rollback()
                    return task_id
            connection.executemany(
                """
                INSERT INTO task_state(
                    task_id, state, attempts, idempotency_key, error,
                    orchestration_session_id, principal_id, updated_at
                ) VALUES (?, 'PENDING', 0, ?, NULL, ?, ?, CURRENT_TIMESTAMP)
                """,
                [(task_id, key, orchestration_session_id, principal_id) for task_id, key in tasks],
            )
            connection.executemany(
                """
                INSERT INTO task_events(task_id, agent_name, event_type, detail)
                VALUES (?, 'orchestration-coordinator', 'STATE_PENDING', 'Schedule registered')
                """,
                [(task_id,) for task_id, _ in tasks],
            )
            connection.commit()
            return None
        except Exception:
            connection.rollback()
            raise

    def claim_pending(
        self, *, task_id: str, idempotency_key: str | None = None,
        orchestration_session_id: str | None = None, principal_id: str | None = None,
    ) -> bool:
        """Atomically claim a never-started task for its first execution attempt."""
        if not task_id:
            raise ValueError("task_id is required.")
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT idempotency_key, orchestration_session_id, principal_id "
                "FROM task_state WHERE task_id=? AND state='PENDING' AND attempts=0",
                (task_id,),
            ).fetchone()
            if existing is None:
                connection.rollback()
                return False
            if (existing["orchestration_session_id"] != orchestration_session_id
                    or existing["principal_id"] != principal_id):
                connection.rollback()
                return False
            old_key = existing["idempotency_key"]
            if old_key is not None and idempotency_key not in (None, old_key):
                connection.rollback()
                raise ValueError("Task idempotency_key does not match the registered identity.")
            cursor = connection.execute(
                """
                UPDATE task_state
                SET state='RUNNING', attempts=1,
                    idempotency_key=COALESCE(idempotency_key, ?),
                    error=NULL, updated_at=CURRENT_TIMESTAMP
                WHERE task_id=? AND state='PENDING' AND attempts=0
                """,
                (idempotency_key, task_id),
            )
            if cursor.rowcount == 1:
                connection.execute(
                    """
                    INSERT INTO task_events(task_id, agent_name, event_type, detail)
                    VALUES (?, 'orchestration-coordinator', 'STATE_RUNNING', 'Execution claimed')
                    """,
                    (task_id,),
                )
            connection.commit()
            return cursor.rowcount == 1
        except Exception:
            connection.rollback()
            raise

    def record(
        self,
        *,
        task_id: str,
        state: str,
        attempts: int = 0,
        idempotency_key: str | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        if not task_id or state not in VALID_STATES or attempts < 0:
            raise ValueError("Invalid task state record.")
        allowed_transitions = {
            "PENDING": {"PENDING", "RUNNING", "FAILED", "CANCELLED", "SKIPPED"},
            "RUNNING": {"RUNNING", "SUCCEEDED", "FAILED", "CANCELLED", "RECONCILIATION_REQUIRED"},
            "RECONCILIATION_REQUIRED": {"RECONCILIATION_REQUIRED"},
            "SUCCEEDED": {"SUCCEEDED"},
            "FAILED": {"FAILED"},
            "CANCELLED": {"CANCELLED"},
            "SKIPPED": {"SKIPPED"},
        }
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT state, idempotency_key FROM task_state WHERE task_id=?",
                (task_id,),
            ).fetchone()
            if existing is not None:
                if state not in allowed_transitions[existing["state"]]:
                    connection.rollback()
                    raise ValueError(
                        f"Illegal task state transition: {existing['state']} -> {state}"
                    )
                old_key = existing["idempotency_key"]
                if old_key is not None and idempotency_key not in (None, old_key):
                    connection.rollback()
                    raise ValueError("Task idempotency_key is immutable once assigned.")
                old_attempts = connection.execute(
                    "SELECT attempts FROM task_state WHERE task_id=?", (task_id,)
                ).fetchone()["attempts"]
                if attempts < old_attempts:
                    connection.rollback()
                    raise ValueError("Task attempt count cannot decrease.")
            connection.execute(
                """
                INSERT INTO task_state(task_id, state, attempts, idempotency_key, error, updated_at)
                VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(task_id) DO UPDATE SET
                    state=excluded.state,
                    attempts=excluded.attempts,
                    idempotency_key=COALESCE(task_state.idempotency_key, excluded.idempotency_key),
                    error=excluded.error,
                    updated_at=CURRENT_TIMESTAMP
                """,
                (task_id, state, attempts, idempotency_key, error),
            )
            connection.commit()
        return self.get(task_id)

    def get(self, task_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT task_id, state, attempts, idempotency_key, error, "
                "orchestration_session_id, principal_id, updated_at "
                "FROM task_state WHERE task_id = ?",
                (task_id,),
            ).fetchone()
        return dict(row) if row is not None else None

    def append_event(
        self, *, event_type: str, agent_name: str,
        task_id: str | None = None, detail: str | None = None,
    ) -> dict[str, Any]:
        """Append an immutable execution event to the task timeline."""
        if not event_type or not agent_name:
            raise ValueError("event_type and agent_name are required.")
        with self._connect() as connection:
            cursor = connection.execute(
                "INSERT INTO task_events(task_id, agent_name, event_type, detail) "
                "VALUES (?, ?, ?, ?)",
                (task_id, agent_name, event_type, detail),
            )
            event_id = cursor.lastrowid
            row = connection.execute(
                "SELECT event_id, task_id, agent_name, event_type, detail, created_at "
                "FROM task_events WHERE event_id = ?",
                (event_id,),
            ).fetchone()
        return dict(row)

    def list_events(self, task_id: str) -> list[dict[str, Any]]:
        """Return a task's append-only timeline in insertion order."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT event_id, task_id, agent_name, event_type, detail, created_at "
                "FROM task_events WHERE task_id = ? ORDER BY event_id",
                (task_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_reconciliation_required(self) -> list[dict[str, Any]]:
        """Return uncertain tasks awaiting an explicit reconciliation decision."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT task_id, state, attempts, idempotency_key, error, "
                "orchestration_session_id, principal_id, updated_at "
                "FROM task_state WHERE state='RECONCILIATION_REQUIRED' "
                "ORDER BY updated_at, task_id"
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_interrupted_running(self) -> list[dict[str, Any]]:
        """Atomically quarantine all RUNNING tasks after a Runtime restart."""
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                "SELECT task_id FROM task_state WHERE state='RUNNING' ORDER BY task_id"
            ).fetchall()
            task_ids = [row["task_id"] for row in rows]
            if task_ids:
                connection.execute(
                    """
                    UPDATE task_state
                    SET state='RECONCILIATION_REQUIRED',
                        error=CASE
                            WHEN error IS NULL OR error='' THEN 'Runtime restarted while task was RUNNING; external outcome is unknown.'
                            ELSE error || ' | Runtime restarted while task was RUNNING; external outcome is unknown.'
                        END,
                        updated_at=CURRENT_TIMESTAMP
                    WHERE state='RUNNING'
                    """
                )
                connection.executemany(
                    """
                    INSERT INTO task_events(task_id, agent_name, event_type, detail)
                    VALUES (?, 'runtime-recovery', 'TASK_QUARANTINED', 'Restart interrupted RUNNING task; replay prohibited')
                    """,
                    [(task_id,) for task_id in task_ids],
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        return [self.get(task_id) for task_id in task_ids]

    def reconcile(
        self, *, task_id: str, outcome: str, agent_name: str,
        evidence_ref: str, approval_ref: str,
        expected_attempts: int, expected_idempotency_key: str | None,
    ) -> dict[str, Any] | None:
        """Reject legacy reference-only recovery; use the authority-fenced API.

        Evidence and approval references are labels, not verified credentials.
        This compatibility entrypoint cannot establish Runtime authority,
        task ownership, evidence integrity, or approval validity.
        """
        if (not task_id or not agent_name or not evidence_ref or not approval_ref
                or outcome not in {"SUCCEEDED", "FAILED"}):
            raise ValueError("A task, terminal outcome, agent, evidence and approval are required.")
        raise PermissionError(
            "reference-only reconciliation is disabled; use reconcile_with_runtime_authority"
        )

    def reconcile_with_verified_recovery(
        self, *, verifier, revocation_controller, verification_arguments: dict[str, Any],
        task_id: str, outcome: str, agent_name: str, evidence_ref: str,
        approval_ref: str, expected_attempts: int,
        expected_idempotency_key: str | None, principal_id: str,
        session_id: str, expected_authority_epoch: int, now: int,
    ) -> dict[str, Any] | None:
        """Verify attestations and atomically reconcile under one SQLite write lock.

        The revocation controller checkpoint and Runtime/Task State tables MUST
        reside in this store's exact database file. Snapshot acceptance and
        task reconciliation then serialize on the same BEGIN IMMEDIATE lock.
        """
        if not isinstance(verification_arguments, dict):
            raise TypeError("verification_arguments must be a dictionary.")
        if str(getattr(revocation_controller, "_database", "")) != self.database:
            raise ValueError("Revocation checkpoint and Task State Store must share one database file.")
        if (verification_arguments.get("task_id") != task_id
                or verification_arguments.get("attempt") != expected_attempts
                or verification_arguments.get("idempotency_key") != expected_idempotency_key
                or verification_arguments.get("outcome") != outcome
                or verification_arguments.get("evidence_ref") != evidence_ref
                or verification_arguments.get("approval_ref") != approval_ref
                or verification_arguments.get("now") != now):
            raise PermissionError("Recovery verification arguments do not match the task transition.")
        if (not task_id or not agent_name or not principal_id or not session_id
                or outcome not in {"SUCCEEDED", "FAILED"}):
            raise ValueError("Invalid verified recovery transition.")
        connection = self._connect()
        try:
            connection.execute("PRAGMA busy_timeout = 10000")
            connection.execute("BEGIN IMMEDIATE")
            checkpoint = connection.execute(
                "SELECT version, snapshot_digest, revoked_key_ids_json, issued_at, expires_at "
                "FROM provenance_revocation_checkpoint WHERE singleton=1"
            ).fetchone()
            if checkpoint is None:
                raise PermissionError("Authenticated revocation checkpoint is unavailable.")
            if int(checkpoint["issued_at"]) > now or int(checkpoint["expires_at"]) <= now:
                raise PermissionError("Authenticated revocation checkpoint is stale or not currently valid.")
            revoked = frozenset(json.loads(checkpoint["revoked_key_ids_json"]))
            authorization = verifier.verify_with_revocation_state(
                revoked_key_ids=revoked, **verification_arguments
            )
            if (authorization.task_id != task_id
                    or authorization.attempt != expected_attempts
                    or authorization.idempotency_key != expected_idempotency_key
                    or authorization.outcome != outcome
                    or authorization.evidence_ref != evidence_ref
                    or authorization.approval_ref != approval_ref):
                raise PermissionError("Verified authorization does not match the requested task transition.")
            epoch = connection.execute(
                "SELECT authority_epoch FROM principal_authority_epochs WHERE principal_id=?",
                (principal_id,),
            ).fetchone()
            session = connection.execute(
                "SELECT principal_id, expires_at, state, authority_epoch "
                "FROM runtime_sessions WHERE session_id=?", (session_id,),
            ).fetchone()
            if (epoch is None or int(epoch["authority_epoch"]) != expected_authority_epoch
                    or session is None or session["principal_id"] != principal_id
                    or session["state"] != "ACTIVE" or int(session["expires_at"]) <= now
                    or int(session["authority_epoch"]) != expected_authority_epoch):
                connection.rollback()
                return None
            cursor = connection.execute(
                """
                UPDATE task_state SET state=?, error=?, updated_at=CURRENT_TIMESTAMP
                WHERE task_id=? AND state='RECONCILIATION_REQUIRED'
                  AND attempts=? AND idempotency_key IS ?
                  AND principal_id=? AND orchestration_session_id=?
                """,
                (outcome, f"Verified recovery; evidence_ref={evidence_ref}; approval_ref={approval_ref}",
                 task_id, expected_attempts, expected_idempotency_key, principal_id, session_id),
            )
            if cursor.rowcount != 1:
                connection.rollback()
                return None
            connection.execute(
                """
                INSERT INTO task_events(task_id, agent_name, event_type, detail)
                VALUES (?, ?, 'TASK_RECONCILED_VERIFIED', ?)
                """,
                (task_id, agent_name,
                 f"outcome={outcome}; evidence_digest={authorization.evidence_digest}; "
                 f"approval_principals={authorization.approval_principal_id}; "
                 f"revocation_version={checkpoint['version']}; "
                 f"revocation_digest={checkpoint['snapshot_digest']}; "
                 f"principal_id={principal_id}; authority_epoch={expected_authority_epoch}"),
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        return self.get(task_id)

    def reconcile_with_runtime_authority(
        self, *, task_id: str, outcome: str, agent_name: str,
        evidence_ref: str, approval_ref: str,
        expected_attempts: int, expected_idempotency_key: str | None,
        principal_id: str, session_id: str, expected_authority_epoch: int,
        now: int,
    ) -> dict[str, Any] | None:
        """Commit recovery only while the same SQLite transaction sees live authority.

        Principal revocation, session revocation, and this recovery commit all
        serialize through BEGIN IMMEDIATE on this database file.
        """
        if (not task_id or not agent_name or not evidence_ref or not approval_ref
                or outcome not in {"SUCCEEDED", "FAILED"}):
            raise ValueError("A task, terminal outcome, agent, evidence and approval are required.")
        if (not principal_id or not session_id or isinstance(expected_authority_epoch, bool)
                or not isinstance(expected_authority_epoch, int) or expected_authority_epoch < 0
                or isinstance(now, bool) or not isinstance(now, int)):
            raise ValueError("A valid Principal, session, authority epoch and timestamp are required.")
        connection = self._connect()
        try:
            connection.execute("PRAGMA busy_timeout = 10000")
            connection.execute("BEGIN IMMEDIATE")
            epoch = connection.execute(
                "SELECT authority_epoch FROM principal_authority_epochs WHERE principal_id=?",
                (principal_id,),
            ).fetchone()
            session = connection.execute(
                "SELECT principal_id, expires_at, state, authority_epoch "
                "FROM runtime_sessions WHERE session_id=?",
                (session_id,),
            ).fetchone()
            if (epoch is None or int(epoch["authority_epoch"]) != expected_authority_epoch
                    or session is None or session["principal_id"] != principal_id
                    or session["state"] != "ACTIVE" or int(session["expires_at"]) <= now
                    or int(session["authority_epoch"]) != expected_authority_epoch):
                connection.rollback()
                return None
            cursor = connection.execute(
                """
                UPDATE task_state
                SET state=?, error=?, updated_at=CURRENT_TIMESTAMP
                WHERE task_id=? AND state='RECONCILIATION_REQUIRED'
                  AND attempts=? AND idempotency_key IS ?
                  AND principal_id=? AND orchestration_session_id=?
                """,
                (
                    outcome,
                    f"Reconciled from verified evidence; evidence_ref={evidence_ref}; approval_ref={approval_ref}",
                    task_id, expected_attempts, expected_idempotency_key,
                    principal_id, session_id,
                ),
            )
            if cursor.rowcount != 1:
                connection.rollback()
                return None
            connection.execute(
                """
                INSERT INTO task_events(task_id, agent_name, event_type, detail)
                VALUES (?, ?, 'TASK_RECONCILED', ?)
                """,
                (
                    task_id, agent_name,
                    f"outcome={outcome}; evidence_ref={evidence_ref}; approval_ref={approval_ref}; "
                    f"principal_id={principal_id}; authority_epoch={expected_authority_epoch}",
                ),
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        return self.get(task_id)

    def list_incomplete(self) -> list[dict[str, Any]]:
        """Return tasks needing reconciliation; do not imply safe automatic replay."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT task_id, state, attempts, idempotency_key, error, "
                "orchestration_session_id, principal_id, updated_at "
                "FROM task_state WHERE state IN ('PENDING', 'RUNNING', 'FAILED', 'CANCELLED', 'SKIPPED', 'RECONCILIATION_REQUIRED') "
                "ORDER BY updated_at, task_id"
            ).fetchall()
        return [dict(row) for row in rows]
