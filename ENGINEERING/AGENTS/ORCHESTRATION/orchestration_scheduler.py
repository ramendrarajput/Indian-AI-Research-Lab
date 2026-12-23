"""Dependency-aware scheduler with stable task identity."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Iterable


class ExecutionMode(Enum):
    SEQUENTIAL = auto()
    PARALLEL = auto()
    DEPENDENCY = auto()


@dataclass(slots=True)
class ScheduledTask:
    agent_name: str
    priority: int = 0
    dependencies: list[str] = field(default_factory=list)
    task_id: str | None = None
    requires_approval: bool = False
    max_attempts: int = 1
    idempotent: bool = False
    retry_backoff_seconds: float = 0.5
    required_capabilities: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.required_capabilities, tuple):
            raise TypeError("required_capabilities must be a tuple of canonical names")
        if any(not isinstance(item, str) or not item or item != item.strip()
               for item in self.required_capabilities):
            raise ValueError("required capabilities must be non-empty canonical strings")
        if len(set(self.required_capabilities)) != len(self.required_capabilities):
            raise ValueError("required capabilities must be unique")


@dataclass(slots=True)
class ExecutionSchedule:
    mode: ExecutionMode
    tasks: list[ScheduledTask]


class OrchestrationScheduler:
    """Build and validate schedules; dependencies reference task IDs."""

    def sequential(self, agents: Iterable[str]) -> ExecutionSchedule:
        return ExecutionSchedule(
            ExecutionMode.SEQUENTIAL,
            [
                ScheduledTask(agent_name=name, priority=index, task_id=f"task-{index}")
                for index, name in enumerate(agents)
            ],
        )

    def parallel(self, agents: Iterable[str]) -> ExecutionSchedule:
        return ExecutionSchedule(
            ExecutionMode.PARALLEL,
            [
                ScheduledTask(agent_name=name, task_id=f"task-{index}")
                for index, name in enumerate(agents)
            ],
        )

    def dependency(self, tasks: Iterable[ScheduledTask]) -> ExecutionSchedule:
        return ExecutionSchedule(ExecutionMode.DEPENDENCY, list(tasks))

    def sort_by_priority(self, schedule: ExecutionSchedule) -> ExecutionSchedule:
        schedule.tasks.sort(key=lambda task: (-task.priority, task.task_id or task.agent_name))
        return schedule

    def validate(self, schedule: ExecutionSchedule) -> bool:
        ids = [task.task_id or task.agent_name for task in schedule.tasks]
        if len(ids) != len(set(ids)):
            return False
        known = set(ids)
        for task in schedule.tasks:
            if task.max_attempts < 1 or task.max_attempts > 5:
                return False
            if task.max_attempts > 1 and not task.idempotent:
                return False
            if task.retry_backoff_seconds < 0 or task.retry_backoff_seconds > 10:
                return False
            if any(dep not in known for dep in task.dependencies):
                return False
            if (task.task_id or task.agent_name) in task.dependencies:
                return False
        # Validate acyclicity with Kahn's algorithm.
        remaining = {
            task.task_id or task.agent_name: set(task.dependencies)
            for task in schedule.tasks
        }
        completed: set[str] = set()
        while remaining:
            ready = {task_id for task_id, deps in remaining.items() if deps <= completed}
            if not ready:
                return False
            completed.update(ready)
            for task_id in ready:
                remaining.pop(task_id)
        return True

    def __repr__(self) -> str:
        return "OrchestrationScheduler()"
