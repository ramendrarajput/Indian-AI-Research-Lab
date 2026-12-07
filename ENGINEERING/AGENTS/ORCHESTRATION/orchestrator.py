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

from typing import Any, Callable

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
_TRUSTED_RUNTIME_BINDING = object()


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
        _runtime_binding_token: object | None = None,
    ) -> None:
        if execution_authorizer is not None and _runtime_binding_token is not _TRUSTED_RUNTIME_BINDING:
            raise PermissionError("Execution authorizers may only be installed by trusted Runtime bootstrap.")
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

        return cls(
            strategy=strategy,
            pipeline=pipeline,
            execution_authorizer=authorize_execution,
            session_registry=session_registry,
            runtime_session_id=session_id,
            principal_id=principal.principal_id,
            _runtime_binding_token=_TRUSTED_RUNTIME_BINDING,
        )

    def initialize(
        self,
        *,
        observation: Any,
        objective: Any,
    ) -> None:
        """Initialize a new orchestration session."""
        self.context.clear()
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

    def _authorize_execution(self, agent: Any) -> None:
        """Fail closed unless an external policy boundary explicitly allows."""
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

    def execute_pipeline(self, agent: Any):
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
                self._authorize_execution(agent)
                self.transition(
                    OrchestrationState.EXECUTING,
                    "Execution authorized; execution started.",
                )
                # Re-check immediately before entering the executor. Agents can
                # call context.raise_if_cancelled() at additional safe points.
                self.context.raise_if_cancelled()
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
