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


class Orchestrator:
    """Coordinate cognition; never grant execution authority itself."""

    def __init__(
        self,
        *,
        strategy: OrchestrationStrategy = DEFAULT_STRATEGY,
        pipeline: OrchestrationPipeline = DEFAULT_PIPELINE,
        execution_authorizer: ExecutionAuthorizer | None = None,
    ) -> None:
        self.state = OrchestrationStateMachine()
        self.context = OrchestrationContext()
        self.strategy = strategy
        self.pipeline = pipeline
        # No authorizer means no permission to execute. The Runtime must
        # connect this hook to its Security & Authority Enforcement Layer.
        self.execution_authorizer = execution_authorizer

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
        security_manager = getattr(runtime_context, "security_manager", None)
        if security_manager is None:
            raise RuntimeError(
                "Cannot bind Orchestrator: Runtime has no SecurityManager."
            )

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
