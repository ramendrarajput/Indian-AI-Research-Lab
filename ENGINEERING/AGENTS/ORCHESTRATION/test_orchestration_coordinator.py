"""Tests for task-ID-aware dependency execution in the coordinator."""

import unittest

from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_context import OrchestrationContext
from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_coordinator import OrchestrationCoordinator
from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_registry import OrchestrationRegistry
from ENGINEERING.CORE.IMPLEMENTATION.runtime_context import RuntimeContext
from ENGINEERING.CORE.EVENTBUS.event_bus import EventBus
from ENGINEERING.CORE.EVENTBUS.event_type import EventType
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import PolicyRule, Principal, SecurityManager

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
        self.coordinator = OrchestrationCoordinator(execution_authorizer=lambda **_kwargs: True)
        self.context = OrchestrationContext()

    def test_each_task_receives_isolated_context_snapshot(self):
        class MutatingAgent:
            def run(self, task_context):
                self_context = task_context
                self_context.metadata['private'] = {'changed': True}
                self_context.environment['task_value'] = 'isolated'
                self_context.observation = {'agent': 'private'}
                return task_context.task_id

        registry = OrchestrationRegistry()
        registry.register('mutator', MutatingAgent())
        self.context.metadata['shared'] = {'value': 'original'}
        self.context.environment['base'] = 'preserved'
        self.context.observation = {'source': 'caller'}
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [ScheduledTask('mutator', task_id='isolated-task')],
        )
        result = self.coordinator.execute(
            schedule=schedule, registry=registry, context=self.context
        )
        self.assertTrue(result.success)
        self.assertEqual(result.results[0].output, 'isolated-task')
        self.assertEqual(self.context.metadata['shared'], {'value': 'original'})
        self.assertNotIn('private', self.context.metadata)
        self.assertEqual(self.context.environment, {'base': 'preserved'})
        self.assertEqual(self.context.observation, {'source': 'caller'})

    def test_uncloneable_task_state_fails_closed_without_running_agent(self):
        class Uncopyable:
            def __deepcopy__(self, memo):
                raise RuntimeError('copy prohibited')

        self.context.metadata['unsafe'] = Uncopyable()
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [ScheduledTask('worker', task_id='unsafe-context')],
        )
        result = self.coordinator.execute(
            schedule=schedule, registry=self.registry, context=self.context
        )
        self.assertFalse(result.success)
        self.assertEqual(self.calls, [])
        self.assertIn('Task context isolation failed', result.results[0].error)
    def test_task_context_fork_preserves_session_but_not_mutable_state(self):
        self.context.metadata['nested'] = {'items': [1, 2]}
        fork = self.context.fork_for_task('forked-task')
        self.assertEqual(fork.session_id, self.context.session_id)
        self.assertEqual(fork.orchestration_id, self.context.orchestration_id)
        self.assertEqual(fork.task_id, 'forked-task')
        fork.metadata['nested']['items'].append(3)
        self.assertEqual(self.context.metadata['nested']['items'], [1, 2])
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

    def test_direct_coordinator_execution_without_authorizer_fails_closed(self):
        coordinator = OrchestrationCoordinator()
        schedule = ExecutionSchedule(ExecutionMode.DEPENDENCY, [ScheduledTask('worker', task_id='unauthorized')])
        result = coordinator.execute(schedule=schedule, registry=self.registry, context=self.context)
        self.assertFalse(result.success)
        self.assertEqual(self.calls, [])
        self.assertIn('SAEL authorizer', result.results[0].error)

    def test_runtime_sael_denial_blocks_coordinator_agent_run(self):
        principal = Principal('agent:coordinator', frozenset(), authenticated=True)
        manager = SecurityManager(rules=[])
        manager.initialize()
        coordinator = OrchestrationCoordinator.from_runtime_context(RuntimeContext(security_manager=manager), principal=principal, resource='task:protected')
        schedule = ExecutionSchedule(ExecutionMode.DEPENDENCY, [ScheduledTask('worker', task_id='protected-task')])
        result = coordinator.execute(schedule=schedule, registry=self.registry, context=self.context)
        self.assertFalse(result.success)
        self.assertEqual(self.calls, [])
        self.assertFalse(manager.audit_records()[-1].allowed)

    def test_runtime_sael_authorized_coordinator_execution_is_audited(self):
        principal = Principal('agent:coordinator', frozenset({'agent.execute'}), authenticated=True)
        manager = SecurityManager(rules=[PolicyRule('agent:coordinator', 'agent.execute', 'task:allowed/worker/allowed-task')])
        manager.initialize()
        coordinator = OrchestrationCoordinator.from_runtime_context(RuntimeContext(security_manager=manager), principal=principal, resource='task:allowed')
        schedule = ExecutionSchedule(ExecutionMode.DEPENDENCY, [ScheduledTask('worker', task_id='allowed-task')])
        result = coordinator.execute(schedule=schedule, registry=self.registry, context=self.context)
        self.assertTrue(result.success)
        self.assertEqual(self.calls, ['worker'])
        self.assertTrue(manager.audit_records()[-1].allowed)
        self.assertEqual(manager.audit_records()[-1].resource, 'task:allowed/worker/allowed-task')



    def test_runtime_sael_authorizes_each_task_resource_independently(self):
        principal = Principal('agent:coordinator', frozenset({'agent.execute'}), authenticated=True)
        manager = SecurityManager(rules=[
            PolicyRule('agent:coordinator', 'agent.execute', 'scope/worker/approved-task')
        ])
        manager.initialize()
        coordinator = OrchestrationCoordinator.from_runtime_context(
            RuntimeContext(security_manager=manager),
            principal=principal,
            resource='scope',
        )
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [
                ScheduledTask('worker', task_id='approved-task'),
                ScheduledTask('worker', task_id='unapproved-task'),
            ],
        )
        result = coordinator.execute(
            schedule=schedule, registry=self.registry, context=self.context
        )
        self.assertFalse(result.success)
        self.assertEqual(self.calls, ['worker'])
        records = manager.audit_records()
        self.assertEqual(
            [(record.resource, record.allowed) for record in records],
            [
                ('scope/worker/approved-task', True),
                ('scope/worker/unapproved-task', False),
            ],
        )

    def test_task_lifecycle_events_are_published_in_order(self):
        bus = EventBus()
        coordinator = OrchestrationCoordinator(
            execution_authorizer=lambda **_kwargs: True,
            event_bus=bus,
        )
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [ScheduledTask("worker", task_id="event-task")],
        )
        result = coordinator.execute(
            schedule=schedule, registry=self.registry, context=self.context
        )
        self.assertTrue(result.success)
        events = bus.history()
        self.assertEqual(
            [event.event_type for event in events],
            [EventType.TASK_STARTED.value, EventType.TASK_COMPLETED.value],
        )
        self.assertEqual(events[0].payload["task_id"], "event-task")
        self.assertEqual(events[1].payload["agent_name"], "worker")

    def test_failed_agent_publishes_task_failed_event(self):
        bus = EventBus()
        coordinator = OrchestrationCoordinator(
            execution_authorizer=lambda **_kwargs: True,
            event_bus=bus,
        )
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [ScheduledTask("failing", task_id="failed-task")],
        )
        result = coordinator.execute(
            schedule=schedule, registry=self.registry, context=self.context
        )
        self.assertFalse(result.success)
        self.assertEqual(
            [event.event_type for event in bus.history()],
            [EventType.TASK_STARTED.value, EventType.TASK_FAILED.value],
        )
        self.assertEqual(bus.history()[-1].payload["task_id"], "failed-task")

    def test_event_subscriber_failure_does_not_change_task_outcome(self):
        class BrokenSubscriber:
            def handle_event(self, event):
                raise RuntimeError("observer unavailable")

        bus = EventBus()
        bus.subscribe(EventType.TASK_STARTED.value, BrokenSubscriber())
        coordinator = OrchestrationCoordinator(
            execution_authorizer=lambda **_kwargs: True,
            event_bus=bus,
        )
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [ScheduledTask("worker", task_id="observer-failure-task")],
        )
        result = coordinator.execute(
            schedule=schedule, registry=self.registry, context=self.context
        )
        self.assertTrue(result.success)
        self.assertEqual(self.calls, ["worker"])
        self.assertTrue(coordinator.event_delivery_errors)
        self.assertEqual(
            [event.event_type for event in bus.history()],
            [EventType.TASK_STARTED.value, EventType.TASK_COMPLETED.value],
        )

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
