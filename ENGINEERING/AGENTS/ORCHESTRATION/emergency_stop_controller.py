"""Fail-closed, process-local emergency stop controller for orchestration."""
from __future__ import annotations
from dataclasses import dataclass
from threading import RLock
from typing import Any, Callable

class EmergencyStopError(PermissionError):
    """Raised when stop state or authorization prevents execution."""

@dataclass(frozen=True, slots=True)
class EmergencyStopEvent:
    orchestration_id: str
    action: str
    reason: str

class EmergencyStopController:
    """Authorized cooperative stop/resume coordination across contexts.

    This is process-local. It does not terminate arbitrary native code or
    external processes, and resume never resets a cancelled token.
    """
    def __init__(self, *, authorize_stop: Callable[..., Any],
                 authorize_resume: Callable[..., Any], budget_ledger: Any = None, durable_store: Any = None):
        if not callable(authorize_stop) or not callable(authorize_resume):
            raise TypeError("trusted stop and resume authorization callbacks are required")
        self._authorize_stop = authorize_stop
        self._authorize_resume = authorize_resume
        if budget_ledger is not None and not callable(getattr(budget_ledger, "revoke_subtree", None)):
            raise TypeError("budget_ledger must provide revoke_subtree()")
        self._budget_ledger = budget_ledger
        if durable_store is not None and not all(callable(getattr(durable_store, name, None)) for name in ("set_state", "is_stopped")):
            raise TypeError("durable_store must provide set_state() and is_stopped()")
        self._durable_store = durable_store
        self._budget_grants: dict[str, str] = {}
        self._contexts: dict[str, Any] = {}
        self._stopped: dict[str, str] = {}
        self._global_reason: str | None = None
        self._events: list[EmergencyStopEvent] = []
        self._lock = RLock()

    @staticmethod
    def _authorize(callback: Callable[..., Any], *, action: str,
                   orchestration_id: str, reason: str) -> None:
        decision = callback(action=action, orchestration_id=orchestration_id, reason=reason)
        if getattr(decision, "allowed", decision) is not True:
            raise EmergencyStopError(f"{action} authorization denied")

    def register(self, context: Any, *, budget_grant_id: str | None = None) -> None:
        key = getattr(context, "orchestration_id", None)
        token = getattr(context, "cancellation_token", None)
        if not isinstance(key, str) or not key.strip():
            raise EmergencyStopError("context has no canonical orchestration_id")
        if not callable(getattr(token, "cancel", None)):
            raise EmergencyStopError("context has no cooperative cancellation token")
        if budget_grant_id is not None and (not isinstance(budget_grant_id, str) or not budget_grant_id.strip()):
            raise EmergencyStopError("budget_grant_id must be canonical and non-empty")
        with self._lock:
            if key in self._contexts and self._contexts[key] is not context:
                raise EmergencyStopError("orchestration identity collision")
            self._contexts[key] = context
            if budget_grant_id is not None:
                existing = self._budget_grants.get(key)
                if existing is not None and existing != budget_grant_id:
                    raise EmergencyStopError("orchestration budget grant cannot be rebound")
                self._budget_grants[key] = budget_grant_id
            persisted_global = self._durable_store.is_stopped(scope="*") if self._durable_store is not None else False
            persisted_local = self._durable_store.is_stopped(scope=key) if self._durable_store is not None else False
            if persisted_global or persisted_local or self._global_reason is not None or key in self._stopped:
                context.request_cancellation()

    def request_stop(self, *, orchestration_id: str, reason: str) -> None:
        if not isinstance(reason, str) or not reason.strip():
            raise EmergencyStopError("stop reason must be non-empty")
        with self._lock:
            if orchestration_id != "*" and orchestration_id not in self._contexts:
                raise EmergencyStopError("unknown orchestration")
        self._authorize(self._authorize_stop, action="emergency_stop",
                        orchestration_id=orchestration_id, reason=reason)
        with self._lock:
            if orchestration_id == "*":
                targets = list(self._contexts.items())
            else:
                targets = [(orchestration_id, self._contexts[orchestration_id])]
            grant_ids = tuple(sorted({self._budget_grants[key] for key, _ in targets if key in self._budget_grants}))
        # Persist Stop and all required revocations atomically in one SQLite transaction.
        if self._durable_store is not None:
            self._durable_store.set_state(
                scope=orchestration_id, stopped=True, reason=reason.strip(),
                budget_grant_ids=grant_ids,
            )
        with self._lock:
            if orchestration_id == "*":
                self._global_reason = reason.strip()
            else:
                self._stopped[orchestration_id] = reason.strip()
            revocation_errors = []
            for key, context in targets:
                context.request_cancellation()
                self._events.append(EmergencyStopEvent(key, "STOP", reason.strip()))
                grant_id = self._budget_grants.get(key)
                if self._budget_ledger is not None and grant_id is not None:
                    try:
                        self._budget_ledger.revoke_subtree(grant_id=grant_id)
                    except Exception as exc:
                        revocation_errors.append((key, exc))
            if revocation_errors:
                raise EmergencyStopError("execution cancelled, but one or more budget subtrees could not be revoked") from revocation_errors[0][1]

    def assert_running(self, *, orchestration_id: str) -> None:
        if self._durable_store is not None:
            try:
                if self._durable_store.is_stopped(scope="*") or self._durable_store.is_stopped(scope=orchestration_id):
                    raise EmergencyStopError("durable emergency stop is active")
            except EmergencyStopError:
                raise
            except Exception as exc:
                raise EmergencyStopError("durable stop state unavailable; execution denied") from exc
        with self._lock:
            context = self._contexts.get(orchestration_id)
            if context is None:
                raise EmergencyStopError("orchestration is not registered")
            if self._global_reason is not None or orchestration_id in self._stopped:
                raise EmergencyStopError("emergency stop is active")
            if context.cancellation_requested:
                raise EmergencyStopError("orchestration cancellation is active")

    def resume(self, *, orchestration_id: str, reason: str) -> None:
        if not isinstance(reason, str) or not reason.strip():
            raise EmergencyStopError("resume reason must be non-empty")
        with self._lock:
            active = self._global_reason is not None if orchestration_id == "*" else orchestration_id in self._stopped
            if not active:
                raise EmergencyStopError("no matching emergency stop is active")
        self._authorize(self._authorize_resume, action="emergency_resume",
                        orchestration_id=orchestration_id, reason=reason)
        if self._durable_store is not None:
            self._durable_store.set_state(scope=orchestration_id, stopped=False, reason=reason.strip())
        with self._lock:
            if orchestration_id == "*":
                self._global_reason = None
            else:
                self._stopped.pop(orchestration_id, None)
            self._events.append(EmergencyStopEvent(orchestration_id, "RESUME", reason.strip()))

    def events(self) -> tuple[EmergencyStopEvent, ...]:
        with self._lock:
            return tuple(self._events)
