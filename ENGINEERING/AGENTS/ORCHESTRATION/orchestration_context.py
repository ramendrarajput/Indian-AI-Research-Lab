"""
===============================================================================
Project BRAHMA
Orchestration Context

File:
    orchestration_context.py

Purpose:
    Defines the shared cognitive context used by the orchestration
    engine while coordinating multiple agents.

Description:
    The orchestration context represents the complete working memory
    of an active orchestration session.

    It is intentionally provider-independent and technology-independent.

Author:
    Project BRAHMA
===============================================================================
"""

from __future__ import annotations

from dataclasses import dataclass, field
from copy import deepcopy
from threading import Event
from typing import Any, Callable
from uuid import uuid4


class TaskCancellationToken:
    """Thread-safe cooperative cancellation signal shared by task forks."""
    def __init__(self) -> None:
        self._event = Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def wait(self, timeout: float) -> bool:
        """Wait up to timeout seconds; return early when cancellation is requested."""
        return self._event.wait(timeout)

# =============================================================================
# Orchestration Context
# =============================================================================

@dataclass(slots=True)
class OrchestrationContext:
    """
    Shared cognitive context for an orchestration session.
    """

    # -------------------------------------------------------------------------
    # Identity
    # -------------------------------------------------------------------------

    session_id: str = field(default_factory=lambda: str(uuid4()))

    orchestration_id: str = field(default_factory=lambda: str(uuid4()))

    task_id: str | None = None

    cancellation_token: TaskCancellationToken = field(default_factory=TaskCancellationToken, repr=False)

    cancellation_check: Callable[[], Any] | None = field(default=None, repr=False)

    # -------------------------------------------------------------------------
    # Observation
    # -------------------------------------------------------------------------

    observation: Any = None

    objective: Any = None

    # -------------------------------------------------------------------------
    # Cognitive Results
    # -------------------------------------------------------------------------

    reasoning: Any = None

    planning: Any = None

    execution: Any = None

    reflection: Any = None

    learning: Any = None

    # -------------------------------------------------------------------------
    # Knowledge
    # -------------------------------------------------------------------------

    memory: Any = None

    knowledge: Any = None

    # Runtime-owned SAEL facade; shared by task forks, never raw backend handles.
    knowledge_gateway: Any = field(default=None, repr=False)

    # -------------------------------------------------------------------------
    # Agent Information
    # -------------------------------------------------------------------------

    active_agents: list[str] = field(default_factory=list)

    completed_agents: list[str] = field(default_factory=list)

    failed_agents: list[str] = field(default_factory=list)

    # -------------------------------------------------------------------------
    # Runtime Information
    # -------------------------------------------------------------------------

    environment: dict[str, Any] = field(default_factory=dict)

    constraints: dict[str, Any] = field(default_factory=dict)

    metadata: dict[str, Any] = field(default_factory=dict)

    # =========================================================================
    def fork_for_task(self, task_id: str) -> "OrchestrationContext":
        """Create an isolated task context preserving session identity.

        Mutable cognitive state and working collections are deep-copied. If a
        value cannot be copied safely, fail closed rather than silently share
        mutable state between agents.
        """
        if not task_id or not task_id.strip():
            raise ValueError("task_id must not be empty")

        return OrchestrationContext(
            session_id=self.session_id,
            orchestration_id=self.orchestration_id,
            task_id=task_id,
            cancellation_token=self.cancellation_token,
            cancellation_check=self.cancellation_check,
            observation=deepcopy(self.observation),
            objective=deepcopy(self.objective),
            reasoning=deepcopy(self.reasoning),
            planning=deepcopy(self.planning),
            execution=deepcopy(self.execution),
            reflection=deepcopy(self.reflection),
            learning=deepcopy(self.learning),
            memory=deepcopy(self.memory),
            knowledge=deepcopy(self.knowledge),
            knowledge_gateway=self.knowledge_gateway,
            active_agents=[],
            completed_agents=[],
            failed_agents=[],
            environment=deepcopy(self.environment),
            constraints=deepcopy(self.constraints),
            metadata=deepcopy(self.metadata),
        )
    def request_cancellation(self) -> None:
        """Request cooperative cancellation for this orchestration."""
        self.cancellation_token.cancel()

    @property
    def cancellation_requested(self) -> bool:
        return self.cancellation_token.is_cancelled

    def set_cancellation_check(self, check: Callable[[], Any] | None) -> None:
        """Attach a trusted authorization/revocation check for cooperative checkpoints."""
        if check is not None and not callable(check):
            raise TypeError("cancellation check must be callable")
        self.cancellation_check = check

    def raise_if_cancelled(self) -> None:
        """Check cancellation and current authority at a cooperative safe point."""
        if self.cancellation_requested:
            raise InterruptedError('Orchestration cancellation requested.')
        if self.cancellation_check is not None:
            try:
                decision = self.cancellation_check()
                allowed = getattr(decision, "allowed", decision)
                if allowed is not True:
                    self.cancellation_token.cancel()
                    raise InterruptedError("Execution authority was revoked at a checkpoint.")
            except InterruptedError:
                self.cancellation_token.cancel()
                raise
            except Exception as exc:
                self.cancellation_token.cancel()
                raise InterruptedError(
                    "Execution authority checkpoint failed; execution cancelled."
                ) from exc

    # Agent Tracking
    # =========================================================================

    def activate_agent(
        self,
        agent_name: str,
    ) -> None:

        if agent_name not in self.active_agents:
            self.active_agents.append(agent_name)

    # -------------------------------------------------------------------------

    def complete_agent(
        self,
        agent_name: str,
    ) -> None:

        if agent_name in self.active_agents:
            self.active_agents.remove(agent_name)

        if agent_name not in self.completed_agents:
            self.completed_agents.append(agent_name)

    # -------------------------------------------------------------------------

    def fail_agent(
        self,
        agent_name: str,
    ) -> None:

        if agent_name in self.active_agents:
            self.active_agents.remove(agent_name)

        if agent_name not in self.failed_agents:
            self.failed_agents.append(agent_name)

    # =========================================================================
    # Environment
    # =========================================================================

    def set_environment(
        self,
        key: str,
        value: Any,
    ) -> None:

        self.environment[key] = value

    # -------------------------------------------------------------------------

    def get_environment(
        self,
        key: str,
        default: Any = None,
    ) -> Any:

        return self.environment.get(key, default)

    # =========================================================================
    # Constraints
    # =========================================================================

    def set_constraint(
        self,
        key: str,
        value: Any,
    ) -> None:

        self.constraints[key] = value

    # -------------------------------------------------------------------------

    def get_constraint(
        self,
        key: str,
        default: Any = None,
    ) -> Any:

        return self.constraints.get(key, default)

    # =========================================================================
    # Metadata
    # =========================================================================

    def update_metadata(
        self,
        **kwargs: Any,
    ) -> None:

        self.metadata.update(kwargs)

    # =========================================================================

    def clear(self) -> None:
        """
        Reset runtime information while preserving identity.
        """

        self.task_id = None
        self.observation = None
        self.objective = None

        self.reasoning = None
        self.planning = None
        self.execution = None
        self.reflection = None
        self.learning = None

        self.memory = None
        self.knowledge = None
        self.knowledge_gateway = None

        self.active_agents.clear()
        self.completed_agents.clear()
        self.failed_agents.clear()

        self.environment.clear()
        self.constraints.clear()
        self.metadata.clear()

    # =========================================================================

    def __repr__(self) -> str:

        return (
            "OrchestrationContext("
            f"session='{self.session_id}', "
            f"active_agents={len(self.active_agents)}, "
            f"completed_agents={len(self.completed_agents)}, "
            f"failed_agents={len(self.failed_agents)})"
        )