"""Runtime-owned fail-closed execution boundary for protected Agent actions."""
from __future__ import annotations
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Callable
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import AuthorizationRequest, SecurityManager
from ENGINEERING.CORE.IMPLEMENTATION.agent_budget_ledger import AgentResourceBudget
from ENGINEERING.AGENTS.ORCHESTRATION.emergency_stop_controller import EmergencyStopController

class SecureExecutionError(PermissionError):
    """Protected execution was denied or could not be safely completed."""

class SecureAgentExecutor:
    """Fail-closed execution gate with durable duplicate/replay suppression.

    A journal row left in started after a crash is not replayed because an
    external side effect may already have happened. Reconciliation requires
    a provider-specific idempotency check; this class never guesses.
    """
    def __init__(self, *, security_manager: SecurityManager, stop_controller: EmergencyStopController, budget_ledger: Any, journal_path: str | Path) -> None:
        if not isinstance(security_manager, SecurityManager):
            raise TypeError("trusted SecurityManager required")
        if not callable(getattr(stop_controller, "assert_running", None)) or not callable(getattr(stop_controller, "consume_budget", None)):
            raise TypeError("trusted EmergencyStopController required")
        if not callable(getattr(budget_ledger, "consume", None)) or not callable(getattr(budget_ledger, "snapshot", None)):
            raise TypeError("trusted budget ledger with consume() and snapshot() required")
        if not callable(getattr(stop_controller, "is_bound_to_budget_ledger", None)):
            raise TypeError("EmergencyStopController must expose trusted budget binding verification")
        if not stop_controller.is_bound_to_budget_ledger(budget_ledger):
            raise SecureExecutionError("executor budget ledger must be the exact ledger bound to EmergencyStopController")
        self._security, self._stop, self._budget = security_manager, stop_controller, budget_ledger
        self._journal_path = str(journal_path)
        Path(self._journal_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS secure_execution_journal (
                execution_id TEXT PRIMARY KEY, orchestration_id TEXT NOT NULL,
                principal_id TEXT NOT NULL, action TEXT NOT NULL, resource TEXT NOT NULL,
                request_digest TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('started','completed','failed','denied','uncertain')),
                result_digest TEXT, error_code TEXT,
                agent_id TEXT, task_id TEXT, runtime_session_id TEXT,
                delegation_grant_id TEXT, delegation_token_digest TEXT,
                operation_id TEXT, arguments_digest TEXT)""")
            # Additive migration: existing rows remain explicitly unattributed (NULL).
            existing = {row[1] for row in db.execute(
                "PRAGMA table_info(secure_execution_journal)"
            ).fetchall()}
            for column in (
                "agent_id", "task_id", "runtime_session_id",
                "delegation_grant_id", "delegation_token_digest",
                "operation_id", "arguments_digest",
            ):
                if column not in existing:
                    db.execute(
                        f"ALTER TABLE secure_execution_journal ADD COLUMN {column} TEXT"
                    )

    def is_bound_to_security_manager(self, security_manager: Any) -> bool:
        """Verify RuntimeBuilder supplied the exact Kernel SecurityManager."""
        return security_manager is self._security

    def is_bound_to_runtime_dependencies(
        self, *, security_manager: Any, stop_controller: Any, budget_ledger: Any,
    ) -> bool:
        """Verify all three protected dependencies are the exact bootstrap objects."""
        return (
            security_manager is self._security
            and stop_controller is self._stop
            and budget_ledger is self._budget
            and self._stop.is_bound_to_budget_ledger(self._budget)
        )

    def _connect(self):
        db = sqlite3.connect(self._journal_path, timeout=15.0)
        db.execute("PRAGMA busy_timeout=15000")
        return db

    @staticmethod
    def _digest(value: Any) -> str:
        raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def execute(self, *, execution_id: str, context: Any, principal: Any, action: str, resource: str, amount: AgentResourceBudget, operation: Callable[[], Any], approval_reference: str | None = None, request_fingerprint: Any = None, provider: str | None = None, idempotency_key: str | None = None) -> Any:
        if any(not isinstance(v, str) or not v.strip() for v in (execution_id, action, resource)):
            raise ValueError("execution_id, action and resource are required")
        if not callable(operation) or not isinstance(amount, AgentResourceBudget):
            raise TypeError("trusted operation and AgentResourceBudget required")
        orchestration_id = getattr(context, "orchestration_id", None)
        principal_id = getattr(principal, "principal_id", None)
        if not isinstance(orchestration_id, str) or not orchestration_id.strip() or not isinstance(principal_id, str) or not principal_id.strip():
            raise SecureExecutionError("trusted Runtime context and Principal required")
        try:
            digest = self._digest({"orchestration_id": orchestration_id, "principal_id": principal_id, "action": action, "resource": resource, "amount": amount.to_dict(), "fingerprint": request_fingerprint})
        except (TypeError, ValueError) as exc:
            raise SecureExecutionError("request fingerprint must contain canonical JSON values") from exc
        if (provider is None) != (idempotency_key is None):
            raise SecureExecutionError("provider and idempotency_key must be supplied together")
        if provider is not None and any(
            not isinstance(value, str) or not value.strip()
            for value in (provider, idempotency_key)
        ):
            raise SecureExecutionError("provider and idempotency_key must be non-empty strings")
        invocation = request_fingerprint.get("runtime_invocation") if isinstance(request_fingerprint, dict) else None
        attribution = (None,) * 7
        if invocation is not None:
            if not isinstance(invocation, dict):
                raise SecureExecutionError("runtime invocation attribution must be a mapping")
            fields = (
                "agent_id", "task_id", "runtime_session_id",
                "delegation_grant_id", "delegation_token_digest",
                "operation_id", "arguments_digest",
            )
            required_identity = (
                "agent_id", "task_id", "runtime_session_id",
                "operation_id", "arguments_digest", "orchestration_id",
                "principal_id", "capability_resource",
            )
            if any(not isinstance(invocation.get(key), str) or not invocation[key].strip()
                   for key in required_identity):
                raise SecureExecutionError("runtime invocation attribution is incomplete")
            if invocation["orchestration_id"] != orchestration_id:
                raise SecureExecutionError("runtime invocation orchestration attribution mismatch")
            if invocation["principal_id"] != principal_id:
                raise SecureExecutionError("runtime invocation Principal attribution mismatch")
            if invocation["capability_resource"] != resource:
                raise SecureExecutionError("runtime invocation capability resource mismatch")
            if isinstance(request_fingerprint, dict) and request_fingerprint.get("operation_id") is not None:
                if request_fingerprint["operation_id"] != invocation["operation_id"]:
                    raise SecureExecutionError("runtime invocation operation attribution mismatch")
            if invocation.get("delegation_grant_id") is None and invocation.get("delegation_token_digest") is not None:
                raise SecureExecutionError("delegation attribution is inconsistent")
            if invocation.get("delegation_grant_id") is not None and (
                not isinstance(invocation.get("delegation_grant_id"), str)
                or not isinstance(invocation.get("delegation_token_digest"), str)
                or not invocation["delegation_token_digest"].strip()
            ):
                raise SecureExecutionError("delegation attribution is incomplete")
            attribution = tuple(invocation.get(key) for key in fields)
        # Atomically claim the ID before budget charge or external effects.
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute("""INSERT INTO secure_execution_journal
                    (execution_id,orchestration_id,principal_id,action,resource,request_digest,status,
                     agent_id,task_id,runtime_session_id,delegation_grant_id,
                     delegation_token_digest,operation_id,arguments_digest)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (execution_id, orchestration_id, principal_id, action, resource, digest, "started", *attribution))
            except sqlite3.IntegrityError as exc:
                row = db.execute("SELECT request_digest FROM secure_execution_journal WHERE execution_id=?", (execution_id,)).fetchone()
                if row and row[0] != digest:
                    raise SecureExecutionError("execution ID collision: fingerprint mismatch") from exc
                raise SecureExecutionError("duplicate or previously attempted execution ID; replay denied") from exc
        try:
            self._stop.assert_running(orchestration_id=orchestration_id)
            self._security.require(AuthorizationRequest(principal=principal, action=action, resource=resource, approval_reference=approval_reference))
            self._stop.consume_budget(orchestration_id=orchestration_id, amount=amount)
        except Exception as exc:
            self._finish(execution_id, "denied", error_code=type(exc).__name__)
            raise SecureExecutionError("STOP, SAEL, or budget gate denied execution") from exc
        try:
            result = self._stop.execute_if_running(
                orchestration_id=orchestration_id, operation=operation,
                execution_id=execution_id,
                provider=provider,
                idempotency_key=idempotency_key,
                payload_digest=digest if provider is not None else None,
            )
        except BaseException as exc:
            # The side effect may have happened before the error; never auto-replay.
            self._finish(execution_id, "uncertain", error_code=type(exc).__name__)
            raise
        try:
            result_digest = self._digest(result)
        except (TypeError, ValueError) as exc:
            # The operation already ran. A non-canonical result cannot be
            # safely journaled as completed; preserve the no-replay invariant.
            self._finish(execution_id, "uncertain", error_code="NonCanonicalResult")
            raise SecureExecutionError("operation result is not canonically serializable; outcome marked uncertain") from exc
        self._finish(execution_id, "completed", result_digest=result_digest)
        return result

    def _finish(self, execution_id: str, status: str, *, result_digest: str | None = None, error_code: str | None = None) -> None:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cur = db.execute("UPDATE secure_execution_journal SET status=?,result_digest=?,error_code=? WHERE execution_id=? AND status='started'", (status, result_digest, error_code, execution_id))
            if cur.rowcount != 1:
                raise SecureExecutionError("execution journal transition failed closed")

    def execution_status(self, execution_id: str) -> str | None:
        with self._connect() as db:
            row = db.execute("SELECT status FROM secure_execution_journal WHERE execution_id=?", (execution_id,)).fetchone()
            return row[0] if row else None
