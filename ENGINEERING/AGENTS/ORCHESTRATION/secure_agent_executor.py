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
            db.execute("""CREATE TABLE IF NOT EXISTS secure_execution_audit_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                execution_id TEXT NOT NULL,
                event_type TEXT NOT NULL CHECK(event_type IN ('STARTED','COMPLETED','DENIED','UNCERTAIN')),
                event_payload TEXT NOT NULL,
                previous_digest TEXT NOT NULL,
                event_digest TEXT NOT NULL)""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS secure_execution_audit_no_update
                BEFORE UPDATE ON secure_execution_audit_events BEGIN
                    SELECT RAISE(ABORT, 'secure execution audit is append-only');
                END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS secure_execution_audit_no_delete
                BEFORE DELETE ON secure_execution_audit_events BEGIN
                    SELECT RAISE(ABORT, 'secure execution audit is append-only');
                END""")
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

    def _append_audit_event(self, db, *, execution_id: str, event_type: str, payload: dict[str, Any]) -> None:
        row = db.execute(
            "SELECT event_digest FROM secure_execution_audit_events ORDER BY event_id DESC LIMIT 1"
        ).fetchone()
        previous = row[0] if row else "0" * 64
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        event = {
            "execution_id": execution_id,
            "event_type": event_type,
            "event_payload": encoded,
            "previous_digest": previous,
        }
        digest = hashlib.sha256(
            json.dumps(event, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        db.execute(
            "INSERT INTO secure_execution_audit_events "
            "(execution_id,event_type,event_payload,previous_digest,event_digest) VALUES (?,?,?,?,?)",
            (execution_id, event_type, encoded, previous, digest),
        )

    def audit_events(self) -> tuple[dict[str, Any], ...]:
        """Return the verified append-only execution audit chain."""
        with self._connect() as db:
            rows = db.execute(
                "SELECT event_id,execution_id,event_type,event_payload,previous_digest,event_digest "
                "FROM secure_execution_audit_events ORDER BY event_id"
            ).fetchall()
        previous = "0" * 64
        result = []
        for row in rows:
            payload = {
                "execution_id": row[1],
                "event_type": row[2],
                "event_payload": row[3],
                "previous_digest": previous,
            }
            expected = hashlib.sha256(
                json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            if row[4] != previous or row[5] != expected:
                raise SecureExecutionError("secure execution audit chain integrity verification failed")
            result.append({
                "event_id": row[0], "execution_id": row[1], "event_type": row[2],
                "event_payload": json.loads(row[3]), "previous_digest": row[4],
                "event_digest": row[5],
            })
            previous = expected
        return tuple(result)

    def unresolved_executions(self) -> tuple[dict[str, Any], ...]:
        """List executions requiring operator/provider reconciliation; never replay them."""
        with self._connect() as db:
            rows = db.execute(
                "SELECT execution_id,orchestration_id,principal_id,action,resource,"
                "request_digest,status,error_code FROM secure_execution_journal "
                "WHERE status IN ('started','uncertain') ORDER BY execution_id"
            ).fetchall()
        return tuple({
            "execution_id": row[0], "orchestration_id": row[1],
            "principal_id": row[2], "action": row[3], "resource": row[4],
            "request_digest": row[5], "status": row[6], "error_code": row[7],
        } for row in rows)

    def create_audit_checkpoint(self, signing_key: bytes) -> dict[str, Any]:
        """Create an HMAC checkpoint for storage in an independent trust domain."""
        import hmac
        if not isinstance(signing_key, bytes) or len(signing_key) < 32:
            raise SecureExecutionError("audit checkpoint signing key must contain at least 32 bytes")
        events = self.audit_events()
        head = events[-1]["event_digest"] if events else "0" * 64
        body = {"event_count": len(events), "head_digest": head}
        message = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
        signature = hmac.new(signing_key, message, hashlib.sha256).hexdigest()
        return {**body, "signature": signature}

    @staticmethod
    def verify_audit_checkpoint(checkpoint: Any, signing_key: bytes) -> bool:
        """Verify an externally retained checkpoint signature."""
        import hmac
        if not isinstance(signing_key, bytes) or len(signing_key) < 32:
            return False
        if not isinstance(checkpoint, dict):
            return False
        if set(checkpoint) != {"event_count", "head_digest", "signature"}:
            return False
        count, head, signature = (
            checkpoint.get("event_count"), checkpoint.get("head_digest"),
            checkpoint.get("signature"),
        )
        if (not isinstance(count, int) or isinstance(count, bool) or count < 0
                or not isinstance(head, str) or len(head) != 64
                or not isinstance(signature, str) or len(signature) != 64):
            return False
        body = {"event_count": count, "head_digest": head}
        message = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
        expected = hmac.new(signing_key, message, hashlib.sha256).hexdigest()
        return hmac.compare_digest(signature, expected)

    def verify_audit_checkpoint_matches_journal(
        self, checkpoint: Any, signing_key: bytes,
    ) -> bool:
        import hmac
        """Verify checkpoint authenticity and exact current journal-prefix coverage.

        Signature verification alone only proves who signed a checkpoint. This
        method additionally proves that its event count and head digest match
        the current locally verified journal. A separately retained checkpoint
        is still required to detect rollback of the journal itself.
        """
        if not self.verify_audit_checkpoint(checkpoint, signing_key):
            return False
        try:
            events = self.audit_events()
        except SecureExecutionError:
            return False
        current_head = events[-1]["event_digest"] if events else "0" * 64
        return (
            checkpoint["event_count"] == len(events)
            and hmac.compare_digest(checkpoint["head_digest"], current_head)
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
                self._append_audit_event(
                    db, execution_id=execution_id, event_type="STARTED",
                    payload={
                        "orchestration_id": orchestration_id,
                        "principal_id": principal_id,
                        "action": action,
                        "resource": resource,
                        "request_digest": digest,
                        "provider": provider,
                        "provider_idempotency_key_digest": (
                            hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
                            if idempotency_key is not None else None
                        ),
                        "agent_id": attribution[0],
                        "task_id": attribution[1],
                        "runtime_session_id": attribution[2],
                        "delegation_grant_id": attribution[3],
                        "delegation_token_digest": attribution[4],
                        "operation_id": attribution[5],
                        "arguments_digest": attribution[6],
                    },
                )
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
            self._append_audit_event(
                db, execution_id=execution_id, event_type=status.upper(),
                payload={"result_digest": result_digest, "error_code": error_code},
            )

    def execution_status(self, execution_id: str) -> str | None:
        with self._connect() as db:
            row = db.execute("SELECT status FROM secure_execution_journal WHERE execution_id=?", (execution_id,)).fetchone()
            return row[0] if row else None
