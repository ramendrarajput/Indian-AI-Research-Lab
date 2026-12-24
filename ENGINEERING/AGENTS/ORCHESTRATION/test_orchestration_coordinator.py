"""Tests for task-ID-aware dependency execution in the coordinator."""

import unittest

from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_context import OrchestrationContext
from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_coordinator import OrchestrationCoordinator
from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_registry import OrchestrationRegistry
from ENGINEERING.CORE.IMPLEMENTATION.runtime_context import RuntimeContext
from ENGINEERING.CORE.EVENTBUS.event_bus import EventBus
from ENGINEERING.CORE.EVENTBUS.event_type import EventType
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import AuthorizationRequest, PolicyRule, Principal, SecurityManager

from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_scheduler import (
    ExecutionMode,
    ExecutionSchedule,
    ScheduledTask,
)
from ENGINEERING.AGENTS.ORCHESTRATION.task_decomposer import TaskDecomposer, TaskSpec
from ENGINEERING.AGENTS.ORCHESTRATION.task_state_store import SQLiteTaskStateStore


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


class AlwaysActiveSessionRegistry:
    def assert_active(self, *, session_id, principal_id):
        if not session_id or not principal_id:
            raise PermissionError("session identity missing")


class CoordinatorDependencyTests(unittest.TestCase):
    def runtime_with_principal(self, manager, principal, registry=None):
        runtime = RuntimeContext(
            security_manager=manager,
            session_registry=registry or AlwaysActiveSessionRegistry(),
        )
        runtime.authenticated_principal = principal
        return runtime

    def setUp(self):
        self.calls = []
        self.registry = OrchestrationRegistry()
        self.registry.register("worker", RecordingAgent("worker", self.calls))
        self.registry.register("failing", RecordingAgent("failing", self.calls, fail=True))
        self.coordinator = OrchestrationCoordinator(execution_authorizer=lambda **_kwargs: True)
        self.context = OrchestrationContext()

    def test_message_envelope_parser_round_trips_valid_message(self):
        from ENGINEERING.AGENTS.ORCHESTRATION.agent_message_envelope import AgentMessageEnvelope
        original = AgentMessageEnvelope.create(
            orchestration_id="orch-parse", task_id="analysis",
            sender_agent="researcher", recipient_agent="analyst",
            payload={"items": ["a", "b"]}, provenance_task_ids=("research",),
        )
        parsed = AgentMessageEnvelope.from_dict(original.to_dict())
        self.assertEqual(parsed.to_dict(), original.to_dict())

    def test_message_envelope_parser_rejects_unknown_fields_and_versions(self):
        from ENGINEERING.AGENTS.ORCHESTRATION.agent_message_envelope import AgentMessageEnvelope
        message = AgentMessageEnvelope.create(
            orchestration_id="orch-parse", task_id="analysis",
            sender_agent="researcher", recipient_agent="analyst", payload={"ok": True},
        ).to_dict()
        extra = dict(message)
        extra["untrusted_extra"] = "ignored?"
        with self.assertRaises(ValueError):
            AgentMessageEnvelope.from_dict(extra)
        future = dict(message)
        future["schema_version"] = 2
        with self.assertRaises(ValueError):
            AgentMessageEnvelope.from_dict(future)

    def test_message_envelope_parser_rejects_invalid_identity_timestamp_and_payload(self):
        from ENGINEERING.AGENTS.ORCHESTRATION.agent_message_envelope import AgentMessageEnvelope
        message = AgentMessageEnvelope.create(
            orchestration_id="orch-parse", task_id="analysis",
            sender_agent="researcher", recipient_agent="analyst", payload={"ok": True},
        ).to_dict()
        for field, value in (
            ("message_id", "not-a-uuid"),
            ("sender_agent", " researcher"),
            ("created_at", "2026-12-24T10:00:00"),
            ("payload", {"bad": float("nan")}),
        ):
            invalid = dict(message)
            invalid[field] = value
            with self.subTest(field=field), self.assertRaises((ValueError, TypeError)):
                AgentMessageEnvelope.from_dict(invalid)

    def test_dependency_message_envelope_tracks_sender_recipient_and_provenance(self):
        from ENGINEERING.AGENTS.ORCHESTRATION.agent_message_envelope import AgentMessageEnvelope
        envelope = AgentMessageEnvelope.create(
            orchestration_id="orch-1",
            task_id="synthesis",
            sender_agent="researcher",
            recipient_agent="analyst",
            payload={"facts": ["source-a"]},
            provenance_task_ids=("research",),
        )
        message = envelope.to_dict()
        self.assertEqual(message["sender_agent"], "researcher")
        self.assertEqual(message["recipient_agent"], "analyst")
        self.assertEqual(message["provenance_task_ids"], ["research"])
        self.assertEqual(message["payload"], {"facts": ["source-a"]})
        message["payload"]["facts"].append("tampered")
        self.assertEqual(envelope.to_dict()["payload"], {"facts": ["source-a"]})

    def test_coordinator_delivers_dependency_message_envelope_to_recipient(self):
        observed = {}
        class Producer:
            def run(self, context):
                return {"finding": "verified-source"}
        class Consumer:
            def run(self, context):
                observed.update(context.metadata["dependency_messages"][0])
                return "received"
        registry = OrchestrationRegistry()
        registry.register("researcher", Producer())
        registry.register("analyst", Consumer())
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [
                ScheduledTask("researcher", task_id="research"),
                ScheduledTask("analyst", task_id="analysis", dependencies=["research"]),
            ],
        )
        result = self.coordinator.execute(schedule=schedule, registry=registry, context=self.context)
        self.assertTrue(result.success)
        self.assertEqual(observed["sender_agent"], "researcher")
        self.assertEqual(observed["recipient_agent"], "analyst")
        self.assertEqual(observed["task_id"], "analysis")
        self.assertEqual(observed["provenance_task_ids"], ["research"])
        self.assertEqual(observed["payload"], {"finding": "verified-source"})

    def test_dependency_messages_are_isolated_between_retry_attempts(self):
        observed = []
        class Producer:
            def run(self, context):
                return {"facts": ["original"]}
        class Consumer:
            calls = 0
            def run(self, context):
                self.calls += 1
                message = context.metadata["dependency_messages"][0]
                message["payload"]["facts"].append(f"attempt-{self.calls}")
                observed.append(list(message["payload"]["facts"]))
                if self.calls == 1:
                    raise RuntimeError("transient failure after mutation")
                return "recovered"
        registry = OrchestrationRegistry()
        registry.register("producer", Producer())
        registry.register("consumer", Consumer())
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [
                ScheduledTask("producer", task_id="research"),
                ScheduledTask(
                    "consumer", task_id="analysis", dependencies=["research"],
                    max_attempts=2, idempotent=True,
                ),
            ],
        )
        result = self.coordinator.execute(
            schedule=schedule, registry=registry, context=self.context
        )
        self.assertTrue(result.success)
        self.assertEqual(observed[0], ["original", "attempt-1"])
        self.assertEqual(observed[1], ["original", "attempt-2"])

    def test_dependency_outputs_are_available_to_downstream_agent(self):
        observed = {}
        class Producer:
            def run(self, context):
                return {"facts": ["alpha", "beta"]}
        class Consumer:
            def run(self, context):
                observed.update(context.metadata["dependency_outputs"])
                return "consumed"
        registry = OrchestrationRegistry()
        registry.register("producer", Producer())
        registry.register("consumer", Consumer())
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [
                ScheduledTask("producer", task_id="research"),
                ScheduledTask("consumer", task_id="synthesis", dependencies=["research"]),
            ],
        )
        result = self.coordinator.execute(
            schedule=schedule, registry=registry, context=self.context
        )
        self.assertTrue(result.success)
        self.assertEqual(observed["research"], {"facts": ["alpha", "beta"]})

    def test_downstream_mutation_cannot_change_producer_output_or_sibling_handoff(self):
        producer_output = {"items": ["original"]}
        observed = []
        class Producer:
            def run(self, context):
                return producer_output
        class MutatingConsumer:
            def run(self, context):
                dependency = context.metadata["dependency_outputs"]["research"]
                dependency["items"].append("consumer-change")
                observed.append(list(dependency["items"]))
                return "mutated-copy"
        class ObservingConsumer:
            def run(self, context):
                observed.append(list(context.metadata["dependency_outputs"]["research"]["items"]))
                return "observed"
        registry = OrchestrationRegistry()
        registry.register("producer", Producer())
        registry.register("mutator", MutatingConsumer())
        registry.register("observer", ObservingConsumer())
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [
                ScheduledTask("producer", task_id="research"),
                ScheduledTask("mutator", task_id="mutator", dependencies=["research"]),
                ScheduledTask("observer", task_id="observer", dependencies=["research"]),
            ],
        )
        result = self.coordinator.execute(
            schedule=schedule, registry=registry, context=self.context
        )
        self.assertTrue(result.success)
        self.assertEqual(producer_output, {"items": ["original"]})
        self.assertIn(["original"], observed)

    def test_failed_dependency_output_is_not_passed_to_downstream_agent(self):
        observed = {}
        class Producer:
            def run(self, context):
                raise RuntimeError("producer failed")
        class Consumer:
            def run(self, context):
                observed.update(context.metadata.get("dependency_outputs", {}))
                return "should-not-run"
        registry = OrchestrationRegistry()
        registry.register("producer", Producer())
        registry.register("consumer", Consumer())
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [
                ScheduledTask("producer", task_id="research"),
                ScheduledTask("consumer", task_id="synthesis", dependencies=["research"]),
            ],
        )
        result = self.coordinator.execute(
            schedule=schedule, registry=registry, context=self.context
        )
        self.assertFalse(result.success)
        self.assertEqual(observed, {})
        self.assertTrue(result.results[1].skipped)

    def test_completed_task_id_cannot_be_reused_for_second_execution(self):
        store = SQLiteTaskStateStore(":memory:")
        calls = []
        class CountingAgent:
            def run(self, task_context):
                calls.append(task_context.task_id)
                return "completed"
        registry = OrchestrationRegistry()
        registry.register("worker", CountingAgent())
        coordinator = OrchestrationCoordinator(
            execution_authorizer=lambda **_kwargs: True,
            task_state_store=store,
        )
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [ScheduledTask("worker", task_id="immutable-task", idempotent=True)],
        )
        first = coordinator.execute(
            schedule=schedule, registry=registry, context=OrchestrationContext()
        )
        second = coordinator.execute(
            schedule=schedule, registry=registry, context=OrchestrationContext()
        )
        self.assertTrue(first.success)
        self.assertFalse(second.success)
        self.assertEqual(second.metadata["duplicate_task_id"], "immutable-task")
        self.assertEqual(calls, ["immutable-task"])
        self.assertEqual(store.get("immutable-task")["state"], "SUCCEEDED")

    def test_concurrent_or_stale_claim_cannot_reexecute_task(self):
        store = SQLiteTaskStateStore(":memory:")
        self.assertIsNone(store.create_pending_batch([("claim-guard", "claim-guard")]))
        self.assertTrue(store.claim_pending(task_id="claim-guard", idempotency_key="claim-guard"))
        self.assertFalse(store.claim_pending(task_id="claim-guard", idempotency_key="claim-guard"))
        self.assertEqual(store.get("claim-guard")["attempts"], 1)

    def test_success_journal_failure_does_not_retry_completed_side_effect(self):
        class FailingSuccessStore:
            def __init__(self):
                self.states = []
                self.pending = set()
            def create_pending_batch(self, tasks, *, orchestration_session_id=None, principal_id=None):
                for task_id, _key in tasks:
                    if task_id in self.pending:
                        return task_id
                self.pending.update(task_id for task_id, _key in tasks)
                return None
            def claim_pending(self, *, task_id, idempotency_key=None, orchestration_session_id=None, principal_id=None):
                if task_id not in self.pending:
                    return False
                self.pending.remove(task_id)
                return True
            def append_event(self, **_event):
                return None
            def record(self, **record):
                self.states.append(record["state"])
                if record["state"] == "SUCCEEDED":
                    raise OSError("disk unavailable")
                return record
        class SideEffectAgent:
            def __init__(self):
                self.calls = 0
            def run(self, task_context):
                self.calls += 1
                return "side-effect-completed"
        agent = SideEffectAgent()
        registry = OrchestrationRegistry()
        registry.register("side-effect", agent)
        store = FailingSuccessStore()
        coordinator = OrchestrationCoordinator(
            execution_authorizer=lambda **_kwargs: True,
            task_state_store=store,
        )
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [ScheduledTask("side-effect", task_id="uncertain", max_attempts=3, idempotent=True)],
        )
        result = coordinator.execute(schedule=schedule, registry=registry, context=self.context)
        self.assertFalse(result.success)
        self.assertEqual(agent.calls, 1)
        self.assertEqual(result.results[0].attempts, 1)
        self.assertIn("SUCCEEDED state could not be persisted", result.results[0].error)

    def test_coordinator_persists_successful_task_lifecycle(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteTaskStateStore(Path(directory) / "tasks.sqlite3")
            coordinator = OrchestrationCoordinator(
                execution_authorizer=lambda **_kwargs: True,
                task_state_store=store,
            )
            schedule = ExecutionSchedule(
                ExecutionMode.DEPENDENCY,
                [ScheduledTask("worker", task_id="persisted-success", idempotent=True)],
            )
            result = coordinator.execute(schedule=schedule, registry=self.registry, context=self.context)
            self.assertTrue(result.success)
            state = store.get("persisted-success")
            self.assertEqual(state["state"], "SUCCEEDED")
            self.assertEqual(state["attempts"], 1)
            self.assertEqual(state["idempotency_key"], "persisted-success")

    def test_coordinator_persists_failed_and_skipped_tasks(self):
        store = SQLiteTaskStateStore(":memory:")
        coordinator = OrchestrationCoordinator(
            execution_authorizer=lambda **_kwargs: True,
            task_state_store=store,
        )
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [
                ScheduledTask("failing", task_id="persisted-failure"),
                ScheduledTask("worker", task_id="persisted-child", dependencies=["persisted-failure"]),
            ],
        )
        result = coordinator.execute(schedule=schedule, registry=self.registry, context=self.context)
        self.assertFalse(result.success)
        self.assertEqual(store.get("persisted-failure")["state"], "FAILED")
        self.assertEqual(store.get("persisted-child")["state"], "SKIPPED")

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

    def test_signed_session_registry_is_required_and_checked_at_execution(self):
        principal = Principal('agent:session-test', frozenset({'agent.execute'}), authenticated=True)
        manager = SecurityManager(rules=[
            PolicyRule('agent:session-test', 'agent.execute', 'session-scope/worker/session-task')
        ])
        manager.initialize()
        runtime = RuntimeContext(security_manager=manager)
        runtime.authenticated_principal = principal
        with self.assertRaisesRegex(RuntimeError, "session registry is required"):
            OrchestrationCoordinator.from_runtime_context(
                runtime, principal=principal, resource='session-scope'
            )

        class RevocableRegistry:
            def __init__(self):
                self.active = True
                self.checks = 0
            def assert_active(self, *, session_id, principal_id):
                self.checks += 1
                if not self.active or not session_id or principal_id != principal.principal_id:
                    raise PermissionError("Runtime session revoked or mismatched")

        lease_registry = RevocableRegistry()
        runtime.session_registry = lease_registry
        coordinator = OrchestrationCoordinator.from_runtime_context(
            runtime, principal=principal, resource='session-scope'
        )
        lease_registry.active = False
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [ScheduledTask('worker', task_id='session-task')],
        )
        result = coordinator.execute(
            schedule=schedule, registry=self.registry, context=OrchestrationContext()
        )
        self.assertFalse(result.success)
        self.assertEqual(self.calls, [])
        self.assertGreaterEqual(lease_registry.checks, 2)

    def test_session_revocation_during_agent_run_blocks_completion_at_checkpoint(self):
        principal = Principal('agent:session-midrun', frozenset({'agent.execute'}), authenticated=True)
        resource = 'session-midrun/worker/task-midrun'
        manager = SecurityManager(rules=[
            PolicyRule('agent:session-midrun', 'agent.execute', resource)
        ])
        manager.initialize()

        class RevocableRegistry:
            def __init__(self):
                self.active = True
            def assert_active(self, *, session_id, principal_id):
                if not self.active or principal_id != principal.principal_id:
                    raise PermissionError("Runtime session revoked")

        lease_registry = RevocableRegistry()
        runtime = RuntimeContext(security_manager=manager, session_registry=lease_registry)
        runtime.authenticated_principal = principal
        coordinator = OrchestrationCoordinator.from_runtime_context(
            runtime, principal=principal, resource='session-midrun'
        )

        class RevokingAgent:
            def run(self, task_context):
                lease_registry.active = False
                task_context.raise_if_cancelled()
                return 'must-not-complete'

        registry = OrchestrationRegistry()
        registry.register('worker', RevokingAgent())
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [ScheduledTask('worker', task_id='task-midrun')],
        )
        result = coordinator.execute(
            schedule=schedule, registry=registry, context=OrchestrationContext()
        )
        self.assertFalse(result.success)
        self.assertFalse(result.results[0].success)
        self.assertIn('checkpoint', (result.results[0].error or '').lower())
        self.assertEqual(result.results[0].output, None)

    def test_session_revocation_after_failed_attempt_suppresses_retry(self):
        principal = Principal(
            'agent:retry-revocation',
            frozenset({'agent.execute'}),
            authenticated=True,
        )
        resource = 'retry-scope/worker/retry-task'
        manager = SecurityManager(rules=[
            PolicyRule('agent:retry-revocation', 'agent.execute', resource)
        ])
        manager.initialize()

        class RevocableRegistry:
            def __init__(self):
                self.active = True
                self.checks = 0

            def assert_active(self, *, session_id, principal_id):
                self.checks += 1
                if not self.active or principal_id != principal.principal_id:
                    raise PermissionError('Runtime session revoked')

        lease_registry = RevocableRegistry()
        runtime = RuntimeContext(
            security_manager=manager,
            session_registry=lease_registry,
        )
        runtime.authenticated_principal = principal
        coordinator = OrchestrationCoordinator.from_runtime_context(
            runtime,
            principal=principal,
            resource='retry-scope',
        )

        class RevokingFailingAgent:
            def __init__(self):
                self.calls = 0

            def run(self, task_context):
                self.calls += 1
                lease_registry.active = False
                raise RuntimeError('transient provider failure')

        agent = RevokingFailingAgent()
        registry = OrchestrationRegistry()
        registry.register('worker', agent)
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [ScheduledTask(
                'worker',
                task_id='retry-task',
                max_attempts=3,
                idempotent=True,
                retry_backoff_seconds=0,
            )],
        )
        result = coordinator.execute(
            schedule=schedule,
            registry=registry,
            context=OrchestrationContext(),
        )

        self.assertFalse(result.success)
        self.assertEqual(agent.calls, 1)
        self.assertEqual(result.results[0].attempts, 1)
        self.assertTrue(result.results[0].skipped)
        self.assertIn('execution authority checkpoint failed', result.results[0].error.lower())
        self.assertGreaterEqual(lease_registry.checks, 3)

    def test_session_revocation_retry_suppression_persists_one_cancelled_state(self):
        import tempfile
        from pathlib import Path

        principal = Principal(
            'agent:retry-session-persist',
            frozenset({'agent.execute'}),
            authenticated=True,
        )
        resource = 'retry-session/worker/persisted-task'
        manager = SecurityManager(rules=[
            PolicyRule(principal.principal_id, 'agent.execute', resource)
        ])
        manager.initialize()

        class RevocableRegistry:
            def __init__(self):
                self.active = True

            def assert_active(self, *, session_id, principal_id):
                if not self.active or principal_id != principal.principal_id:
                    raise PermissionError('Runtime session revoked')

        session_registry = RevocableRegistry()
        runtime = RuntimeContext(
            security_manager=manager,
            session_registry=session_registry,
        )
        runtime.authenticated_principal = principal

        class RevokingAgent:
            def __init__(self):
                self.calls = 0

            def run(self, task_context):
                self.calls += 1
                session_registry.active = False
                raise RuntimeError('transient failure')

        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteTaskStateStore(Path(directory) / 'session-retry.sqlite3')
            coordinator = OrchestrationCoordinator.from_runtime_context(
                runtime,
                principal=principal,
                resource='retry-session',
                task_state_store=store,
            )
            agent = RevokingAgent()
            registry = OrchestrationRegistry()
            registry.register('worker', agent)
            schedule = ExecutionSchedule(
                ExecutionMode.DEPENDENCY,
                [ScheduledTask(
                    'worker',
                    task_id='persisted-task',
                    max_attempts=3,
                    idempotent=True,
                    retry_backoff_seconds=0,
                )],
            )

            result = coordinator.execute(
                schedule=schedule,
                registry=registry,
                context=OrchestrationContext(),
            )

            self.assertFalse(result.success)
            self.assertTrue(result.results[0].cancelled)
            self.assertEqual(result.results[0].attempts, 1)
            self.assertEqual(agent.calls, 1)
            self.assertEqual(store.get('persisted-task')['state'], 'CANCELLED')
            cancelled_events = [
                event for event in store.list_events('persisted-task')
                if event['event_type'] == 'STATE_CANCELLED'
            ]
            self.assertEqual(len(cancelled_events), 1)

    def test_runtime_sael_denial_blocks_coordinator_agent_run(self):
        principal = Principal('agent:coordinator', frozenset(), authenticated=True)
        manager = SecurityManager(rules=[])
        manager.initialize()
        coordinator = OrchestrationCoordinator.from_runtime_context(self.runtime_with_principal(manager, principal), principal=principal, resource='task:protected')
        schedule = ExecutionSchedule(ExecutionMode.DEPENDENCY, [ScheduledTask('worker', task_id='protected-task')])
        result = coordinator.execute(schedule=schedule, registry=self.registry, context=self.context)
        self.assertFalse(result.success)
        self.assertEqual(self.calls, [])
        self.assertFalse(manager.audit_records()[-1].allowed)

    def test_runtime_sael_authorized_coordinator_execution_is_audited(self):
        principal = Principal('agent:coordinator', frozenset({'agent.execute'}), authenticated=True)
        manager = SecurityManager(rules=[PolicyRule('agent:coordinator', 'agent.execute', 'task:allowed/worker/allowed-task')])
        manager.initialize()
        coordinator = OrchestrationCoordinator.from_runtime_context(self.runtime_with_principal(manager, principal), principal=principal, resource='task:allowed')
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
            self.runtime_with_principal(manager, principal),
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
                ('scope/worker/approved-task', True),
                ('scope/worker/approved-task', True),
                ('scope/worker/unapproved-task', False),
            ],
        )

    def test_coordinator_cancels_in_flight_agent_after_sael_authority_revocation(self):
        principal = Principal('agent:coordinator', frozenset({'agent.execute'}), authenticated=True)
        resource = 'task:protected/worker/revoked-during-run'
        manager = SecurityManager(rules=[
            PolicyRule('agent:coordinator', 'agent.execute', resource)
        ])
        manager.initialize()
        coordinator = OrchestrationCoordinator.from_runtime_context(
            self.runtime_with_principal(manager, principal),
            principal=principal,
            resource='task:protected',
        )

        class RevokingCooperativeAgent:
            def run(self, task_context):
                task_context.raise_if_cancelled()
                manager.revoke_authority(
                    principal_id='agent:coordinator',
                    action='agent.execute',
                    resource=resource,
                    reason='coordinator_mid_execution_test',
                )
                task_context.raise_if_cancelled()
                return 'must-not-complete'

        registry = OrchestrationRegistry()
        registry.register('worker', RevokingCooperativeAgent())
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [ScheduledTask('worker', task_id='revoked-during-run')],
        )
        result = coordinator.execute(
            schedule=schedule, registry=registry, context=OrchestrationContext()
        )
        self.assertFalse(result.success)
        self.assertTrue(result.results[0].skipped)
        self.assertIn('authority', result.results[0].error.lower())
        self.assertEqual(manager.audit_records()[-1].reason, 'authority_revoked')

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

    def test_cancelled_orchestration_skips_all_pending_tasks(self):
        self.context.request_cancellation()
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [
                ScheduledTask('worker', task_id='pending-one'),
                ScheduledTask('worker', task_id='pending-two', dependencies=['pending-one']),
            ],
        )
        bus = EventBus()
        coordinator = OrchestrationCoordinator(
            execution_authorizer=lambda **_kwargs: True, event_bus=bus
        )
        result = coordinator.execute(
            schedule=schedule, registry=self.registry, context=self.context
        )
        self.assertFalse(result.success)
        self.assertEqual(self.calls, [])
        self.assertEqual(result.metadata['skipped'], 2)
        self.assertEqual(
            [item.event_type for item in bus.history()],
            [EventType.TASK_CANCELLED.value, EventType.TASK_CANCELLED.value],
        )

    def test_task_context_forks_share_only_cancellation_signal(self):
        first = self.context.fork_for_task('first')
        second = self.context.fork_for_task('second')
        first.metadata['private'] = True
        self.assertNotIn('private', second.metadata)
        first.request_cancellation()
        self.assertTrue(second.cancellation_requested)
        with self.assertRaises(InterruptedError):
            second.raise_if_cancelled()

    def test_agent_can_cooperatively_cancel_remaining_tasks(self):
        class CancellingAgent:
            def run(self, task_context):
                task_context.request_cancellation()
                return 'cancel requested'

        registry = OrchestrationRegistry()
        registry.register('canceller', CancellingAgent())
        registry.register('worker', RecordingAgent('worker', self.calls))
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [
                ScheduledTask('canceller', task_id='cancel-now'),
                ScheduledTask('worker', task_id='must-not-run', dependencies=['cancel-now']),
            ],
        )
        result = self.coordinator.execute(
            schedule=schedule, registry=registry, context=self.context
        )
        self.assertFalse(result.success)
        self.assertEqual(self.calls, [])
        self.assertTrue(next(item for item in result.results if item.task_id == 'must-not-run').skipped)
    def test_sensitive_task_denied_without_trusted_approval_verifier(self):
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [ScheduledTask('worker', task_id='sensitive', requires_approval=True)],
        )
        result = self.coordinator.execute(
            schedule=schedule, registry=self.registry, context=self.context
        )
        self.assertFalse(result.success)
        self.assertEqual(self.calls, [])
        self.assertIn('no trusted approval verifier', result.results[0].error)

    def test_sensitive_task_requires_explicit_verified_approval(self):
        verified = []
        def verifier(*, agent_name, task_id):
            verified.append((agent_name, task_id))
            return True
        coordinator = OrchestrationCoordinator(
            execution_authorizer=lambda **_kwargs: True,
            approval_verifier=verifier,
        )
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [ScheduledTask('worker', task_id='approved-sensitive', requires_approval=True)],
        )
        result = coordinator.execute(
            schedule=schedule, registry=self.registry, context=self.context
        )
        self.assertTrue(result.success)
        self.assertEqual(verified, [('worker', 'approved-sensitive')])
        self.assertEqual(self.calls, ['worker'])

    def test_sensitive_task_rejects_false_or_failed_approval_verification(self):
        for verifier in (lambda **_kwargs: False, lambda **_kwargs: (_ for _ in ()).throw(RuntimeError('approval service down'))):
            self.calls.clear()
            coordinator = OrchestrationCoordinator(
                execution_authorizer=lambda **_kwargs: True, approval_verifier=verifier
            )
            schedule = ExecutionSchedule(
                ExecutionMode.DEPENDENCY,
                [ScheduledTask('worker', task_id='sensitive-denied', requires_approval=True)],
            )
            result = coordinator.execute(
                schedule=schedule, registry=self.registry, context=self.context
            )
            self.assertFalse(result.success)
            self.assertEqual(self.calls, [])
    def test_idempotent_task_retries_with_stable_key_and_fresh_attempt_context(self):
        class FlakyAgent:
            def __init__(self):
                self.calls = []
            def run(self, context):
                self.calls.append((context.metadata['attempt'], context.metadata['idempotency_key']))
                if context.metadata['attempt'] == 1:
                    raise RuntimeError('transient failure')
                return 'recovered'

        agent = FlakyAgent()
        registry = OrchestrationRegistry()
        registry.register('flaky', agent)
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [ScheduledTask('flaky', task_id='retry-task', max_attempts=3, idempotent=True)],
        )
        result = self.coordinator.execute(schedule=schedule, registry=registry, context=self.context)
        self.assertTrue(result.success)
        self.assertEqual(result.results[0].attempts, 2)
        self.assertEqual(agent.calls, [(1, 'retry-task'), (2, 'retry-task')])

    def test_cancellation_during_failed_attempt_suppresses_retry(self):
        class CancellingFlakyAgent:
            def __init__(self):
                self.calls = 0
            def run(self, task_context):
                self.calls += 1
                task_context.request_cancellation()
                raise RuntimeError("transient failure")

        agent = CancellingFlakyAgent()
        registry = OrchestrationRegistry()
        registry.register("flaky", agent)
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [ScheduledTask("flaky", task_id="cancel-retry", max_attempts=3, idempotent=True, retry_backoff_seconds=0)],
        )
        result = self.coordinator.execute(schedule=schedule, registry=registry, context=self.context)
        self.assertFalse(result.success)
        self.assertTrue(result.results[0].skipped)
        self.assertEqual(result.results[0].attempts, 1)
        self.assertEqual(agent.calls, 1)

    def test_revoked_authority_on_failed_attempt_suppresses_retry_and_persists_cancelled(self):
        import tempfile
        from pathlib import Path
        principal = Principal('agent:worker', frozenset({'agent.execute'}), authenticated=True)
        resource = 'brahma/worker/retry-revoked'
        manager = SecurityManager(rules=[PolicyRule(principal.principal_id, 'agent.execute', resource)])
        manager.initialize()

        def authorize(**_kwargs):
            return manager.authorize(AuthorizationRequest(principal, 'agent.execute', resource))

        class RevokingFlakyAgent:
            def __init__(self):
                self.calls = 0
            def run(self, task_context):
                self.calls += 1
                manager.revoke_authority(
                    principal_id=principal.principal_id, action='agent.execute',
                    resource=resource, reason='retry_must_be_suppressed',
                )
                raise RuntimeError('transient error after authority revocation')

        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteTaskStateStore(Path(directory) / 'retry-revocation.sqlite3')
            coordinator = OrchestrationCoordinator(execution_authorizer=authorize, task_state_store=store)
            agent = RevokingFlakyAgent()
            registry = OrchestrationRegistry()
            registry.register('worker', agent)
            schedule = ExecutionSchedule(
                ExecutionMode.DEPENDENCY,
                [ScheduledTask('worker', task_id='retry-revoked', max_attempts=3, idempotent=True, retry_backoff_seconds=0)],
            )
            result = coordinator.execute(schedule=schedule, registry=registry, context=OrchestrationContext())
            self.assertFalse(result.success)
            self.assertTrue(result.results[0].cancelled)
            self.assertEqual(result.results[0].attempts, 1)
            self.assertEqual(agent.calls, 1)
            self.assertEqual(store.get('retry-revoked')['state'], 'CANCELLED')
            self.assertIn('authority', result.results[0].error.lower())
            # The task's final persisted state must remain CANCELLED rather than
            # being overwritten as FAILED by execute()'s result summarizer.
            cancelled_events = [
                event for event in store.list_events('retry-revoked')
                if event['event_type'] == 'STATE_CANCELLED'
            ]
            self.assertEqual(len(cancelled_events), 1)

    def test_recovery_requires_all_trusted_verifiers_and_fresh_authority(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteTaskStateStore(Path(directory) / "recovery.sqlite3")
            store.record(task_id="recover-me", state="RECONCILIATION_REQUIRED", attempts=1, idempotency_key="stable")
            coordinator = OrchestrationCoordinator(task_state_store=store)
            with self.assertRaises(PermissionError):
                coordinator.reconcile_interrupted_task(
                    task_id="recover-me", agent_name="worker", outcome="SUCCEEDED",
                    evidence_ref="ledger:1", approval_ref="operator:1",
                )
            self.assertEqual(store.get("recover-me")["state"], "RECONCILIATION_REQUIRED")

    def test_recovery_requires_evidence_approval_and_sael_then_finalizes_without_replay(self):
        import tempfile
        from pathlib import Path
        calls = []
        with tempfile.TemporaryDirectory() as directory:
            class TestTaskStateStore(SQLiteTaskStateStore):
                def reconcile(self, *, task_id, outcome, agent_name, evidence_ref,
                              approval_ref, expected_attempts, expected_idempotency_key):
                    # Explicitly unbound test double: production Runtime-bound
                    # recovery must use reconcile_with_runtime_authority().
                    current = self.get(task_id)
                    if (current is None or current["state"] != "RECONCILIATION_REQUIRED"
                            or current["attempts"] != expected_attempts
                            or current["idempotency_key"] != expected_idempotency_key):
                        return None
                    with self._connect() as connection:
                        connection.execute(
                            "UPDATE task_state SET state=? WHERE task_id=?",
                            (outcome, task_id),
                        )
                    self.append_event(
                        task_id=task_id, agent_name=agent_name,
                        event_type="TASK_RECONCILED_TEST_ONLY",
                        detail=f"evidence_ref={evidence_ref}; approval_ref={approval_ref}",
                    )
                    return self.get(task_id)

            store = TestTaskStateStore(Path(directory) / "recovery.sqlite3")
            store.record(task_id="recover-approved", state="RUNNING", attempts=2, idempotency_key="stable")
            coordinator = OrchestrationCoordinator(
                task_state_store=store,
                recovery_evidence_verifier=lambda **data: calls.append(("evidence", data["task_id"])) or True,
                recovery_approval_verifier=lambda **data: calls.append(("approval", data["approval_ref"])) or True,
                recovery_authorizer=lambda **data: calls.append(("sael", data["action"], data["resource"])) or True,
            )
            class ActiveRecoverySession:
                def assert_active(self, *, session_id, principal_id):
                    calls.append(("session", session_id, principal_id))
            coordinator.session_registry = ActiveRecoverySession()
            coordinator.runtime_session_id = "fresh-runtime-session"
            coordinator.principal_id = "operator-principal"
            quarantined = coordinator.quarantine_interrupted_tasks()
            self.assertEqual(quarantined[0]["state"], "RECONCILIATION_REQUIRED")
            result = coordinator.reconcile_interrupted_task(
                task_id="recover-approved", agent_name="worker", outcome="SUCCEEDED",
                evidence_ref="ledger:tx-77", approval_ref="operator:approval-8",
            )
            self.assertEqual(result["state"], "SUCCEEDED")
            self.assertEqual([item[0] for item in calls], ["session", "evidence", "approval", "sael", "session"])
            self.assertEqual(calls[0][1:], ("fresh-runtime-session", "operator-principal"))
            self.assertEqual(calls[3][1], "task.reconcile")
            self.assertEqual(calls[4][1:], ("fresh-runtime-session", "operator-principal"))
            self.assertEqual(store.list_reconciliation_required(), [])
            # Reconciliation only updates durable outcome; it never calls Agent.run().
            with self.assertRaises(PermissionError):
                coordinator.reconcile_interrupted_task(
                    task_id="recover-approved", agent_name="worker", outcome="FAILED",
                    evidence_ref="ledger:tx-77", approval_ref="operator:approval-8",
                )

    def test_recovery_rechecks_session_after_verification_before_commit(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteTaskStateStore(Path(directory) / "recovery-race.sqlite3")
            store.record(task_id="recovery-race", state="RECONCILIATION_REQUIRED", attempts=1)
            class RevokedBetweenChecks:
                checks = 0
                def assert_active(self, *, session_id, principal_id):
                    self.checks += 1
                    if self.checks == 2:
                        raise PermissionError("session revoked during recovery")
            registry = RevokedBetweenChecks()
            coordinator = OrchestrationCoordinator(
                task_state_store=store,
                recovery_evidence_verifier=lambda **_data: True,
                recovery_approval_verifier=lambda **_data: True,
                recovery_authorizer=lambda **_data: True,
            )
            coordinator.session_registry = registry
            coordinator.runtime_session_id = "current-session"
            coordinator.principal_id = "operator-principal"
            with self.assertRaises(PermissionError):
                coordinator.reconcile_interrupted_task(
                    task_id="recovery-race", agent_name="worker", outcome="SUCCEEDED",
                    evidence_ref="ledger:verified", approval_ref="operator:approved",
                )
            self.assertEqual(registry.checks, 2)
            self.assertEqual(store.get("recovery-race")["state"], "RECONCILIATION_REQUIRED")
            self.assertEqual(
                store.list_events("recovery-race")[-1]["event_type"],
                "TASK_RECONCILIATION_DENIED",
            )

    def test_recovery_denial_is_audited_and_does_not_change_uncertain_state(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteTaskStateStore(Path(directory) / "recovery.sqlite3")
            store.record(task_id="deny-recovery", state="RECONCILIATION_REQUIRED", attempts=1)
            coordinator = OrchestrationCoordinator(
                task_state_store=store,
                recovery_evidence_verifier=lambda **_data: False,
                recovery_approval_verifier=lambda **_data: True,
                recovery_authorizer=lambda **_data: True,
            )
            with self.assertRaises(PermissionError):
                coordinator.reconcile_interrupted_task(
                    task_id="deny-recovery", agent_name="worker", outcome="FAILED",
                    evidence_ref="unverified:1", approval_ref="operator:1",
                )
            self.assertEqual(store.get("deny-recovery")["state"], "RECONCILIATION_REQUIRED")
            self.assertEqual(
                store.list_events("deny-recovery")[-1]["event_type"],
                "TASK_RECONCILIATION_DENIED",
            )

    def test_runtime_bound_recovery_fails_closed_before_legacy_callbacks(self):
        import tempfile
        from pathlib import Path

        calls = []
        principal = Principal(
            "runtime-recovery-operator", frozenset({"agent.execute"}), authenticated=True
        )
        manager = SecurityManager(
            rules=[PolicyRule("runtime-recovery-operator", "agent.execute", "recovery-scope")]
        )
        manager.initialize()

        class ActiveRegistry:
            def __init__(self, database):
                self.database = str(database)
            def assert_active(self, *, session_id, principal_id):
                if session_id != "runtime-session" or principal_id != principal.principal_id:
                    raise PermissionError("session mismatch")

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "runtime-recovery.sqlite3"
            registry = ActiveRegistry(database)
            runtime = RuntimeContext(
                security_manager=manager, session_registry=registry
            )
            runtime.authenticated_principal = principal
            runtime.metadata.session_id = "runtime-session"
            store = SQLiteTaskStateStore(database)
            store.record(
                task_id="runtime-recovery-task", state="RECONCILIATION_REQUIRED",
                attempts=1, idempotency_key="idem-runtime",
            )
            coordinator = OrchestrationCoordinator.from_runtime_context(
                runtime, principal=principal, resource="recovery-scope",
                task_state_store=store,
                recovery_evidence_verifier=lambda **_kwargs: calls.append("evidence") or True,
                recovery_approval_verifier=lambda **_kwargs: calls.append("approval") or True,
                recovery_authorizer=lambda **_kwargs: calls.append("sael") or True,
            )
            with self.assertRaisesRegex(PermissionError, "Runtime-bound recovery is unavailable"):
                coordinator.reconcile_interrupted_task(
                    task_id="runtime-recovery-task", agent_name="worker",
                    outcome="SUCCEEDED", evidence_ref="evidence:runtime",
                    approval_ref="approval:runtime",
                )
            self.assertEqual(calls, [])
            self.assertEqual(
                store.get("runtime-recovery-task")["state"], "RECONCILIATION_REQUIRED"
            )
            self.assertEqual(
                store.list_events("runtime-recovery-task")[-1]["event_type"],
                "TASK_RECONCILIATION_DENIED",
            )

    def test_retry_configuration_rejected_for_non_idempotent_task(self):
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [ScheduledTask('worker', task_id='unsafe-retry', max_attempts=2, idempotent=False)],
        )
        result = self.coordinator.execute(schedule=schedule, registry=self.registry, context=self.context)
        self.assertFalse(result.success)
        self.assertEqual(self.calls, [])
        self.assertIn('Invalid schedule', result.metadata['error'])

    def test_idempotent_task_stops_after_bounded_attempts(self):
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [ScheduledTask('failing', task_id='bounded-retry', max_attempts=3, idempotent=True)],
        )
        result = self.coordinator.execute(schedule=schedule, registry=self.registry, context=self.context)
        self.assertFalse(result.success)
        self.assertEqual(result.results[0].attempts, 3)
        self.assertEqual(self.calls, ['failing', 'failing', 'failing'])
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



    def test_runtime_factory_defers_shared_database_requirement_until_recovery(self):
        import tempfile
        from pathlib import Path
        principal = Principal("agent:execution-only", frozenset({"agent.execute"}), authenticated=True)
        manager = SecurityManager(rules=[
            PolicyRule(principal.principal_id, "agent.execute", "execution-only/worker/task")
        ])
        manager.initialize()

        class Registry:
            database = ":memory:"
            def assert_active(self, *, session_id, principal_id):
                return None

        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteTaskStateStore(Path(directory) / "tasks.sqlite3")
            coordinator = OrchestrationCoordinator.from_runtime_context(
                self.runtime_with_principal(manager, principal, Registry()),
                principal=principal, resource="execution-only", task_state_store=store,
            )
            self.assertTrue(coordinator._runtime_bound)
            self.assertIs(coordinator.task_state_store, store)

    def test_execution_denies_agent_when_routed_capability_was_lost(self):
        class CapabilityAgent:
            capability_names = ("research",)
            def run(self, task_context):
                self.fail("Agent must not run after capability loss")

        agent = CapabilityAgent()
        registry = OrchestrationRegistry()
        registry.register("researcher", agent)
        agent.capability_names = ()
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [ScheduledTask(
                "researcher", task_id="capability-drift",
                required_capabilities=("research",),
            )],
        )
        result = self.coordinator.execute(
            schedule=schedule, registry=registry, context=self.context
        )
        self.assertFalse(result.success)
        self.assertEqual(self.calls, [])
        self.assertIn("no longer satisfies required capabilities", result.results[0].error)

    def test_dependency_snapshot_rejects_custom_objects_without_copy_hooks(self):
        copy_calls = []
        class HostileValue:
            def __deepcopy__(self, memo):
                copy_calls.append("called")
                raise AssertionError("custom copy hook must never run")
        class Producer:
            def run(self, context):
                return {"unsafe": HostileValue()}
        observed = {}
        class Consumer:
            def run(self, context):
                observed.update(context.metadata["dependency_outputs"])
                return "done"
        registry = OrchestrationRegistry()
        registry.register("producer", Producer())
        registry.register("consumer", Consumer())
        schedule = ExecutionSchedule(
            ExecutionMode.DEPENDENCY,
            [
                ScheduledTask("producer", task_id="unsafe-output"),
                ScheduledTask("consumer", task_id="consumer", dependencies=["unsafe-output"]),
            ],
        )
        result = self.coordinator.execute(schedule=schedule, registry=registry, context=self.context)
        self.assertTrue(result.success)
        self.assertEqual(copy_calls, [])
        self.assertFalse(observed["unsafe-output"]["available"])
        self.assertIn("JSON-compatible", observed["unsafe-output"]["reason"])

    def test_dependency_snapshot_rejects_non_finite_and_unbounded_values(self):
        from ENGINEERING.AGENTS.ORCHESTRATION.dependency_payload import snapshot_dependency_value
        with self.assertRaises(ValueError):
            snapshot_dependency_value({"number": float("nan")})
        with self.assertRaises(ValueError):
            snapshot_dependency_value({"text": "x" * 1_000_001})
        nested = []
        cursor = nested
        for _ in range(34):
            child = []
            cursor.append(child)
            cursor = child
        with self.assertRaises(ValueError):
            snapshot_dependency_value(nested)


if __name__ == "__main__":
    unittest.main()
