"""Tests for deterministic task decomposition and DAG validation."""

import unittest

from ENGINEERING.AGENTS.ORCHESTRATION.task_decomposer import (
    TaskDecomposer,
    TaskDecompositionError,
    TaskSpec,
)
from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_scheduler import ExecutionMode


class TaskDecomposerTests(unittest.TestCase):
    def setUp(self):
        self.decomposer = TaskDecomposer()

    def test_orders_dependencies_before_dependents(self):
        plan = self.decomposer.decompose([
            TaskSpec("publish", "Publish result", dependencies=("review",)),
            TaskSpec("review", "Review result", dependencies=("research",)),
            TaskSpec("research", "Research topic"),
        ])
        self.assertEqual(
            plan.ordered_task_ids, ("research", "review", "publish")
        )

    def test_priority_breaks_ties_deterministically(self):
        plan = self.decomposer.decompose([
            TaskSpec("low", "Low priority", priority=1),
            TaskSpec("high", "High priority", priority=10),
            TaskSpec("alpha", "Alpha priority", priority=1),
        ])
        self.assertEqual(plan.ordered_task_ids, ("high", "alpha", "low"))

    def test_rejects_duplicate_task_ids(self):
        with self.assertRaises(TaskDecompositionError):
            self.decomposer.decompose([
                TaskSpec("same", "First"),
                TaskSpec("same", "Second"),
            ])

    def test_rejects_unknown_dependencies(self):
        with self.assertRaises(TaskDecompositionError):
            self.decomposer.decompose([
                TaskSpec("task", "Task", dependencies=("missing",)),
            ])

    def test_rejects_cycles(self):
        with self.assertRaises(TaskDecompositionError):
            self.decomposer.decompose([
                TaskSpec("a", "A", dependencies=("b",)),
                TaskSpec("b", "B", dependencies=("a",)),
            ])

    def test_rejects_self_dependency(self):
        with self.assertRaises(ValueError):
            TaskSpec("a", "A", dependencies=("a",))

    def test_schedule_preserves_dependencies(self):
        plan = self.decomposer.decompose([
            TaskSpec("first", "First"),
            TaskSpec("second", "Second", dependencies=("first",)),
        ])
        schedule = plan.to_schedule()
        self.assertEqual(schedule.mode, ExecutionMode.DEPENDENCY)
        self.assertEqual(schedule.tasks[1].dependencies, ["first"])


if __name__ == "__main__":
    unittest.main()
