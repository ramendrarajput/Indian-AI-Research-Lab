"""
===============================================================================
Project BRAHMA
Universal Orchestrator

File:
    orchestrator.py

Purpose:
    Coordinate the cognitive lifecycle while keeping execution authority
    outside the reasoning and planning components.

Security:
    Execution is deny-by-default. A Runtime-provided authorization callback
    must explicitly approve a plan before agent.execute() is called.
===============================================================================
"""

from __future__ import annotations

from typing import Any, Callable, Mapping
from uuid import uuid4

from .orchestration_state import (
    OrchestrationState,
    OrchestrationStateMachine,
)

from .orchestration_context import OrchestrationContext

from .orchestration_strategy import (
    OrchestrationStrategy,
    DEFAULT_STRATEGY,
)

from ENGINEERING.CORE.IMPLEMENTATION.security_manager import (
    AuthorizationRequest,
    Principal,
)

from .orchestration_pipeline import (
    OrchestrationPipeline,
    DEFAULT_PIPELINE,
)


ExecutionAuthorizer = Callable[..., Any]


class Orchestrator:
    """Coordinate cognition; never grant execution authority itself."""

    def __init__(
        self,
        *,
        strategy: OrchestrationStrategy = DEFAULT_STRATEGY,
        pipeline: OrchestrationPipeline = DEFAULT_PIPELINE,
        execution_authorizer: ExecutionAuthorizer | None = None,
        session_registry: Any = None,
        runtime_session_id: str | None = None,
        principal_id: str | None = None,
        agent_capability_service: Any = None,
        capability_action: str = "agent.execute",
        capability_resource: str | None = None,
        emergency_stop_controller: Any = None,
        budget_grant_id: str | None = None,
        runtime_execution_gateway: Any = None,
        execution_principal: Principal | None = None,
    ) -> None:
        self.state = OrchestrationStateMachine()
        self.context = OrchestrationContext()
        self.strategy = strategy
        self.pipeline = pipeline
        # No authorizer means no permission to execute. The Runtime must
        # connect this hook to its Security & Authority Enforcement Layer.
        self.execution_authorizer = execution_authorizer
        self.session_registry = session_registry
        self.runtime_session_id = runtime_session_id
        self.principal_id = principal_id
        self.agent_capability_service = agent_capability_service
        self.capability_action = capability_action
        self.capability_resource = capability_resource
        self.emergency_stop_controller = emergency_stop_controller
        self.budget_grant_id = budget_grant_id
        self.runtime_execution_gateway = runtime_execution_gateway
        self.execution_principal = execution_principal
        if emergency_stop_controller is not None:
            emergency_stop_controller.register(self.context, budget_grant_id=budget_grant_id)

    @classmethod
    def from_runtime_context(
        cls,
        runtime_context: Any,
        *,
        principal: Principal,
        resource: str,
        strategy: OrchestrationStrategy = DEFAULT_STRATEGY,
        pipeline: OrchestrationPipeline = DEFAULT_PIPELINE,
    ) -> "Orchestrator":
        """Bind to the Runtime's SAEL; identity/resource are trusted bootstrap inputs."""
        if not isinstance(principal, Principal) or not principal.authenticated:
            raise PermissionError("Orchestration requires an authenticated trusted Principal.")
        runtime_principal = getattr(runtime_context, "authenticated_principal", None)
        if not isinstance(runtime_principal, Principal) or not runtime_principal.authenticated:
            raise PermissionError("Runtime context has no trusted authenticated Principal.")
        if (runtime_principal.principal_id != principal.principal_id
                or runtime_principal.permissions != principal.permissions):
            raise PermissionError("Orchestrator Principal must match the trusted Runtime Principal.")
        principal = runtime_principal
        security_manager = getattr(runtime_context, "security_manager", None)
        if security_manager is None:
            raise RuntimeError(
                "Cannot bind Orchestrator: Runtime has no SecurityManager."
            )
        session_id = getattr(getattr(runtime_context, "metadata", None), "session_id", "")
        if not isinstance(session_id, str) or not session_id.strip():
            raise RuntimeError("Runtime metadata must provide a non-empty session_id.")
        session_registry = getattr(runtime_context, "session_registry", None)
        if session_registry is None:
            raise RuntimeError("Runtime session registry is required for authenticated orchestration.")
        checker = getattr(session_registry, "assert_active", None)
        if not callable(checker):
            raise TypeError("Runtime session registry must provide assert_active().")
        checker(session_id=session_id, principal_id=principal.principal_id)

        def authorize_execution(**_kwargs: Any):
            return security_manager.authorize(
                AuthorizationRequest(
                    principal=principal,
                    action="agent.execute",
                    resource=resource,
                )
            )

        instance = cls(
            strategy=strategy,
            pipeline=pipeline,
            execution_authorizer=authorize_execution,
            session_registry=session_registry,
            runtime_session_id=session_id,
            principal_id=principal.principal_id,
            agent_capability_service=getattr(runtime_context, "agent_capability_service", None),
            capability_action="agent.execute",
            capability_resource=resource,
            emergency_stop_controller=getattr(runtime_context, "emergency_stop_controller", None),
            budget_grant_id=getattr(runtime_context, "agent_budget_grant_id", None),
            runtime_execution_gateway=getattr(runtime_context, "runtime_execution_gateway", None),
            execution_principal=principal,
        )
        # Only the SAEL facade registered by trusted Runtime bootstrap is exposed.
        # Never copy the Knowledge Graph backend or SQLite connection into Agent context.
        resolver = getattr(runtime_context, "resolve", None)
        if callable(resolver):
            instance.context.knowledge_gateway = resolver("knowledge_access_gateway")
        return instance

    def initialize(
        self,
        *,
        observation: Any,
        objective: Any,
    ) -> None:
        """Initialize a new orchestration session."""
        # Preserve the Runtime-owned SAEL facade across working-state reset.
        # clear() intentionally drops it; initialization must rebind the same
        # trusted reference rather than silently disabling Agent knowledge access.
        knowledge_gateway = self.context.knowledge_gateway
        self.context.clear()
        self.context.knowledge_gateway = knowledge_gateway
        self.context.observation = observation
        self.context.objective = objective
        self.state.transition_to(
            OrchestrationState.INITIALIZED,
            "Orchestration initialized.",
        )

    def transition(
        self,
        state: OrchestrationState,
        description: str = "",
    ) -> None:
        self.state.transition_to(state, description)

    def _authorize_execution(
        self, agent: Any, capability_token: str | None = None,
        task_id: str | None = None, delegation_token: str | None = None,
    ) -> None:
        """Fail closed unless an external policy boundary explicitly allows."""
        stop_controller = self.emergency_stop_controller
        if stop_controller is not None:
            stop_controller.assert_running(orchestration_id=self.context.orchestration_id)
        capability_service = self.agent_capability_service
        capability_scope = None
        if capability_service is not None:
            identity = getattr(agent, "identity", None)
            agent_id = getattr(identity, "uid", None)
            if not isinstance(agent_id, str) or not agent_id.strip() or agent_id != agent_id.strip():
                raise PermissionError("Execution denied: Agent has no canonical AgentIdentity.uid.")
            if not isinstance(capability_token, str) or not capability_token:
                raise PermissionError("Execution denied: Runtime-bound Agent capability is required.")
            try:
                capability_service.assert_registered_agent(agent)
            except Exception as exc:
                raise PermissionError("Execution denied: Agent is not the trusted registered implementation.") from exc
            if (not isinstance(task_id, str) or not task_id.strip()
                    or task_id != task_id.strip()):
                raise PermissionError(
                    "Execution denied: canonical task_id is required for Runtime-bound Agent execution."
                )
            resource = self.capability_resource
            if not isinstance(resource, str) or not resource.strip():
                raise PermissionError("Execution denied: capability resource is not configured.")
            capability_scope = {
                "agent_id": agent_id, "action": self.capability_action,
                "resource": resource, "task_id": task_id,
            }
            if getattr(capability_service, "delegation_enabled", False):
                if not isinstance(delegation_token, str) or not delegation_token:
                    raise PermissionError("Execution denied: signed delegation grant is required.")
                capability_scope["delegation_token"] = delegation_token
            try:
                capability_service.verify_for_use(capability_token, agent=agent, **capability_scope)
            except Exception as exc:
                raise PermissionError("Execution denied: Agent capability verification failed.") from exc

        authorizer = self.execution_authorizer
        if authorizer is None:
            raise PermissionError(
                "Execution denied: no Security & Authority Enforcement "
                "authorizer is configured."
            )

        if self.session_registry is not None:
            if not self.runtime_session_id or not self.principal_id:
                raise PermissionError("Execution denied: Runtime session identity is incomplete.")
            self.session_registry.assert_active(
                session_id=self.runtime_session_id,
                principal_id=self.principal_id,
            )

        try:
            allowed = authorizer(
                agent=agent,
                plan=self.context.planning,
                objective=self.context.objective,
                context=self.context,
            )
        except Exception as exc:
            raise PermissionError(
                "Execution denied: authorization check failed."
            ) from exc

        # SAEL authorize() returns an AuthorizationDecision; injected test or
        # host callbacks may return a strict bool. Never use truthiness.
        decision_allowed = getattr(allowed, "allowed", allowed)
        if decision_allowed is not True:
            raise PermissionError(
                "Execution denied: the authorization policy did not "
                "explicitly approve this plan."
            )

        def authorization_checkpoint():
            if stop_controller is not None:
                try:
                    stop_controller.assert_running(orchestration_id=self.context.orchestration_id)
                except Exception:
                    return False
            if capability_service is not None:
                try:
                    # Revalidate the same trusted identity and signed delegation
                    # context as the initial authorization gate on every checkpoint.
                    capability_service.assert_registered_agent(agent)
                    capability_service.verify_for_use(
                        capability_token,
                        agent=agent,
                        **capability_scope,
                    )
                except Exception:
                    return False
            if self.session_registry is not None:
                self.session_registry.assert_active(
                    session_id=self.runtime_session_id,
                    principal_id=self.principal_id,
                )
            current = authorizer(
                agent=agent,
                plan=self.context.planning,
                objective=self.context.objective,
                context=self.context,
            )
            return getattr(current, "allowed", current) is True

        self.context.set_cancellation_check(authorization_checkpoint)

    def execute_pipeline(
        self, agent: Any, *, capability_token: str | None = None,
        task_id: str | None = None, delegation_token: str | None = None,
    ):
        """Run enabled cognitive stages, gating execution through policy."""
        for step in self.pipeline:
            stage = step.stage

            if stage.name == "OBSERVATION":
                self.transition(
                    OrchestrationState.OBSERVING,
                    "Observation received.",
                )

            elif stage.name == "REASONING":
                self.transition(
                    OrchestrationState.REASONING,
                    "Reasoning started.",
                )
                self.context.reasoning = agent.reason(
                    observation=self.context.observation,
                    objective=self.context.objective,
                    context=self.context,
                    memory=self.context.memory,
                )

            elif stage.name == "PLANNING":
                self.transition(
                    OrchestrationState.PLANNING,
                    "Planning started.",
                )
                self.context.planning = agent.plan(
                    objective=self.context.objective,
                    understanding=self.context.reasoning,
                    context=self.context,
                )

            elif stage.name == "EXECUTION":
                # Authorize before changing state or invoking any executor.
                self._authorize_execution(
                    agent, capability_token=capability_token, task_id=task_id,
                    delegation_token=delegation_token,
                )
                self.transition(
                    OrchestrationState.EXECUTING,
                    "Execution authorized; execution started.",
                )
                # Re-check immediately before entering the executor. Agents can
                # call context.raise_if_cancelled() at additional safe points.
                self.context.raise_if_cancelled()
                gateway = self.runtime_execution_gateway
                if gateway is not None:
                    plan = self.context.planning
                    if not isinstance(plan, Mapping):
                        raise PermissionError(
                            "Gateway execution requires a structured plan mapping."
                        )
                    operation_id = plan.get("operation_id")
                    arguments = plan.get("arguments")
                    if (not isinstance(operation_id, str) or not operation_id.strip()
                            or not isinstance(arguments, Mapping)):
                        raise PermissionError(
                            "Gateway execution requires a structured plan mapping with operation_id and JSON arguments."
                        )
                    if self.execution_principal is None:
                        raise PermissionError(
                            "Gateway execution requires the trusted Runtime Principal."
                        )
                    capability_service = self.agent_capability_service
                    verifier_check = getattr(
                        gateway, "is_bound_to_agent_capability_service", None
                    )
                    if (capability_service is None or not callable(verifier_check)
                            or not verifier_check(capability_service)):
                        raise PermissionError(
                            "Execution denied: Runtime gateway lacks the exact bound Agent identity verifier."
                        )
                    if capability_service is None:
                        raise PermissionError("Execution denied: Runtime Agent capability service is unavailable.")
                    if not isinstance(task_id, str) or not task_id.strip():
                        raise PermissionError("Execution denied: canonical Runtime task_id is required.")
                    if not isinstance(self.capability_resource, str) or not self.capability_resource.strip():
                        raise PermissionError("Execution denied: Runtime capability resource is unavailable.")
                    invocation_envelope = capability_service.issue_execution_envelope(
                        agent=agent,
                        capability_token=capability_token,
                        task_id=task_id,
                        delegation_token=delegation_token,
                        orchestration_id=self.context.orchestration_id,
                        operation_id=operation_id,
                        arguments=arguments,
                        capability_resource=self.capability_resource,
                    )
                    self.context.execution = gateway.execute(
                        operation_id=operation_id,
                        execution_id=str(uuid4()),
                        context=self.context,
                        principal=self.execution_principal,
                        arguments=arguments,
                        invocation_envelope=invocation_envelope,
                        agent=agent,
                    )
                else:
                    self.context.execution = agent.execute(
                        plan=self.context.planning,
                        context=self.context,
                    )
                self.context.raise_if_cancelled()

            elif stage.name == "REFLECTION":
                self.transition(
                    OrchestrationState.REFLECTING,
                    "Reflection started.",
                )
                self.context.reflection = agent.reflect(
                    objective=self.context.objective,
                    execution=self.context.execution,
                )

            elif stage.name == "LEARNING":
                self.transition(
                    OrchestrationState.LEARNING,
                    "Learning started.",
                )
                self.context.learning = agent.learn(
                    reflection=self.context.reflection,
                )

        self.transition(
            OrchestrationState.COMPLETED,
            "Pipeline completed.",
        )
        return self.context

    def reset(self) -> None:
        """Reset orchestrator state and context."""
        self.state.reset()
        self.context.clear()

    @property
    def current_state(self):
        return self.state.current_state

    def __repr__(self):
        return (
            "Orchestrator("
            f"state={self.current_state.name}, "
            f"strategy={self.strategy.name})"
        )
