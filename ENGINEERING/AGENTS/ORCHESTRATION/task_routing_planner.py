"""Capability-safe routing of a validated task plan to registered agents."""

from __future__ import annotations

from dataclasses import dataclass

from .orchestration_registry import OrchestrationRegistry
from .orchestration_router import OrchestrationRouter, RoutingRequest
from .orchestration_scheduler import (
    ExecutionMode,
    ExecutionSchedule,
    ScheduledTask,
)
from .task_decomposer import TaskPlan


class TaskRoutingError(ValueError):
    """Raised when a task cannot be routed unambiguously."""


@dataclass(frozen=True, slots=True)
class RoutedTask:
    task_id: str
    agent_name: str
    required_capabilities: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RoutedPlan:
    tasks: tuple[RoutedTask, ...]
    ordered_task_ids: tuple[str, ...]

    def to_schedule(self, plan: TaskPlan) -> ExecutionSchedule:
        task_specs = {task.task_id: task for task in plan.tasks}
        routed = {task.task_id: task for task in self.tasks}
        scheduled = [
            ScheduledTask(
                agent_name=routed[task_id].agent_name,
                priority=task_specs[task_id].priority,
                dependencies=list(task_specs[task_id].dependencies),
                task_id=task_id,
                required_capabilities=routed[task_id].required_capabilities,
            )
            for task_id in self.ordered_task_ids
        ]
        return ExecutionSchedule(mode=ExecutionMode.DEPENDENCY, tasks=scheduled)


class TaskRoutingPlanner:
    """Route every task only to an agent satisfying all required capabilities."""

    def __init__(self, router: OrchestrationRouter | None = None) -> None:
        self.router = router or OrchestrationRouter()

    def route(
        self,
        plan: TaskPlan,
        registry: OrchestrationRegistry,
        *,
        observation: object = None,
        preferred_agents: dict[str, str] | None = None,
    ) -> RoutedPlan:
        registered = tuple(registry)
        agents = tuple(agent for _, agent in registered)
        if not agents and plan.tasks:
            raise TaskRoutingError("No agents are registered.")

        routed_tasks: list[RoutedTask] = []
        for task in plan.tasks:
            required = set(task.required_capabilities)
            candidates = [
                agent for agent in agents
                if required.issubset(set(getattr(agent, "capability_names", ())))
            ]
            if not candidates:
                raise TaskRoutingError(
                    f"No agent satisfies all capabilities for task '{task.task_id}'."
                )

            preferred = (preferred_agents or {}).get(task.task_id)
            if preferred is not None:
                preferred_candidates = [
                    agent for agent in candidates
                    if getattr(agent, "implementation_name", None) == preferred
                ]
                if not preferred_candidates:
                    raise TaskRoutingError(
                        f"Preferred agent '{preferred}' cannot satisfy task '{task.task_id}'."
                    )
                candidates = preferred_candidates

            request = RoutingRequest(
                objective=task.description,
                observation=observation,
                required_capabilities=task.required_capabilities,
                preferred_agent=preferred,
            )
            selected = self.router.route(request, candidates)
            if selected is None:
                raise TaskRoutingError(
                    f"Router returned no agent for task '{task.task_id}'."
                )

            registry_name = next(
                name for name, agent in registered if agent is selected
            )
            routed_tasks.append(
                RoutedTask(
                    task_id=task.task_id,
                    agent_name=registry_name,
                    required_capabilities=task.required_capabilities,
                )
            )

        return RoutedPlan(
            tasks=tuple(routed_tasks),
            ordered_task_ids=plan.ordered_task_ids,
        )
