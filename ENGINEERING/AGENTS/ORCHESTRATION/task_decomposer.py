"""Deterministic task decomposition and dependency validation.

This module converts explicit task specifications into a validated DAG.
It does not call models, select tools, authorize actions, or execute tasks.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from .orchestration_scheduler import (
    ExecutionMode,
    ExecutionSchedule,
    ScheduledTask,
)


@dataclass(frozen=True, slots=True)
class TaskSpec:
    """A single planned unit of work."""

    task_id: str
    description: str
    required_capabilities: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()
    priority: int = 0

    def __post_init__(self) -> None:
        if not self.task_id or not self.task_id.strip():
            raise ValueError("task_id must be a non-empty string.")
        if not self.description or not self.description.strip():
            raise ValueError("description must be a non-empty string.")
        if self.task_id in self.dependencies:
            raise ValueError("A task cannot depend on itself.")
        if len(set(self.dependencies)) != len(self.dependencies):
            raise ValueError(f"Duplicate dependencies in task '{self.task_id}'.")


@dataclass(frozen=True, slots=True)
class TaskPlan:
    """Validated task graph and its deterministic execution order."""

    tasks: tuple[TaskSpec, ...]
    ordered_task_ids: tuple[str, ...]

    def to_schedule(self) -> ExecutionSchedule:
        """Convert the plan to a dependency-mode schedule."""
        by_id = {task.task_id: task for task in self.tasks}
        scheduled = [
            ScheduledTask(
                agent_name=task_id,
                priority=by_id[task_id].priority,
                dependencies=list(by_id[task_id].dependencies),
                task_id=task_id,
                required_capabilities=by_id[task_id].required_capabilities,
            )
            for task_id in self.ordered_task_ids
        ]
        return ExecutionSchedule(mode=ExecutionMode.DEPENDENCY, tasks=scheduled)


class TaskDecompositionError(ValueError):
    """Raised when a task graph is incomplete or cyclic."""


class TaskDecomposer:
    """Validate and topologically order explicitly supplied task specifications."""

    def decompose(self, tasks: Iterable[TaskSpec]) -> TaskPlan:
        task_list = tuple(tasks)
        by_id: dict[str, TaskSpec] = {}

        for task in task_list:
            if task.task_id in by_id:
                raise TaskDecompositionError(
                    f"Duplicate task identifier: '{task.task_id}'."
                )
            by_id[task.task_id] = task

        for task in task_list:
            missing = sorted(set(task.dependencies) - by_id.keys())
            if missing:
                raise TaskDecompositionError(
                    f"Task '{task.task_id}' has unknown dependencies: {', '.join(missing)}."
                )

        # Kahn's algorithm; stable tie-breaking makes plans reproducible.
        remaining = {
            task_id: set(task.dependencies)
            for task_id, task in by_id.items()
        }
        ordered: list[str] = []

        while remaining:
            ready = [
                task_id for task_id, deps in remaining.items()
                if not deps
            ]
            if not ready:
                cycle_nodes = ", ".join(sorted(remaining))
                raise TaskDecompositionError(
                    f"Circular task dependency detected among: {cycle_nodes}."
                )

            ready.sort(key=lambda task_id: (-by_id[task_id].priority, task_id))
            for task_id in ready:
                ordered.append(task_id)
                remaining.pop(task_id)
            completed = set(ordered)
            for deps in remaining.values():
                deps.difference_update(completed)

        return TaskPlan(tasks=task_list, ordered_task_ids=tuple(ordered))
