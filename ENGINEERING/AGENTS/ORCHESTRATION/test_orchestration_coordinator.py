"""Tests for task-ID-aware dependency execution in the coordinator."""

import unittest

from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_context import OrchestrationContext
from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_coordinator import OrchestrationCoordinator
from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_registry import OrchestrationRegistry
from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_scheduler import (
    ExecutionMode,
    ExecutionSchedule,
    ScheduledTask,
)
from ENGINEERING.AGENTS.ORCHESTRATION.task_decomposer import TaskDecomposer, TaskSpec


class RecordingAgent:
    def __init__(self, name, calls, *, fail=False):
        self.name = name
        self.calls = calls
        self.fail = fail

    def run(self, context):
        self.calls.append(self.name)
        if self.fail:
            raise RuntimeError(f"{self.name} failed")
        return self.name


class CoordinatorDependencyTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.registry = OrchestrationRegistry()
        self.registry.register("worker", RecordingAgent("worker", self.calls))
        self.registry.register("failing", RecordingAgent("failing", self.calls, fail=True))
        self.coordinator = OrchestrationCoordinator()
        self.context = OrchestrationContext()

    def test_task_plan_schedule_preserves_task_ids(self):
        plan = TaskDecomposer().decompose([
            TaskSpec("draft", "Draft"),
            TaskSpec("review", "Review", dependencies=("draft",)),
        ])
        schedule = plan.to_schedule()
        self.assertEqual([task.task_id for task in schedule.tasks], ["draft", "review"])
        self.assertEqual(schedule.tasks[1].dependencies, ["draft"])

    def test_dependency_execution_obeys_task_ids_even_when_input_is_reversed(self):
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [
                ScheduledTask("worker", task_id="second", dependencies=["first"]),
                ScheduledTask("worker", task_id="first"),
            ],
        )
        result = self.coordinator.execute(
            schedule=schedule, registry=self.registry, context=self.context
        )
        self.assertTrue(result.success)
        self.assertEqual(self.calls, ["worker", "worker"])
        self.assertEqual([item.task_id for item in result.results], ["first", "second"])
        self.assertEqual(
            self.coordinator.merge_results(result),
            {"first": "worker", "second": "worker"},
        )

    def test_failed_dependency_skips_dependent_task(self):
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [
                ScheduledTask("worker", task_id="blocked", dependencies=["bad"]),
                ScheduledTask("failing", task_id="bad"),
            ],
        )
        result = self.coordinator.execute(
            schedule=schedule, registry=self.registry, context=self.context
        )
        self.assertFalse(result.success)
        self.assertEqual(self.calls, ["failing"])
        blocked = next(item for item in result.results if item.task_id == "blocked")
        self.assertTrue(blocked.skipped)
        self.assertIn("bad", blocked.error)

    def test_invalid_dependency_graph_is_rejected_before_execution(self):
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [
                ScheduledTask("worker", task_id="a", dependencies=["b"]),
                ScheduledTask("worker", task_id="b", dependencies=["a"]),
            ],
        )
        result = self.coordinator.execute(
            schedule=schedule, registry=self.registry, context=self.context
        )
        self.assertFalse(result.success)
        self.assertEqual(self.calls, [])
        self.assertIn("Invalid schedule", result.metadata["error"])

    def test_missing_agent_fails_task_and_blocks_dependents(self):
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [
                ScheduledTask("missing", task_id="missing-task"),
                ScheduledTask("worker", task_id="child", dependencies=["missing-task"]),
            ],
        )
        result = self.coordinator.execute(
            schedule=schedule, registry=self.registry, context=self.context
        )
        self.assertFalse(result.success)
        self.assertEqual(self.calls, [])
        child = next(item for item in result.results if item.task_id == "child")
        self.assertTrue(child.skipped)


if __name__ == "__main__":
    unittest.main()
