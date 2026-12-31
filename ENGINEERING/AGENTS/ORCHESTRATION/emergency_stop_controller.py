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
        self._capability_services: dict[str, Any] = {}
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

    def is_bound_to_budget_ledger(self, ledger: Any) -> bool:
        """Return whether this controller uses the exact trusted ledger instance."""
        return ledger is not None and self._budget_ledger is ledger

    def register(self, context: Any, *, budget_grant_id: str | None = None,
                 agent_id: str | None = None, delegation_grant_id: str | None = None,
                 parent_orchestration_id: str | None = None,
                 capability_service: Any = None) -> None:
        key = getattr(context, "orchestration_id", None)
        token = getattr(context, "cancellation_token", None)
        if not isinstance(key, str) or not key.strip():
            raise EmergencyStopError("context has no canonical orchestration_id")
        if not callable(getattr(token, "cancel", None)):
            raise EmergencyStopError("context has no cooperative cancellation token")
        if capability_service is not None and not callable(
            getattr(capability_service, "invalidate_pending_invocations", None)
        ):
            raise EmergencyStopError(
                "capability_service must provide invalidate_pending_invocations()"
            )
        if budget_grant_id is not None and (not isinstance(budget_grant_id, str) or not budget_grant_id.strip()):
            raise EmergencyStopError("budget_grant_id must be canonical and non-empty")
        if budget_grant_id is not None and self._budget_ledger is None:
            raise EmergencyStopError("budget grant requires a trusted budget ledger")
        if budget_grant_id is not None:
            try:
                self._budget_ledger.snapshot(grant_id=budget_grant_id)
            except Exception as exc:
                raise EmergencyStopError(
                    "budget grant is inactive or unverifiable; registration denied"
                ) from exc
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
            existing = self._budget_grants.get(key)
            if budget_grant_id is not None and existing is not None and existing != budget_grant_id:
                raise EmergencyStopError("orchestration budget grant cannot be rebound")
            ancestor_ids = []
            cursor = parent_orchestration_id
            while cursor is not None:
                ancestor_ids.append(cursor)
                cursor = self._parents.get(cursor)
            try:
                persisted_global = (
                    self._durable_store.is_stopped(scope="*")
                    if self._durable_store is not None else False
                )
                persisted_local = (
                    any(
                        self._durable_store.is_stopped(scope=item)
                        for item in [key, *ancestor_ids]
                    )
                    if self._durable_store is not None else False
                )
            except Exception as exc:
                raise EmergencyStopError(
                    "durable stop state unavailable; registration denied"
                ) from exc
            bind = getattr(self._delegation_registry, "bind_orchestration", None)
            if grant is not None and callable(bind):
                try:
                    bind(
                        orchestration_id=key, agent_id=agent_id,
                        grant_id=delegation_grant_id,
                        parent_orchestration_id=parent_orchestration_id,
                        budget_grant_id=budget_grant_id,
                    )
                except Exception as exc:
                    raise EmergencyStopError(
                        "durable orchestration lineage binding failed; registration denied"
                    ) from exc
            self._contexts[key] = context
            if capability_service is not None:
                self._capability_services[key] = capability_service
            if parent_orchestration_id is not None:
                self._parents[key] = parent_orchestration_id
                self._children.setdefault(parent_orchestration_id, set()).add(key)
            if agent_id is not None:
                self._agent_ids[key] = agent_id
            if delegation_grant_id is not None:
                self._delegation_grants[key] = delegation_grant_id
            if budget_grant_id is not None:
                self._budget_grants[key] = budget_grant_id
            if persisted_global or persisted_local or self._global_reason is not None or any(item in self._stopped for item in [key, *ancestor_ids]):
                context.request_cancellation()

    def restore_orchestration_bindings(
        self, *, context_factory: Callable[..., Any],
        authorize_restore: Callable[..., Any],
    ) -> tuple[str, ...]:
        """Rebuild registered contexts from durable lineage without resuming old work.

        The factory must create a fresh context carrying the persisted orchestration_id.
        Any restore failure cancels every context created during this attempt.
        """
        if not callable(context_factory):
            raise TypeError("context_factory must be callable")
        if not callable(authorize_restore):
            raise TypeError("fresh Runtime authorization callback is required for recovery")
        if self._delegation_registry is None or not callable(
            getattr(self._delegation_registry, "orchestration_bindings", None)
        ):
            raise EmergencyStopError("durable orchestration lineage registry is unavailable")
        bindings = self._delegation_registry.orchestration_bindings()
        pending = {item["orchestration_id"]: item for item in bindings}
        restored: list[str] = []
        created_contexts: list[Any] = []
        try:
            while pending:
                progressed = False
                for orchestration_id, item in tuple(pending.items()):
                    parent_id = item["parent_orchestration_id"]
                    if parent_id is not None and parent_id not in restored:
                        continue
                    # A still-active historical grant is necessary but not sufficient:
                    # every restored Agent needs a fresh trusted Runtime decision.
                    decision = authorize_restore(
                        action="restore_orchestration",
                        orchestration_id=orchestration_id,
                        agent_id=item["agent_id"],
                        grant_id=item["grant_id"],
                        reason="runtime restart recovery",
                    )
                    if getattr(decision, "allowed", decision) is not True:
                        raise EmergencyStopError(
                            "fresh recovery authorization denied; orchestration remains stopped"
                        )
                    self._delegation_registry.resolve_active(grant_id=item["grant_id"])
                    context = context_factory(
                        orchestration_id=orchestration_id,
                        agent_id=item["agent_id"],
                    )
                    created_contexts.append(context)
                    if getattr(context, "orchestration_id", None) != orchestration_id:
                        raise EmergencyStopError(
                            "context_factory did not preserve persisted orchestration identity"
                        )
                    self.register(
                        context,
                        agent_id=item["agent_id"],
                        delegation_grant_id=item["grant_id"],
                        parent_orchestration_id=parent_id,
                        budget_grant_id=item["budget_grant_id"],
                    )
                    restored.append(orchestration_id)
                    del pending[orchestration_id]
                    progressed = True
                if not progressed:
                    raise EmergencyStopError(
                        "durable orchestration lineage is incomplete or cyclic"
                    )
            for orchestration_id in restored:
                self.assert_running(orchestration_id=orchestration_id)
            return tuple(restored)
        except Exception as exc:
            # Roll back the entire in-memory registration transaction. Merely
            # cancelling contexts leaves stale identities/lineage behind and
            # can block a clean retry or expose partially restored state.
            for context in created_contexts:
                try:
                    context.request_cancellation()
                except Exception:
                    pass
            with self._lock:
                for orchestration_id in reversed(restored):
                    self._contexts.pop(orchestration_id, None)
                    parent_id = self._parents.pop(orchestration_id, None)
                    if parent_id is not None:
                        children = self._children.get(parent_id)
                        if children is not None:
                            children.discard(orchestration_id)
                            if not children:
                                self._children.pop(parent_id, None)
                    self._children.pop(orchestration_id, None)
                    self._agent_ids.pop(orchestration_id, None)
                    self._delegation_grants.pop(orchestration_id, None)
                    self._budget_grants.pop(orchestration_id, None)
                    self._stopped.pop(orchestration_id, None)
            if isinstance(exc, EmergencyStopError):
                raise
            raise EmergencyStopError(
                f"durable orchestration restore failed closed; no restored work may resume: {exc}"
            ) from exc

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
            if orchestration_id == "*":
                # Revoke every independent root grant; revoking only one
                # arbitrary root would leave other agent trees authorized.
                delegation_grants = tuple(sorted({
                    self._delegation_grants[key]
                    for key in target_ids
                    if key in self._delegation_grants and key not in self._parents
                }))
            else:
                grant_id = self._delegation_grants.get(orchestration_id)
                delegation_grants = (grant_id,) if grant_id is not None else ()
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
        # Burn all one-use invocation envelopes before durable revocation work.
        # Cancellation is already signalled, so callback failures remain fail-closed.
        for key, _context in targets:
            service = self._capability_services.get(key)
            if service is not None:
                try:
                    service.invalidate_pending_invocations(
                        reason=f"emergency_stop:{reason.strip()}"
                    )
                except Exception as exc:
                    failures.append((f"pending invocation invalidation {key}", exc))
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
        if self._delegation_registry is not None:
            for grant_id in delegation_grants:
                try:
                    self._delegation_registry.revoke_subtree(grant_id=grant_id)
                except Exception as exc:
                    failures.append((f"delegation subtree revocation {grant_id}", exc))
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
        """Fail closed if this orchestration or any ancestor has been stopped/revoked."""
        with self._lock:
            context = self._contexts.get(orchestration_id)
            if context is None:
                raise EmergencyStopError("orchestration is not registered")
            lineage = [orchestration_id]
            cursor = orchestration_id
            while cursor in self._parents:
                cursor = self._parents[cursor]
                lineage.append(cursor)
            if self._global_reason is not None:
                raise EmergencyStopError("global emergency stop is active")
            if any(item in self._stopped for item in lineage):
                raise EmergencyStopError("emergency stop is active in orchestration ancestry")
            if any(
                getattr(self._contexts.get(item), "cancellation_requested", False)
                for item in lineage
            ):
                raise EmergencyStopError("orchestration ancestry cancellation is active")
            grant_ids = tuple(
                self._delegation_grants[item]
                for item in lineage if item in self._delegation_grants
            )
            budget_grant_ids = tuple(
                self._budget_grants[item]
                for item in lineage if item in self._budget_grants
            )

        if self._durable_store is not None:
            try:
                if self._durable_store.is_stopped(scope="*") or any(
                    self._durable_store.is_stopped(scope=item) for item in lineage
                ):
                    raise EmergencyStopError("durable emergency stop is active in orchestration ancestry")
            except EmergencyStopError:
                raise
            except Exception as exc:
                raise EmergencyStopError("durable stop state unavailable; execution denied") from exc

        if self._delegation_registry is not None:
            for grant_id in grant_ids:
                try:
                    self._delegation_registry.resolve_active(grant_id=grant_id)
                except Exception as exc:
                    raise EmergencyStopError(
                        "delegation authority is inactive or unverifiable; execution denied"
                    ) from exc

        if budget_grant_ids and self._budget_ledger is None:
            raise EmergencyStopError("budget ledger unavailable; execution denied")
        for grant_id in budget_grant_ids:
            try:
                self._budget_ledger.snapshot(grant_id=grant_id)
            except Exception as exc:
                raise EmergencyStopError(
                    "budget authority is inactive or unverifiable; execution denied"
                ) from exc

    def execute_if_running(self, *, orchestration_id: str, operation: Callable[[], Any], execution_id: str | None = None, provider: str | None = None, idempotency_key: str | None = None, payload_digest: str | None = None) -> Any:
        """Atomically admit a protected dispatch against process-local STOP.

        Admission is the linearization point: if STOP acquires the controller
        lock first, dispatch is denied; if admission wins first, that operation
        is already in flight and STOP may signal cooperative cancellation.
        The lock is deliberately released before calling user code so STOP is
        never blocked for the lifetime of an operation. This is process-local,
        not a distributed dispatch transaction or forced interruption.
        """
        if not callable(operation):
            raise TypeError("protected operation must be callable")
        with self._lock:
            self.assert_running(orchestration_id=orchestration_id)
            if self._durable_store is not None:
                admit = getattr(self._durable_store, "admit_dispatch", None)
                if not callable(admit):
                    raise EmergencyStopError(
                        "durable store lacks atomic dispatch admission; execution denied"
                    )
                lineage = [orchestration_id]
                cursor = orchestration_id
                while cursor in self._parents:
                    cursor = self._parents[cursor]
                    lineage.append(cursor)
                if not isinstance(execution_id, str) or not execution_id.strip():
                    raise EmergencyStopError(
                        "durable execution requires a canonical execution_id"
                    )
                try:
                    admitted = admit(scopes=("*", *lineage), execution_id=execution_id, provider=provider, idempotency_key=idempotency_key, payload_digest=payload_digest)
                except Exception as exc:
                    raise EmergencyStopError(
                        "durable dispatch admission unavailable; execution denied"
                    ) from exc
                if admitted is not True:
                    raise EmergencyStopError(
                        "durable emergency stop is active; dispatch denied"
                    )
        try:
            result = operation()
        except BaseException:
            if self._durable_store is not None:
                self._durable_store.finish_dispatch(
                    execution_id=execution_id, status="uncertain",
                )
            raise
        if self._durable_store is not None:
            self._durable_store.finish_dispatch(
                execution_id=execution_id, status="returned",
            )
        return result

    def consume_budget(self, *, orchestration_id: str, amount: Any) -> dict[str, int]:
        """Charge the registered Agent budget only after all execution gates pass."""
        self.assert_running(orchestration_id=orchestration_id)
        with self._lock:
            grant_id = self._budget_grants.get(orchestration_id)
        if grant_id is None or self._budget_ledger is None:
            raise EmergencyStopError("no trusted budget grant is bound to this orchestration")
        try:
            return self._budget_ledger.consume(grant_id=grant_id, amount=amount)
        except Exception as exc:
            raise EmergencyStopError(
                "budget exhausted or unavailable; execution denied"
            ) from exc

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

    def status_snapshot(self) -> dict[str, Any]:
        """Return a read-only, fail-closed snapshot of registered stop state.

        Durable stop state is queried for the global scope and every currently
        registered orchestration. A storage error raises EmergencyStopError;
        callers must report the state as UNKNOWN rather than infer HEALTHY.
        """
        with self._lock:
            orchestration_ids = tuple(sorted(self._contexts))
            local_stopped = tuple(sorted(self._stopped))
            local_global_reason = self._global_reason
            cancelled = tuple(sorted(
                key for key, context in self._contexts.items()
                if getattr(context, "cancellation_requested", False)
            ))

        durable_global = False
        durable_scopes: dict[str, bool] = {}
        if self._durable_store is not None:
            try:
                durable_global = bool(self._durable_store.is_stopped(scope="*"))
                durable_scopes = {
                    key: bool(self._durable_store.is_stopped(scope=key))
                    for key in orchestration_ids
                }
            except Exception as exc:
                raise EmergencyStopError(
                    "durable stop state unavailable; status is unknown"
                ) from exc

        stopped = set(local_stopped)
        stopped.update(key for key, active in durable_scopes.items() if active)
        return {
            "global_stop_active": local_global_reason is not None or durable_global,
            "global_stop_reason": local_global_reason,
            "registered_orchestrations": orchestration_ids,
            "stopped_orchestrations": tuple(sorted(stopped)),
            "cancelled_orchestrations": cancelled,
            "durable_store_configured": self._durable_store is not None,
            "durable_global_stop_active": durable_global,
            "durable_orchestration_stop_states": dict(durable_scopes),
        }

    def events(self) -> tuple[EmergencyStopEvent, ...]:
        with self._lock:
            return tuple(self._events)
