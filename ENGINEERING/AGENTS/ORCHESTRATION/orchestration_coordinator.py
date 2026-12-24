"""Task-ID-aware multi-agent coordinator with dependency enforcement."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable

from ENGINEERING.CORE.IMPLEMENTATION.security_manager import (
    AuthorizationRequest,
    Principal,
)
from ENGINEERING.CORE.EVENTBUS.publisher import EventPublisher
from ENGINEERING.CORE.EVENTBUS.event_type import EventType

from .orchestration_context import OrchestrationContext
from .dependency_payload import snapshot_dependency_value
from .agent_message_envelope import AgentMessageEnvelope
from .orchestration_scheduler import ExecutionSchedule, ExecutionMode, ScheduledTask
from .task_state_store import SQLiteTaskStateStore


@dataclass(slots=True)
class AgentExecutionResult:
    agent_name: str
    success: bool
    output: Any = None
    error: str | None = None
    task_id: str | None = None
    skipped: bool = False
    cancelled: bool = False
    attempts: int = 1


@dataclass(slots=True)
class CoordinationResult:
    success: bool
    results: list[AgentExecutionResult] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


class OrchestrationCoordinator(EventPublisher):
    """Coordinates registered agents; every execution is gated by SAEL."""

    def __init__(self, *, execution_authorizer: Callable[..., Any] | None = None, approval_verifier: Callable[..., Any] | None = None, recovery_evidence_verifier: Callable[..., Any] | None = None, recovery_approval_verifier: Callable[..., Any] | None = None, recovery_authorizer: Callable[..., Any] | None = None, event_bus: Any = None, task_state_store: SQLiteTaskStateStore | None = None) -> None:
        super().__init__(source='universal-agent.coordinator')
        if event_bus is not None:
            self.attach_bus(event_bus)
        # Direct coordinator use is deny-by-default. Runtime bootstrap must
        # provide an authorizer connected to the Kernel Security Manager.
        self.execution_authorizer = execution_authorizer
        # Approval is deny-by-default and must come from a trusted verifier.
        self.approval_verifier = approval_verifier
        # Recovery has a separate, explicit trust boundary; normal task approval
        # cannot be reused as proof that an interrupted side effect is resolved.
        self.recovery_evidence_verifier = recovery_evidence_verifier
        self.recovery_approval_verifier = recovery_approval_verifier
        self.recovery_authorizer = recovery_authorizer
        self.authorization_resource_prefix = 'brahma'
        self.event_delivery_errors: list[str] = []
        self.task_state_store = task_state_store
        self.runtime_session_id: str | None = None
        self.principal_id: str | None = None
        self.session_registry: Any = None
        self._runtime_bound = False

    @classmethod
    def from_runtime_context(
        cls,
        runtime_context: Any,
        *,
        principal: Principal,
        resource: str,
        approval_verifier: Callable[..., Any] | None = None,
        recovery_evidence_verifier: Callable[..., Any] | None = None,
        recovery_approval_verifier: Callable[..., Any] | None = None,
        recovery_authorizer: Callable[..., Any] | None = None,
        task_state_store: SQLiteTaskStateStore | None = None,
        session_registry: Any = None,
    ) -> "OrchestrationCoordinator":
        """Bind task execution to the Runtime's trusted SAEL context."""
        if not isinstance(principal, Principal) or not principal.authenticated:
            raise PermissionError("Orchestration requires an authenticated trusted Principal.")
        # The caller-supplied argument is only a consistency assertion. The
        # authority source is the Principal bound by trusted Runtime bootstrap.
        runtime_principal = getattr(runtime_context, "authenticated_principal", None)
        if not isinstance(runtime_principal, Principal) or not runtime_principal.authenticated:
            raise PermissionError("Runtime context has no trusted authenticated Principal.")
        if (runtime_principal.principal_id != principal.principal_id
                or runtime_principal.permissions != principal.permissions):
            raise PermissionError("Coordinator Principal must match the trusted Runtime Principal.")
        principal = runtime_principal
        security_manager = getattr(runtime_context, "security_manager", None)
        if security_manager is None:
            raise RuntimeError(
                "Cannot bind OrchestrationCoordinator: Runtime has no SecurityManager."
            )

        def authorize_execution(*, agent_name: str, task_id: str | None, resource: str):
            return security_manager.authorize(
                AuthorizationRequest(
                    principal=principal,
                    action="agent.execute",
                    resource=resource,
                )
            )

        if task_state_store is None:
            task_state_store = getattr(runtime_context, "task_state_store", None)
        coordinator = cls(
            execution_authorizer=authorize_execution,
            approval_verifier=approval_verifier,
            recovery_evidence_verifier=recovery_evidence_verifier,
            recovery_approval_verifier=recovery_approval_verifier,
            recovery_authorizer=recovery_authorizer,
            event_bus=getattr(runtime_context, 'event_bus', None),
            task_state_store=task_state_store,
        )
        coordinator.authorization_resource_prefix = resource.rstrip('/')
        session_id = getattr(getattr(runtime_context, "metadata", None), "session_id", "")
        if not isinstance(session_id, str) or not session_id.strip():
            raise RuntimeError("Runtime metadata must provide a non-empty session_id.")
        coordinator.runtime_session_id = session_id
        coordinator.principal_id = principal.principal_id
        registry = session_registry or getattr(runtime_context, "session_registry", None)
        if registry is None:
            raise RuntimeError("Runtime session registry is required for authenticated orchestration.")
        checker = getattr(registry, "assert_active", None)
        if not callable(checker):
            raise TypeError("Runtime session registry must provide assert_active().")
        checker(session_id=session_id, principal_id=principal.principal_id)
        coordinator.session_registry = registry
        coordinator._runtime_bound = True
        return coordinator

    def _record_task_state(
        self, *, task_id: str, state: str, attempts: int = 0,
        idempotency_key: str | None = None, error: str | None = None,
    ) -> None:
        """Persist task lifecycle metadata; persistence errors fail closed."""
        if self.task_state_store is not None:
            getter = getattr(self.task_state_store, "get", None)
            previous = getter(task_id) if callable(getter) else None
            current = self.task_state_store.record(
                task_id=task_id, state=state, attempts=attempts,
                idempotency_key=idempotency_key, error=error,
            )
            # State summaries can revisit an already finalized task. Persist a
            # timeline event only when its durable lifecycle record changes.
            changed = (
                previous is None or not isinstance(current, dict) or any(
                    previous.get(field) != current.get(field)
                    for field in ("state", "attempts", "idempotency_key", "error")
                )
            )
            if changed:
                self.task_state_store.append_event(
                    event_type=f"STATE_{state}",
                    agent_name="orchestration-coordinator",
                    task_id=task_id,
                    detail=error,
                )

    def _publish_task_event(self, event_type: EventType, *, agent_name: str, task_id: str | None, detail: str | None = None) -> None:
        if self._event_bus is None:
            return
        payload = {'agent_name': agent_name, 'task_id': task_id}
        if detail is not None:
            payload['detail'] = detail
        if self.task_state_store is not None:
            try:
                self.task_state_store.append_event(
                    event_type=event_type.value,
                    agent_name=agent_name,
                    task_id=task_id,
                    detail=detail,
                )
            except Exception as exc:
                self.event_delivery_errors.append(
                    f"Task timeline persistence for {task_id or agent_name}: {exc}"
                )
        try:
            self.publish(event_type, payload)
        except Exception as exc:
            # Telemetry failures are recorded separately and never rewrite
            # the actual result of an already executed agent task.
            self.event_delivery_errors.append(
                f'{event_type.value} for {task_id or agent_name}: {exc}'
            )

    def _authorize_execution(self, *, agent_name: str, task_id: str | None, resource: str) -> None:
        if self.session_registry is not None:
            if not self.runtime_session_id or not self.principal_id:
                raise PermissionError("Execution denied: Runtime session identity is incomplete.")
            self.session_registry.assert_active(
                session_id=self.runtime_session_id,
                principal_id=self.principal_id,
            )
        authorizer = self.execution_authorizer
        if authorizer is None:
            raise PermissionError("Execution denied: no SAEL authorizer is configured.")
        decision = authorizer(agent_name=agent_name, task_id=task_id, resource=resource)
        allowed = getattr(decision, "allowed", decision)
        if allowed is not True:
            raise PermissionError("Execution denied: SAEL did not explicitly allow this task.")

    def execute(
        self,
        *,
        schedule: ExecutionSchedule,
        registry,
        context: OrchestrationContext,
    ) -> CoordinationResult:
        result = CoordinationResult(success=True)
        if not self._valid_schedule(schedule):
            return CoordinationResult(
                success=False,
                metadata={"error": "Invalid schedule: duplicate IDs, missing dependencies, or cycle."},
            )

        if self.task_state_store is not None:
            try:
                registrations = [
                    (task.task_id or f"task-{index}",
                     (task.task_id or f"task-{index}") if task.idempotent else None)
                    for index, task in enumerate(schedule.tasks)
                ]
                conflict = self.task_state_store.create_pending_batch(
                    registrations,
                    orchestration_session_id=self.runtime_session_id or context.session_id,
                    principal_id=self.principal_id,
                )
                if conflict is not None:
                    return CoordinationResult(
                        success=False,
                        metadata={
                            "error": f"Task ID '{conflict}' already exists; task replay/reuse is denied.",
                            "duplicate_task_id": conflict,
                        },
                    )
            except Exception as exc:
                return CoordinationResult(success=False, metadata={"error": f"Task state persistence failed before execution: {exc}"})

        if schedule.mode == ExecutionMode.DEPENDENCY:
            self._execute_dependency_schedule(schedule, registry, context, result)
        else:
            for index, task in enumerate(schedule.tasks):
                task_id = task.task_id or f"task-{index}"
                if context.cancellation_requested:
                    result.results.append(AgentExecutionResult(
                        agent_name=task.agent_name, task_id=task_id,
                        success=False, skipped=True, cancelled=True, error='Orchestration cancellation requested.'
                    ))
                    self._publish_task_event(EventType.TASK_CANCELLED, agent_name=task.agent_name, task_id=task_id)
                    result.success = False
                    continue
                execution = self._execute_agent(
                    task.agent_name, registry, context, task_id=task_id,
                    requires_approval=task.requires_approval,
                    max_attempts=task.max_attempts,
                    idempotent=task.idempotent,
                    retry_backoff_seconds=task.retry_backoff_seconds,
                    required_capabilities=task.required_capabilities,
                )
                result.results.append(execution)
                if not execution.success:
                    result.success = False

        if self.task_state_store is not None:
            try:
                for item in result.results:
                    state = (
                        "SUCCEEDED" if item.success else
                        "CANCELLED" if item.cancelled else "SKIPPED" if item.skipped else "FAILED"
                    )
                    self._record_task_state(
                        task_id=item.task_id or item.agent_name,
                        state=state,
                        attempts=item.attempts,
                        idempotency_key=(item.task_id or item.agent_name),
                        error=item.error,
                    )
            except Exception as exc:
                result.success = False
                result.metadata["state_persistence_error"] = str(exc)

        result.metadata["execution_mode"] = schedule.mode.name
        result.metadata["tasks"] = len(result.results)
        result.metadata["completed"] = sum(
            item.success for item in result.results
        )
        result.metadata["failed"] = sum(
            not item.success and not item.skipped for item in result.results
        )
        result.metadata["skipped"] = sum(item.skipped for item in result.results)
        return result

    def quarantine_interrupted_tasks(self) -> list[dict[str, Any]]:
        """Quarantine RUNNING tasks after a confirmed Runtime restart."""
        if self.task_state_store is None:
            raise RuntimeError("Task recovery requires a durable task state store.")
        return self.task_state_store.mark_interrupted_running()

    def reconcile_interrupted_task(
        self, *, task_id: str, agent_name: str, outcome: str,
        evidence_ref: str, approval_ref: str,
    ) -> dict[str, Any]:
        """Reconcile an uncertain task only after evidence, approval and fresh SAEL checks."""
        if self.task_state_store is None:
            raise RuntimeError("Task recovery requires a durable task state store.")
        state = self.task_state_store.get(task_id)
        if state is None or state.get("state") != "RECONCILIATION_REQUIRED":
            raise PermissionError("Recovery denied: task is not awaiting reconciliation.")
        if outcome not in {"SUCCEEDED", "FAILED"}:
            raise ValueError("Recovery outcome must be terminal: SUCCEEDED or FAILED.")
        if not evidence_ref or not approval_ref:
            raise PermissionError("Recovery denied: evidence and approval references are required.")

        # Runtime-bound recovery is disabled until the Runtime-owned Recovery
        # Authority is wired to reconcile_with_verified_recovery(). The legacy
        # callback sequence below is retained only for isolated, unbound tests.
        if self._runtime_bound:
            try:
                raise PermissionError(
                    "Runtime-bound recovery is unavailable: trusted Recovery Authority "
                    "and atomic verified-recovery integration are not configured."
                )
            except Exception as exc:
                self.task_state_store.append_event(
                    task_id=task_id, agent_name="runtime-recovery",
                    event_type="TASK_RECONCILIATION_DENIED",
                    detail=f"Recovery verification failed: {exc}",
                )
                raise

        evidence_verifier = self.recovery_evidence_verifier
        approval_verifier = self.recovery_approval_verifier
        recovery_authorizer = self.recovery_authorizer
        if evidence_verifier is None or approval_verifier is None or recovery_authorizer is None:
            raise PermissionError("Recovery denied: trusted evidence, approval and SAEL recovery verifiers must all be configured.")

        verification = {
            "task_id": task_id, "agent_name": agent_name, "outcome": outcome,
            "evidence_ref": evidence_ref, "approval_ref": approval_ref,
            "idempotency_key": state.get("idempotency_key"),
        }
        try:
            # Recovery is a privileged operation: it must run under the
            # currently authenticated Runtime session, never the interrupted
            # task's historical session identity.
            if (self.session_registry is None or not self.runtime_session_id
                    or not self.principal_id):
                raise PermissionError(
                    "Recovery denied: an active authenticated Runtime session is required."
                )
            self.session_registry.assert_active(
                session_id=self.runtime_session_id,
                principal_id=self.principal_id,
            )
            if evidence_verifier(**verification) is not True:
                raise PermissionError("Recovery denied: external outcome evidence was not verified.")
            if approval_verifier(**verification) is not True:
                raise PermissionError("Recovery denied: operator approval was not verified.")
            resource = f"{self.authorization_resource_prefix}/{agent_name}/{task_id}"
            decision = recovery_authorizer(
                agent_name=agent_name, task_id=task_id, resource=resource,
                action="task.reconcile",
            )
            if getattr(decision, "allowed", decision) is not True:
                raise PermissionError("Recovery denied: fresh SAEL authorization was not explicitly allowed.")
            # Close the avoidable gap between potentially slow evidence/approval
            # verification and the durable state transition. This is a final
            # liveness check; cross-database atomicity still requires a shared
            # transaction or revocation fencing token.
            self.session_registry.assert_active(
                session_id=self.runtime_session_id,
                principal_id=self.principal_id,
            )
        except Exception as exc:
            self.task_state_store.append_event(
                task_id=task_id, agent_name="runtime-recovery",
                event_type="TASK_RECONCILIATION_DENIED",
                detail=f"Recovery verification failed: {exc}",
            )
            raise

        # Trusted Runtime-bound recovery must enforce a single shared SQLite
        # database; ordinary task execution need not configure durable recovery.
        registry_database = getattr(self.session_registry, "database", None)
        if self._runtime_bound and (
            not isinstance(registry_database, str) or registry_database == ":memory:"
            or self.task_state_store.database == ":memory:"
            or Path(self.task_state_store.database).resolve() != Path(registry_database).resolve()
        ):
            raise PermissionError("Atomic recovery denied: Runtime Session Registry and Task State Store must share one file-backed SQLite database.")
        fenced_commit = getattr(self.task_state_store, "reconcile_with_runtime_authority", None)
        epoch_reader = getattr(self.session_registry, "session_authority_epoch", None)
        clock = getattr(self.session_registry, "current_time", None)
        if self._runtime_bound and not (
            callable(fenced_commit) and callable(epoch_reader) and callable(clock)
        ):
            raise PermissionError("Atomic recovery denied: Runtime authority fencing primitives are unavailable.")
        if callable(fenced_commit) and callable(epoch_reader) and callable(clock):
            expected_epoch = epoch_reader(
                session_id=self.runtime_session_id, principal_id=self.principal_id,
            )
            reconciled = fenced_commit(
                task_id=task_id, outcome=outcome, agent_name=agent_name,
                evidence_ref=evidence_ref, approval_ref=approval_ref,
                expected_attempts=state.get("attempts", 0),
                expected_idempotency_key=state.get("idempotency_key"),
                principal_id=self.principal_id, session_id=self.runtime_session_id,
                expected_authority_epoch=expected_epoch, now=clock(),
            )
        else:
            # Lightweight coordinator fakes used by isolated unit tests do not
            # model the trusted Runtime database. They cannot be used by
            # from_runtime_context(), which validates the shared DB contract.
            reconciled = self.task_state_store.reconcile(
                task_id=task_id, outcome=outcome, agent_name=agent_name,
                evidence_ref=evidence_ref, approval_ref=approval_ref,
                expected_attempts=state.get("attempts", 0),
                expected_idempotency_key=state.get("idempotency_key"),
            )
        if reconciled is None:
            raise PermissionError("Recovery denied: task state or Runtime authority changed before atomic commit.")
        return reconciled

    def _valid_schedule(self, schedule: ExecutionSchedule) -> bool:
        ids = [
            task.task_id or task.agent_name
            for task in schedule.tasks
        ]
        if len(ids) != len(set(ids)):
            return False
        if any(task.max_attempts < 1 or task.max_attempts > 5 for task in schedule.tasks):
            return False
        if any(not math.isfinite(task.retry_backoff_seconds) or task.retry_backoff_seconds < 0 or task.retry_backoff_seconds > 10 for task in schedule.tasks):
            return False
        if any(task.max_attempts > 1 and not task.idempotent for task in schedule.tasks):
            return False
        known = set(ids)
        remaining = {
            task.task_id or task.agent_name: set(task.dependencies)
            for task in schedule.tasks
        }
        if any(not deps.issubset(known) for deps in remaining.values()):
            return False
        completed: set[str] = set()
        while remaining:
            ready = {
                task_id for task_id, deps in remaining.items()
                if deps.issubset(completed)
            }
            if not ready:
                return False
            completed.update(ready)
            for task_id in ready:
                remaining.pop(task_id)
        return True

    def _execute_dependency_schedule(
        self, schedule, registry, context, result
    ) -> None:
        pending = {
            (task.task_id or task.agent_name): task
            for task in schedule.tasks
        }
        outcomes: dict[str, bool] = {}
        outputs: dict[str, Any] = {}
        output_senders: dict[str, str] = {}
        while pending:
            ready_ids = [
                task_id for task_id, task in pending.items()
                if all(dependency in outcomes for dependency in task.dependencies)
            ]
            # The schedule was validated; lack of ready tasks is defensive.
            if not ready_ids:
                result.success = False
                break
            for task_id in ready_ids:
                task = pending.pop(task_id)
                if context.cancellation_requested:
                    execution = AgentExecutionResult(
                        agent_name=task.agent_name, task_id=task_id,
                        success=False, skipped=True, cancelled=True,
                        error='Orchestration cancellation requested.'
                    )
                    result.results.append(execution)
                    self._publish_task_event(EventType.TASK_CANCELLED, agent_name=task.agent_name, task_id=task_id)
                    outcomes[task_id] = False
                    result.success = False
                    continue
                failed_dependencies = [
                    dependency for dependency in task.dependencies
                    if outcomes.get(dependency) is False
                ]
                if failed_dependencies:
                    execution = AgentExecutionResult(
                        agent_name=task.agent_name,
                        task_id=task_id,
                        success=False,
                        skipped=True,
                        error="Blocked by failed dependencies: "
                        + ", ".join(failed_dependencies),
                    )
                else:
                    execution = self._execute_agent(
                        task.agent_name, registry, context, task_id=task_id,
                        requires_approval=task.requires_approval,
                        max_attempts=task.max_attempts,
                        idempotent=task.idempotent,
                        retry_backoff_seconds=task.retry_backoff_seconds,
                        required_capabilities=task.required_capabilities,
                        dependency_outputs={
                            dependency: outputs[dependency]
                            for dependency in task.dependencies
                            if dependency in outputs
                        },
                        dependency_messages=[
                            AgentMessageEnvelope.create(
                                orchestration_id=context.orchestration_id,
                                task_id=task_id,
                                sender_agent=output_senders[dependency],
                                recipient_agent=task.agent_name,
                                message_type="dependency.result",
                                provenance_task_ids=(dependency,),
                                payload=outputs[dependency],
                            ).to_dict()
                            for dependency in task.dependencies
                            if dependency in outputs and dependency in output_senders
                        ],
                    )
                result.results.append(execution)
                outcomes[task_id] = execution.success
                if execution.success:
                    output_senders[task_id] = task.agent_name
                    try:
                        outputs[task_id] = snapshot_dependency_value(execution.output)
                    except Exception as exc:
                        # Preserve task completion, but never pass arbitrary
                        # Python objects or unbounded data to downstream Agents.
                        outputs[task_id] = {
                            "available": False,
                            "reason": f"Dependency output rejected: {exc}",
                        }
                if not execution.success:
                    result.success = False

    def _execute_agent(
        self,
        agent_name: str,
        registry,
        context: OrchestrationContext,
        *,
        task_id: str | None = None,
        requires_approval: bool = False,
        max_attempts: int = 1,
        idempotent: bool = False,
        retry_backoff_seconds: float = 0.5,
        required_capabilities: tuple[str, ...] = (),
        dependency_outputs: dict[str, Any] | None = None,
        dependency_messages: list[dict[str, Any]] | None = None,
    ) -> AgentExecutionResult:
        agent = registry.get(agent_name)
        if agent is None:
            self._publish_task_event(EventType.TASK_FAILED, agent_name=agent_name, task_id=task_id, detail='Agent not registered.')
            return AgentExecutionResult(
                agent_name=agent_name,
                task_id=task_id,
                success=False,
                error="Agent not registered.",
            )
        available_capabilities = set(getattr(agent, "capability_names", ()))
        missing_capabilities = sorted(set(required_capabilities) - available_capabilities)
        if missing_capabilities:
            detail = "Agent no longer satisfies required capabilities: " + ", ".join(missing_capabilities)
            self._publish_task_event(EventType.TASK_FAILED, agent_name=agent_name, task_id=task_id, detail=detail)
            return AgentExecutionResult(
                agent_name=agent_name, task_id=task_id, success=False, error=detail,
            )

        if requires_approval:
            verifier = self.approval_verifier
            if verifier is None:
                approval_error = 'Approval required but no trusted approval verifier is configured.'
            else:
                try:
                    approval = verifier(agent_name=agent_name, task_id=task_id)
                    if approval is not True:
                        approval_error = 'Required human approval was not explicitly verified.'
                    else:
                        approval_error = None
                except Exception as exc:
                    approval_error = f'Approval verification failed: {exc}'
            if approval_error is not None:
                self._publish_task_event(EventType.TASK_FAILED, agent_name=agent_name, task_id=task_id, detail=approval_error)
                return AgentExecutionResult(agent_name=agent_name, task_id=task_id, success=False, error=approval_error)
        try:
            authorization_resource = f"{self.authorization_resource_prefix}/{agent_name}/{task_id or 'unidentified'}" if hasattr(self, 'authorization_resource_prefix') else f"agent:{agent_name}:task:{task_id or 'unidentified'}"
            self._authorize_execution(agent_name=agent_name, task_id=task_id, resource=authorization_resource)
        except Exception as exc:
            self._publish_task_event(EventType.TASK_FAILED, agent_name=agent_name, task_id=task_id, detail=str(exc))
            return AgentExecutionResult(
                agent_name=agent_name,
                task_id=task_id,
                success=False,
                error=str(exc),
            )

        effective_task_id = task_id or f"task-{context.session_id}-{agent_name}"
        try:
            task_context = context.fork_for_task(effective_task_id)
        except Exception as exc:
            self._publish_task_event(EventType.TASK_FAILED, agent_name=agent_name, task_id=task_id, detail=f"Task context isolation failed: {exc}")
            return AgentExecutionResult(
                agent_name=agent_name,
                task_id=task_id,
                success=False,
                error=f"Task context isolation failed: {exc}",
            )

        if (max_attempts < 1 or max_attempts > 5 or (max_attempts > 1 and not idempotent)
                or not math.isfinite(retry_backoff_seconds) or retry_backoff_seconds < 0 or retry_backoff_seconds > 10):
            error = 'Invalid retry configuration: retries require idempotent=True and max_attempts between 1 and 5.'
            return AgentExecutionResult(agent_name=agent_name, task_id=task_id, success=False, error=error, attempts=0)
        self._publish_task_event(EventType.TASK_STARTED, agent_name=agent_name, task_id=task_id)
        context.activate_agent(agent_name)
        last_error = None
        for attempt in range(1, max_attempts + 1):
            try:
                # Each attempt receives a fresh isolated context and stable idempotency key.
                task_context = context.fork_for_task(effective_task_id)
                task_context.metadata['idempotency_key'] = effective_task_id
                task_context.metadata['attempt'] = attempt
                if dependency_outputs is not None:
                    task_context.metadata['dependency_outputs'] = deepcopy(dependency_outputs)
                if dependency_messages is not None:
                    # Each retry receives an independent bounded snapshot; an Agent
                    # cannot poison the next attempt by mutating its message metadata.
                    task_context.metadata['dependency_messages'] = snapshot_dependency_value(
                        dependency_messages
                    )
                task_context.activate_agent(agent_name)

                def authority_checkpoint():
                    # Re-check both signed Runtime session lease and SAEL at
                    # every cooperative checkpoint; do not bypass the session gate.
                    self._authorize_execution(
                        agent_name=agent_name,
                        task_id=task_id,
                        resource=authorization_resource,
                    )
                    return True

                task_context.set_cancellation_check(authority_checkpoint)
                task_context.raise_if_cancelled()
                # Revalidate the selected Agent's advertised capability contract
                # immediately before dispatch; routing-time metadata may be stale.
                current_capabilities = set(getattr(agent, "capability_names", ()))
                if not set(required_capabilities).issubset(current_capabilities):
                    raise PermissionError("Agent capability contract changed before execution.")
                if attempt == 1 and self.task_state_store is not None:
                    if not self.task_state_store.claim_pending(
                        task_id=effective_task_id,
                        idempotency_key=effective_task_id if idempotent else None,
                        orchestration_session_id=self.runtime_session_id or context.session_id,
                        principal_id=self.principal_id,
                    ):
                        context.fail_agent(agent_name)
                        detail = (
                            f"Task '{effective_task_id}' is not a fresh PENDING task; "
                            "duplicate or stale execution denied."
                        )
                        self._publish_task_event(
                            EventType.TASK_FAILED, agent_name=agent_name,
                            task_id=task_id, detail=detail,
                        )
                        return AgentExecutionResult(
                            agent_name=agent_name, task_id=task_id,
                            success=False, error=detail, attempts=0,
                        )
                elif attempt > 1:
                    self._record_task_state(
                        task_id=effective_task_id, state="RUNNING", attempts=attempt,
                        idempotency_key=effective_task_id if idempotent else None,
                    )
                else:
                    self._record_task_state(
                        task_id=effective_task_id, state="RUNNING", attempts=attempt,
                        idempotency_key=effective_task_id if idempotent else None,
                    )
                output = agent.run(task_context)
                # Catch a revocation that arrived during a non-cooperative agent
                # call before reporting the task as successful.
                task_context.raise_if_cancelled()
                task_context.complete_agent(agent_name)
                try:
                    self._record_task_state(
                        task_id=effective_task_id, state="SUCCEEDED", attempts=attempt,
                        idempotency_key=effective_task_id if idempotent else None,
                    )
                except Exception as store_exc:
                    # The agent already ran. Never retry an uncertain side effect
                    # merely because the success journal could not be committed.
                    context.fail_agent(agent_name)
                    detail = f"Agent returned, but SUCCEEDED state could not be persisted: {store_exc}"
                    self._publish_task_event(EventType.TASK_FAILED, agent_name=agent_name, task_id=task_id, detail=detail)
                    return AgentExecutionResult(agent_name=agent_name, task_id=task_id, success=False, error=detail, attempts=attempt)
                context.complete_agent(agent_name)
                self._publish_task_event(EventType.TASK_COMPLETED, agent_name=agent_name, task_id=task_id)
                return AgentExecutionResult(agent_name=agent_name, task_id=task_id, success=True, output=output, attempts=attempt)
            except InterruptedError as exc:
                context.fail_agent(agent_name)
                try:
                    self._record_task_state(task_id=effective_task_id, state="CANCELLED", attempts=attempt, idempotency_key=effective_task_id if idempotent else None, error=str(exc))
                except Exception as store_exc:
                    exc = RuntimeError(f"{exc}; cancellation state persistence failed: {store_exc}")
                self._publish_task_event(EventType.TASK_CANCELLED, agent_name=agent_name, task_id=task_id, detail=str(exc))
                return AgentExecutionResult(agent_name=agent_name, task_id=task_id, success=False, skipped=True, error=str(exc), attempts=attempt)
            except Exception as exc:
                last_error = exc
                # Revalidate authority after every failed attempt, including the
                # terminal attempt, before retry/backoff or ordinary failure.
                try:
                    task_context.raise_if_cancelled()
                except InterruptedError as cancel_exc:
                    context.fail_agent(agent_name)
                    detail = str(cancel_exc)
                    try:
                        self._record_task_state(
                            task_id=effective_task_id, state="CANCELLED",
                            attempts=attempt,
                            idempotency_key=effective_task_id if idempotent else None,
                            error=detail,
                        )
                    except Exception as store_exc:
                        detail = f"{detail}; cancellation state persistence failed: {store_exc}"
                    self._publish_task_event(EventType.TASK_CANCELLED, agent_name=agent_name, task_id=task_id, detail=detail)
                    return AgentExecutionResult(
                        agent_name=agent_name, task_id=task_id, success=False,
                        skipped=True, cancelled=True, error=detail, attempts=attempt,
                    )
                if context.cancellation_requested:
                    context.fail_agent(agent_name)
                    detail = "Cancellation requested; retry suppressed."
                    try:
                        self._record_task_state(task_id=effective_task_id, state="CANCELLED", attempts=attempt, idempotency_key=effective_task_id if idempotent else None, error=detail)
                    except Exception as store_exc:
                        detail = f"{detail}; cancellation state persistence failed: {store_exc}"
                    self._publish_task_event(EventType.TASK_CANCELLED, agent_name=agent_name, task_id=task_id, detail=detail)
                    return AgentExecutionResult(
                        agent_name=agent_name, task_id=task_id, success=False,
                        skipped=True, cancelled=True, error=detail, attempts=attempt,
                    )
                if attempt >= max_attempts:
                    break
                delay = min(retry_backoff_seconds * (2 ** (attempt - 1)), 10.0)
                if context.cancellation_token.wait(delay):
                    context.fail_agent(agent_name)
                    detail = "Cancellation requested during retry backoff."
                    try:
                        self._record_task_state(task_id=effective_task_id, state="CANCELLED", attempts=attempt, idempotency_key=effective_task_id if idempotent else None, error=detail)
                    except Exception as store_exc:
                        detail = f"{detail}; cancellation state persistence failed: {store_exc}"
                    self._publish_task_event(EventType.TASK_CANCELLED, agent_name=agent_name, task_id=task_id, detail=detail)
                    return AgentExecutionResult(
                        agent_name=agent_name, task_id=task_id, success=False,
                        skipped=True, cancelled=True, error=detail, attempts=attempt,
                    )
        context.fail_agent(agent_name)
        detail = f'Execution failed after {max_attempts} attempt(s): {last_error}'
        try:
            self._record_task_state(task_id=effective_task_id, state="FAILED", attempts=max_attempts, idempotency_key=effective_task_id if idempotent else None, error=detail)
        except Exception as store_exc:
            detail = f"{detail}; task state persistence failed: {store_exc}"
        self._publish_task_event(EventType.TASK_FAILED, agent_name=agent_name, task_id=task_id, detail=detail)
        return AgentExecutionResult(agent_name=agent_name, task_id=task_id, success=False, error=detail, attempts=max_attempts)

    def merge_results(self, coordination: CoordinationResult) -> dict[str, Any]:
        """Merge successful results by task ID to avoid collisions for reused agents."""
        merged = {}
        for index, item in enumerate(coordination.results):
            if item.success:
                merged[item.task_id or f"task-{index}"] = item.output
        return merged

    def __repr__(self) -> str:
        return "OrchestrationCoordinator()"
