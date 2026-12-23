"""Tests for capability-safe routing of decomposed tasks."""

import unittest

from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_registry import OrchestrationRegistry
from ENGINEERING.AGENTS.ORCHESTRATION.task_decomposer import TaskDecomposer, TaskSpec
from ENGINEERING.AGENTS.ORCHESTRATION.task_routing_planner import (
    TaskRoutingError,
    TaskRoutingPlanner,
)


class Agent:
    def __init__(self, name, capabilities):
        self.implementation_name = name
        self.capability_names = tuple(capabilities)


class TaskRoutingPlannerTests(unittest.TestCase):
    def setUp(self):
        self.registry = OrchestrationRegistry()
        self.registry.register("researcher", Agent("researcher", {"research", "summarize"}))
        self.registry.register("coder", Agent("coder", {"code", "test"}))
        self.planner = TaskRoutingPlanner()
        self.decomposer = TaskDecomposer()

    def test_routes_tasks_to_agents_with_all_required_capabilities(self):
        plan = self.decomposer.decompose([
            TaskSpec("r", "Research", required_capabilities=("research",)),
            TaskSpec("c", "Implement", required_capabilities=("code", "test"), dependencies=("r",)),
        ])
        routed = self.planner.route(plan, self.registry)
        mapping = {task.task_id: task.agent_name for task in routed.tasks}
        self.assertEqual(mapping, {"r": "researcher", "c": "coder"})
        self.assertEqual(routed.ordered_task_ids, ("r", "c"))

    def test_rejects_when_no_agent_has_all_capabilities(self):
        plan = self.decomposer.decompose([
            TaskSpec("x", "Do everything", required_capabilities=("research", "code")),
        ])
        with self.assertRaises(TaskRoutingError):
            self.planner.route(plan, self.registry)

    def test_rejects_empty_registry(self):
        plan = self.decomposer.decompose([
            TaskSpec("x", "Research", required_capabilities=("research",)),
        ])
        with self.assertRaises(TaskRoutingError):
            self.planner.route(plan, OrchestrationRegistry())

    def test_rejects_preferred_agent_without_capability(self):
        plan = self.decomposer.decompose([
            TaskSpec("x", "Research", required_capabilities=("research",)),
        ])
        with self.assertRaises(TaskRoutingError):
            self.planner.route(
                plan, self.registry, preferred_agents={"x": "coder"}
            )

    def test_allows_task_without_required_capabilities(self):
        plan = self.decomposer.decompose([TaskSpec("x", "Generic task")])
        routed = self.planner.route(plan, self.registry)
        self.assertEqual(len(routed.tasks), 1)


    def test_routed_capabilities_are_preserved_in_execution_schedule(self):
        plan = self.decomposer.decompose([
            TaskSpec("research-task", "Research", required_capabilities=("research",))
        ])
        routed = self.planner.route(plan, self.registry)
        schedule = routed.to_schedule(plan)
        self.assertEqual(schedule.tasks[0].required_capabilities, ("research",))


if __name__ == "__main__":
    unittest.main()
