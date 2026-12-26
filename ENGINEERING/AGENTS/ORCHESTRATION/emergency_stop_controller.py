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
                 authorize_resume: Callable[..., Any], budget_ledger: Any = None, durable_store: Any = None, delegation_registry: Any = None):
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
        if delegation_registry is not None and not callable(getattr(delegation_registry, "resolve_active", None)):
            raise TypeError("delegation_registry must provide resolve_active()")
        if delegation_registry is not None and not callable(getattr(delegation_registry, "revoke_subtree", None)):
            raise TypeError("delegation_registry must provide revoke_subtree()")
        self._delegation_registry = delegation_registry
        self._delegation_grants: dict[str, str] = {}
        self._agent_ids: dict[str, str] = {}
        self._parents: dict[str, str] = {}
        self._children: dict[str, set[str]] = {}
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

    def register(self, context: Any, *, budget_grant_id: str | None = None,\n                 agent_id: str | None = None, delegation_grant_id: str | None = None,\n                 parent_orchestration_id: str | None = None) -> None:
        key = getattr(context, "orchestration_id", None)
        token = getattr(context, "cancellation_token", None)
        if not isinstance(key, str) or not key.strip():
            raise EmergencyStopError("context has no canonical orchestration_id")
        if not callable(getattr(token, "cancel", None)):
            raise EmergencyStopError("context has no cooperative cancellation token")
        if budget_grant_id is not None and (not isinstance(budget_grant_id, str) or not budget_grant_id.strip()):
            raise EmergencyStopError("budget_grant_id must be canonical and non-empty")
        if parent_orchestration_id is not None:
            if self._delegation_registry is None or not delegation_grant_id or not agent_id:
                raise EmergencyStopError("child registration requires trusted delegation registry, grant, and Agent identity")
            grant = self._delegation_registry.resolve_active(grant_id=delegation_grant_id)
            if grant.child_agent_id != agent_id or grant.depth < 1:
                raise EmergencyStopError("delegation grant does not bind this child Agent")
        elif delegation_grant_id is not None:
            if self._delegation_registry is None or not agent_id:
                raise EmergencyStopError("root grant registration requires delegation registry and Agent identity")
            grant = self._delegation_registry.resolve_active(grant_id=delegation_grant_id)
            if grant.child_agent_id != agent_id or grant.depth != 0:
                raise EmergencyStopError("root delegation grant does not bind this Agent")
        else:
            grant = None
        with self._lock:
            if key in self._contexts and self._contexts[key] is not context:
                raise EmergencyStopError("orchestration identity collision")
            if parent_orchestration_id is not None:
                if parent_orchestration_id not in self._contexts:
                    raise EmergencyStopError("parent orchestration must be registered first")
                parent_grant_id = self._delegation_grants.get(parent_orchestration_id)
                if parent_grant_id is None or grant.parent_grant_id != parent_grant_id:
                    raise EmergencyStopError("child grant does not descend from the registered parent")
            self._contexts[key] = context
            if parent_orchestration_id is not None:
                self._parents[key] = parent_orchestration_id
                self._children.setdefault(parent_orchestration_id, set()).add(key)
            if agent_id is not None:
                self._agent_ids[key] = agent_id
            if delegation_grant_id is not None:
                self._delegation_grants[key] = delegation_grant_id
            if budget_grant_id is not None:
                existing = self._budget_grants.get(key)
                if existing is not None and existing != budget_grant_id:
                    raise EmergencyStopError("orchestration budget grant cannot be rebound")
                self._budget_grants[key] = budget_grant_id
            ancestor_ids = []
            cursor = key
            while cursor in self._parents:
                cursor = self._parents[cursor]
                ancestor_ids.append(cursor)
            persisted_global = self._durable_store.is_stopped(scope="*") if self._durable_store is not None else False
            persisted_local = any(self._durable_store.is_stopped(scope=item) for item in [key, *ancestor_ids]) if self._durable_store is not None else False
            if persisted_global or persisted_local or self._global_reason is not None or any(item in self._stopped for item in [key, *ancestor_ids]):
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
                target_ids = set(self._contexts)
            else:
                target_ids = set()
                pending = [orchestration_id]
                while pending:
                    current = pending.pop()
                    if current in target_ids:
                        continue
                    target_ids.add(current)
                    pending.extend(self._children.get(current, ()))
            targets = [(key, self._contexts[key]) for key in sorted(target_ids)]
            budget_grants = tuple(sorted({
                self._budget_grants[key] for key, _ in targets
                if key in self._budget_grants
            }))
            delegation_grant = self._delegation_grants.get(orchestration_id)
            if orchestration_id == "*":
                self._global_reason = reason.strip()
            else:
                self._stopped[orchestration_id] = reason.strip()
            # Cancel locally before external revocation calls; failure must not
            # leave cooperative child tasks running.
            for key, context in targets:
                context.request_cancellation()
                self._events.append(EmergencyStopEvent(key, "STOP", reason.strip()))

        failures = []
        if self._durable_store is not None:
            try:
                for key, _context in targets:
                    self._durable_store.set_state(
                        scope=key, stopped=True, reason=reason.strip(),
                        budget_grant_ids=(self._budget_grants[key],)
                        if key in self._budget_grants else (),
                    )
                if orchestration_id == "*":
                    self._durable_store.set_state(
                        scope="*", stopped=True, reason=reason.strip(),
                    )
            except Exception as exc:
                failures.append(("durable stop persistence", exc))
        if self._delegation_registry is not None and delegation_grant is not None:
            try:
                self._delegation_registry.revoke_subtree(grant_id=delegation_grant)
            except Exception as exc:
                failures.append(("delegation subtree revocation", exc))
        if self._budget_ledger is not None:
            for grant_id in budget_grants:
                try:
                    self._budget_ledger.revoke_subtree(grant_id=grant_id)
                except Exception as exc:
                    failures.append((f"budget subtree revocation {grant_id}", exc))
        if failures:
            raise EmergencyStopError(
                "execution was cancelled, but one or more durable revocation steps failed"
            ) from failures[0][1]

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
