"""End-to-end Runtime -> SAEL -> Orchestrator execution authorization tests."""

import unittest

from ENGINEERING.AGENTS.ORCHESTRATION.orchestrator import Orchestrator
from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_registry import OrchestrationRegistry
from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_pipeline import (
    OrchestrationPipeline,
    PipelineStage,
    PipelineStep,
)
from ENGINEERING.CORE.IMPLEMENTATION.runtime_context import RuntimeContext
from ENGINEERING.CORE.IMPLEMENTATION.agent_capability import AgentCapabilityAuthority
from ENGINEERING.CORE.IMPLEMENTATION.agent_capability_service import AgentCapabilityService
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import (
    PolicyRule,
    Principal,
    SecurityManager,
)


EXECUTION_PIPELINE = OrchestrationPipeline(steps=[
    PipelineStep(PipelineStage.OBSERVATION),
    PipelineStep(PipelineStage.REASONING),
    PipelineStep(PipelineStage.PLANNING),
    PipelineStep(PipelineStage.EXECUTION),
])


class RecordingAgent:
    def __init__(self, agent_id="agent:recording"):
        self.execution_calls = 0
        self.identity = type("Identity", (), {"uid": agent_id})()

    def reason(self, **kwargs):
        return {"understanding": "test"}

    def plan(self, **kwargs):
        return {"steps": ["test-only-action"]}

    def execute(self, **kwargs):
        self.execution_calls += 1
        return {"status": "executed"}

    def reflect(self, **kwargs):
        return {}

    def learn(self, **kwargs):
        return {}


class RuntimeSaelOrchestratorE2ETests(unittest.TestCase):
    PRINCIPAL_ID = "agent:test"
    RESOURCE = "agent:test-task"

    def build_runtime(self, *, allow=True):
        principal = Principal(
            self.PRINCIPAL_ID,
            frozenset({"agent.execute"}) if allow else frozenset(),
            authenticated=True,
        )
        rules = [
            PolicyRule(self.PRINCIPAL_ID, "agent.execute", self.RESOURCE)
        ] if allow else []
        manager = SecurityManager(rules=rules)
        manager.initialize()
        class ActiveSessionRegistry:
            def assert_active(self, *, session_id, principal_id):
                if session_id != runtime.metadata.session_id or principal_id != principal.principal_id:
                    raise PermissionError("Runtime session identity mismatch")
                return True

        runtime = RuntimeContext(security_manager=manager)
        runtime.agent_registry = OrchestrationRegistry()
        runtime.authenticated_principal = principal
        runtime.session_registry = ActiveSessionRegistry()
        return runtime, manager, principal

    def bind_capability_service(self, runtime, principal, manager):
        authority = AgentCapabilityAuthority(secret=b"c" * 32)
        service = AgentCapabilityService(
            authority=authority, principal=principal,
            security_manager=manager,
            session_registry=runtime.session_registry,
            session_id=runtime.metadata.session_id,
            agent_registry=runtime.agent_registry,
        )
        runtime.agent_capability_service = service
        return service

    def register_agent(self, runtime, agent):
        runtime.agent_registry.register(agent.identity.uid, agent)

    def build_orchestrator(self, runtime, principal, *, resource=None):
        orchestrator = Orchestrator.from_runtime_context(
            runtime,
            principal=principal,
            resource=resource or self.RESOURCE,
            pipeline=EXECUTION_PIPELINE,
        )
        orchestrator.initialize(observation="test observation", objective="test objective")
        return orchestrator

    def test_runtime_sael_allows_authorized_agent_execution_and_audits(self):
        runtime, manager, principal = self.build_runtime()
        agent = RecordingAgent()
        self.register_agent(runtime, agent)
        orchestrator = self.build_orchestrator(runtime, principal)

        result = orchestrator.execute_pipeline(agent)

        self.assertEqual(agent.execution_calls, 1)
        self.assertEqual(result.execution, {"status": "executed"})
        records = manager.audit_records()
        # Initial gate plus pre/post execution checkpoint revalidation.
        self.assertEqual(len(records), 3)
        self.assertTrue(all(record.allowed for record in records))
        self.assertTrue(all(record.action == "agent.execute" for record in records))
        self.assertTrue(all(record.resource == self.RESOURCE for record in records))

    def test_runtime_sael_denial_blocks_agent_execution_and_is_audited(self):
        runtime, manager, principal = self.build_runtime(allow=False)
        agent = RecordingAgent()
        orchestrator = self.build_orchestrator(runtime, principal)

        with self.assertRaises(PermissionError):
            orchestrator.execute_pipeline(agent)

        self.assertEqual(agent.execution_calls, 0)
        self.assertFalse(manager.audit_records()[-1].allowed)

    def test_emergency_stop_blocks_execution(self):
        runtime, manager, principal = self.build_runtime()
        manager.activate_emergency_stop("e2e-test")
        agent = RecordingAgent()
        orchestrator = self.build_orchestrator(runtime, principal)

        with self.assertRaises(PermissionError):
            orchestrator.execute_pipeline(agent)

        self.assertEqual(agent.execution_calls, 0)
        self.assertEqual(manager.audit_records()[-1].reason, "emergency_stop_active")


    def test_authority_revocation_between_runs_blocks_second_agent_execution(self):
        runtime, manager, principal = self.build_runtime()
        agent = RecordingAgent()
        orchestrator = self.build_orchestrator(runtime, principal)

        first_result = orchestrator.execute_pipeline(agent)
        self.assertEqual(first_result.execution, {"status": "executed"})
        self.assertEqual(agent.execution_calls, 1)

        manager.revoke_authority(
            principal_id=self.PRINCIPAL_ID,
            action="agent.execute",
            resource=self.RESOURCE,
            reason="runtime_sael_e2e_revocation",
        )
        orchestrator.reset()
        orchestrator.initialize(observation="new observation", objective="new objective")
        with self.assertRaises(PermissionError):
            orchestrator.execute_pipeline(agent)

        self.assertEqual(agent.execution_calls, 1)
        self.assertEqual(manager.audit_records()[-1].reason, "authority_revoked")

    def test_in_flight_agent_can_stop_at_checkpoint_after_authority_revocation(self):
        runtime, manager, principal = self.build_runtime()
        principal_id = self.PRINCIPAL_ID
        resource = self.RESOURCE

        class CooperativeAgent(RecordingAgent):
            def execute(self, **kwargs):
                context = kwargs["context"]
                context.raise_if_cancelled()
                manager.revoke_authority(
                    principal_id=principal_id,
                    action="agent.execute",
                    resource=resource,
                    reason="mid_execution_revocation",
                )
                context.raise_if_cancelled()
                self.execution_calls += 1
                return {"status": "must-not-be-reached"}

        agent = CooperativeAgent()
        self.register_agent(runtime, agent)
        orchestrator = self.build_orchestrator(runtime, principal)
        with self.assertRaisesRegex(InterruptedError, "authority"):
            orchestrator.execute_pipeline(agent)
        self.assertEqual(agent.execution_calls, 0)
        self.assertEqual(manager.audit_records()[-1].reason, "authority_revoked")

    def test_runtime_capability_is_required_and_verified_before_execution(self):
        runtime, manager, principal = self.build_runtime()
        service = self.bind_capability_service(runtime, principal, manager)
        agent = RecordingAgent("agent:recording")
        self.register_agent(runtime, agent)
        orchestrator = self.build_orchestrator(runtime, principal)

        with self.assertRaisesRegex(PermissionError, "capability is required"):
            orchestrator.execute_pipeline(agent)
        self.assertEqual(agent.execution_calls, 0)
        # A denied execution cancels its orchestration context; use a fresh run context.
        orchestrator = self.build_orchestrator(runtime, principal)

        token = service.issue(
            agent_id=agent.identity.uid,
            action="agent.execute",
            resource=self.RESOURCE,
            task_id="task:required", agent=agent,
        )
        result = orchestrator.execute_pipeline(
            agent, capability_token=token, task_id="task:required"
        )
        self.assertEqual(agent.execution_calls, 1)
        self.assertEqual(result.execution, {"status": "executed"})

    def test_runtime_capability_is_bound_to_exact_orchestration_task(self):
        runtime, manager, principal = self.build_runtime()
        service = self.bind_capability_service(runtime, principal, manager)
        agent = RecordingAgent("agent:recording")
        self.register_agent(runtime, agent)
        orchestrator = self.build_orchestrator(runtime, principal)
        token = service.issue(
            agent_id=agent.identity.uid,
            action="agent.execute",
            resource=self.RESOURCE,
            task_id="task:alpha", agent=agent,
        )

        with self.assertRaisesRegex(PermissionError, "capability verification failed"):
            orchestrator.execute_pipeline(
                agent, capability_token=token, task_id="task:beta"
            )
        self.assertEqual(agent.execution_calls, 0)
        # Failed authorization is terminal for this orchestration context.
        orchestrator = self.build_orchestrator(runtime, principal)

        result = orchestrator.execute_pipeline(
            agent, capability_token=token, task_id="task:alpha"
        )
        self.assertEqual(agent.execution_calls, 1)
        self.assertEqual(result.execution, {"status": "executed"})

    def test_runtime_capability_rejects_missing_task_identity(self):
        runtime, manager, principal = self.build_runtime()
        service = self.bind_capability_service(runtime, principal, manager)
        agent = RecordingAgent("agent:recording")
        self.register_agent(runtime, agent)
        orchestrator = self.build_orchestrator(runtime, principal)
        token = service.issue(
            agent_id=agent.identity.uid,
            action="agent.execute",
            resource=self.RESOURCE,
            task_id="task:alpha", agent=agent,
        )
        with self.assertRaisesRegex(PermissionError, "canonical task_id is required"):
            orchestrator.execute_pipeline(agent, capability_token=token)
        self.assertEqual(agent.execution_calls, 0)

    def test_runtime_capability_rejects_agent_scope_mismatch(self):
        runtime, manager, principal = self.build_runtime()
        service = self.bind_capability_service(runtime, principal, manager)
        agent = RecordingAgent("agent:recording")
        self.register_agent(runtime, agent)
        other_agent = RecordingAgent("agent:another")
        self.register_agent(runtime, other_agent)
        token = service._authority.issue(
            principal_id=principal.principal_id,
            agent_id="agent:another",
            action="agent.execute",
            resource=self.RESOURCE,
            task_id="task:mismatch",
        )
        orchestrator = self.build_orchestrator(runtime, principal)

        with self.assertRaisesRegex(PermissionError, "capability verification failed"):
            orchestrator.execute_pipeline(
                agent, capability_token=token, task_id="task:mismatch"
            )
        self.assertEqual(agent.execution_calls, 0)

    def test_runtime_capability_rechecks_policy_at_use_time(self):
        runtime, manager, principal = self.build_runtime()
        service = self.bind_capability_service(runtime, principal, manager)
        agent = RecordingAgent("agent:recording")
        self.register_agent(runtime, agent)
        token = service.issue(
            agent_id=agent.identity.uid,
            action="agent.execute",
            resource=self.RESOURCE,
            task_id="task:revoked", agent=agent,
        )
        manager.revoke_authority(
            principal_id=self.PRINCIPAL_ID,
            action="agent.execute",
            resource=self.RESOURCE,
            reason="capability_use_revocation",
        )
        orchestrator = self.build_orchestrator(runtime, principal)

        with self.assertRaisesRegex(PermissionError, "capability verification failed"):
            orchestrator.execute_pipeline(
                agent, capability_token=token, task_id="task:revoked"
            )
        self.assertEqual(agent.execution_calls, 0)

    def test_runtime_without_sael_fails_closed_at_binding(self):
        principal = Principal(self.PRINCIPAL_ID, frozenset({"agent.execute"}), authenticated=True)
        runtime = RuntimeContext()
        runtime.authenticated_principal = principal

        with self.assertRaises(RuntimeError):
            Orchestrator.from_runtime_context(
                runtime, principal=principal, resource=self.RESOURCE,
                pipeline=EXECUTION_PIPELINE,
            )

    def test_audit_sink_failure_blocks_execution(self):
        def broken_sink(_record):
            raise OSError("audit backend unavailable")

        principal = Principal(
            self.PRINCIPAL_ID, frozenset({"agent.execute"}), authenticated=True
        )
        manager = SecurityManager(
            rules=[PolicyRule(self.PRINCIPAL_ID, "agent.execute", self.RESOURCE)],
            audit_sink=broken_sink,
        )
        manager.initialize()
        runtime = RuntimeContext(security_manager=manager)
        runtime.authenticated_principal = principal
        runtime.session_registry = type(
            "ActiveSessionRegistry", (),
            {"assert_active": lambda self, *, session_id, principal_id: True},
        )()
        agent = RecordingAgent()
        orchestrator = self.build_orchestrator(runtime, principal)

        with self.assertRaises(PermissionError):
            orchestrator.execute_pipeline(agent)

        self.assertEqual(agent.execution_calls, 0)


    def test_runtime_principal_mismatch_blocks_memory_binding(self):
        runtime, _manager, principal = self.build_runtime()
        runtime.authenticated_principal = Principal(
            "agent:substituted", frozenset({"agent.execute"}), authenticated=True
        )
        with self.assertRaisesRegex(PermissionError, "exact authenticated Runtime Principal"):
            runtime.bind_memory_access(memory=object(), principal=principal)

    def test_runtime_principal_mismatch_blocks_orchestrator_binding(self):
        runtime, _manager, principal = self.build_runtime()
        runtime.authenticated_principal = Principal(
            "agent:substituted", frozenset({"agent.execute"}), authenticated=True
        )
        with self.assertRaisesRegex(PermissionError, "must match"):
            Orchestrator.from_runtime_context(
                runtime, principal=principal, resource=self.RESOURCE,
                pipeline=EXECUTION_PIPELINE,
            )

    def test_missing_runtime_authenticated_principal_fails_closed(self):
        runtime, _manager, principal = self.build_runtime()
        runtime.authenticated_principal = None
        with self.assertRaisesRegex(PermissionError, "no trusted authenticated Principal"):
            Orchestrator.from_runtime_context(
                runtime, principal=principal, resource=self.RESOURCE,
                pipeline=EXECUTION_PIPELINE,
            )


    def test_runtime_sael_routes_agent_operation_through_sealed_gateway(self):
        import tempfile
        from pathlib import Path
        from ENGINEERING.AGENTS.ORCHESTRATION.emergency_stop_controller import EmergencyStopController
        from ENGINEERING.AGENTS.ORCHESTRATION.runtime_execution_gateway import RuntimeExecutionGateway
        from ENGINEERING.AGENTS.ORCHESTRATION.secure_agent_executor import SecureAgentExecutor
        from ENGINEERING.CORE.IMPLEMENTATION.agent_budget_ledger import (
            AgentResourceBudget, SQLiteAgentBudgetLedger,
        )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime, _initial_manager, _principal = self.build_runtime()
            # This integration principal explicitly holds both the orchestration
            # permission and the narrowly scoped calculator capability.
            principal = Principal(
                self.PRINCIPAL_ID,
                frozenset({"agent.execute", "tool.calculate"}),
                authenticated=True,
            )
            runtime.authenticated_principal = principal
            # Build immutable SAEL policy rules before Runtime binding.
            manager = SecurityManager(rules=[
                PolicyRule(self.PRINCIPAL_ID, "agent.execute", self.RESOURCE),
                PolicyRule(self.PRINCIPAL_ID, "agent.execute", "calculator:add"),
                PolicyRule(self.PRINCIPAL_ID, "tool.calculate", "calculator:add"),
            ])
            manager.initialize()
            runtime.security_manager = manager
            ledger = SQLiteAgentBudgetLedger(database=root / "budget.sqlite")
            ledger.register_root(
                grant_id="budget:runtime",
                budget=AgentResourceBudget(100, 100, 100, 100000),
            )
            stop = EmergencyStopController(
                authorize_stop=lambda **_: True,
                authorize_resume=lambda **_: True,
                budget_ledger=ledger,
            )
            executor = SecureAgentExecutor(
                security_manager=manager,
                stop_controller=stop,
                budget_ledger=ledger,
                journal_path=root / "execution.sqlite",
            )
            gateway = RuntimeExecutionGateway(secure_executor=executor)
            calls = []
            gateway.register_operation(
                operation_id="calculator.add",
                action="tool.calculate",
                resource="calculator:add",
                budget=AgentResourceBudget(1, 1, 0, 0),
                handler=lambda left, right: calls.append(left + right) or left + right,
            )
            gateway.seal()
            runtime.agent_budget_grant_id = "budget:runtime"
            runtime.bind_runtime_execution_gateway(
                gateway=gateway, stop_controller=stop, budget_ledger=ledger,
            )
            capability_service = runtime.bind_agent_capabilities(
                authority=AgentCapabilityAuthority(secret=b"r" * 32),
                agent_registry=runtime.agent_registry,
            )

            class GatewayAgent(RecordingAgent):
                def plan(self, **kwargs):
                    return {
                        "operation_id": "calculator.add",
                        "arguments": {"left": 19, "right": 23},
                    }

                def execute(self, **kwargs):
                    raise AssertionError("Agent.execute must not run when Runtime gateway is bound")

            agent = GatewayAgent()
            self.register_agent(runtime, agent)
            orchestrator = self.build_orchestrator(
                runtime, principal, resource="calculator:add"
            )
            capability_token = capability_service.issue(
                agent_id=agent.identity.uid,
                action="agent.execute",
                resource="calculator:add",
                task_id="task:gateway-e2e",
                agent=agent,
            )
            result = orchestrator.execute_pipeline(
                agent, capability_token=capability_token,
                task_id="task:gateway-e2e",
            )

            self.assertEqual(result.execution, 42)
            self.assertEqual(calls, [42])
            tool_records = [
                record for record in manager.audit_records()
                if record.action == "tool.calculate"
                and record.resource == "calculator:add"
            ]
            self.assertEqual(len(tool_records), 1)
            self.assertTrue(tool_records[0].allowed)
            self.assertEqual(ledger.snapshot(grant_id="budget:runtime")["used"]["tool_calls"], 1)
            # Verify the actual Runtime -> SAEL -> Gateway path persisted the
            # consumed envelope attribution, not merely an in-memory fingerprint.
            import sqlite3
            with sqlite3.connect(root / "execution.sqlite") as db:
                journal = db.execute(
                    "SELECT agent_id,task_id,runtime_session_id,operation_id,"
                    "arguments_digest,delegation_grant_id,delegation_token_digest "
                    "FROM secure_execution_journal"
                ).fetchone()
            self.assertIsNotNone(journal)
            self.assertEqual(journal[0], agent.identity.uid)
            self.assertEqual(journal[1], "task:gateway-e2e")
            self.assertTrue(journal[2])
            self.assertEqual(journal[3], "calculator.add")
            self.assertRegex(journal[4], r"^[0-9a-f]{64}$")
            self.assertIsNone(journal[5])
            self.assertIsNone(journal[6])




if __name__ == "__main__":
    unittest.main()
