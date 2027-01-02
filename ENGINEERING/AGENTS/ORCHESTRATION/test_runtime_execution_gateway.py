"""Tests for Runtime's sealed trusted-operation execution gateway."""
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path

from ENGINEERING.AGENTS.ORCHESTRATION.orchestration_context import OrchestrationContext
from ENGINEERING.AGENTS.ORCHESTRATION.emergency_stop_controller import EmergencyStopController
from ENGINEERING.AGENTS.ORCHESTRATION.secure_agent_executor import SecureAgentExecutor, SecureExecutionError
from ENGINEERING.AGENTS.ORCHESTRATION.runtime_execution_gateway import RuntimeExecutionGateway
from ENGINEERING.CORE.IMPLEMENTATION.agent_budget_ledger import AgentResourceBudget, SQLiteAgentBudgetLedger
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import Principal, PolicyRule, SecurityManager
from ENGINEERING.CORE.IMPLEMENTATION.agent_capability import AgentCapabilityAuthority
from ENGINEERING.CORE.IMPLEMENTATION.agent_capability_service import AgentCapabilityService


class RuntimeExecutionGatewayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.ledger = SQLiteAgentBudgetLedger(database=root / "budget.sqlite")
        self.ledger.register_root(
            grant_id="budget:root",
            budget=AgentResourceBudget(100, 100, 100, 100000),
        )
        self.context = OrchestrationContext(orchestration_id="orch:gateway-test")
        self.controller = EmergencyStopController(
            authorize_stop=lambda **_: True,
            authorize_resume=lambda **_: True,
            budget_ledger=self.ledger,
        )
        self.controller.register(self.context, budget_grant_id="budget:root")
        self.security = SecurityManager(rules=[
            PolicyRule(principal_id="principal:gateway", action="tool.calculate", resource="calculator:add"),
            PolicyRule(principal_id="principal:gateway", action="agent.execute", resource="calculator:add"),
        ])
        self.security.initialize()
        self.principal = Principal(
            principal_id="principal:gateway",
            permissions=frozenset({"tool.calculate", "agent.execute"}),
            authenticated=True,
        )
        executor = SecureAgentExecutor(
            security_manager=self.security,
            stop_controller=self.controller,
            budget_ledger=self.ledger,
            journal_path=root / "execution.sqlite",
        )
        self.gateway = RuntimeExecutionGateway(secure_executor=executor)
        self.agent = SimpleNamespace(identity=SimpleNamespace(uid="agent:gateway-test"))
        self.session_registry = SimpleNamespace(assert_active=lambda **_: None)
        self.agent_registry = SimpleNamespace(assert_registered=lambda agent_id, agent: (
            None if agent_id == self.agent.identity.uid and agent is self.agent
            else (_ for _ in ()).throw(PermissionError("unregistered Agent"))
        ))
        self.capability_service = AgentCapabilityService(
            authority=AgentCapabilityAuthority(secret=b"g" * 32),
            principal=self.principal,
            security_manager=self.security,
            session_registry=self.session_registry,
            session_id="runtime-session",
            agent_registry=self.agent_registry,
        )
        self.capability_token = self.capability_service.issue(
            agent_id=self.agent.identity.uid, action="agent.execute",
            resource="calculator:add", task_id="task:gateway", agent=self.agent,
        )

    def _execute(self, **kwargs):
        if not self.gateway.is_bound_to_agent_capability_service(self.capability_service):
            self.gateway.bind_agent_capability_service(
                service=self.capability_service,
                principal=self.principal,
                session_registry=self.session_registry,
                session_id="runtime-session",
            )
        envelope = self.capability_service.issue_execution_envelope(
            agent=self.agent,
            capability_token=self.capability_token,
            task_id="task:gateway",
            delegation_token=None,
            orchestration_id=kwargs["context"].orchestration_id,
            operation_id=kwargs["operation_id"],
            arguments=kwargs["arguments"],
            capability_resource="calculator:add",
        )
        return self.gateway.execute(
            **kwargs, invocation_envelope=envelope, agent=self.agent,
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_gateway_binds_exact_runtime_capability_service_once(self):
        self.gateway.register_operation(
            operation_id="calculator.add",
            action="tool.calculate",
            resource="calculator:add",
            budget=AgentResourceBudget(1, 1, 0, 0),
            handler=lambda left, right: left + right,
        )
        self.gateway.seal()
        session_registry = SimpleNamespace(assert_active=lambda **_: None)
        service = AgentCapabilityService(
            authority=AgentCapabilityAuthority(secret=b"x" * 32),
            principal=self.principal,
            security_manager=self.security,
            session_registry=session_registry,
            session_id="runtime-session",
            agent_registry=SimpleNamespace(assert_registered=lambda *_: None),
        )
        self.gateway.bind_agent_capability_service(
            service=service,
            principal=self.principal,
            session_registry=session_registry,
            session_id="runtime-session",
        )
        self.assertTrue(self.gateway.is_bound_to_agent_capability_service(service))
        with self.assertRaisesRegex(SecureExecutionError, "already bound"):
            self.gateway.bind_agent_capability_service(
                service=service,
                principal=self.principal,
                session_registry=session_registry,
                session_id="runtime-session",
            )

    def test_gateway_rejects_untrusted_verifier_object(self):
        self.gateway.register_operation(
            operation_id="calculator.add",
            action="tool.calculate",
            resource="calculator:add",
            budget=AgentResourceBudget(1, 1, 0, 0),
            handler=lambda left, right: left + right,
        )
        self.gateway.seal()
        with self.assertRaisesRegex(TypeError, "AgentCapabilityService"):
            self.gateway.bind_agent_capability_service(
                service=object(),
                principal=self.principal,
                session_registry=object(),
                session_id="runtime-session",
            )

    def test_agent_tool_invocation_uses_sealed_gateway_and_one_use_envelope(self):
        calls = []
        self.gateway.register_operation(
            operation_id="calculator.add",
            action="tool.calculate",
            resource="calculator:add",
            budget=AgentResourceBudget(1, 1, 0, 0),
            handler=lambda left, right: calls.append(left + right) or left + right,
        )
        self.gateway.seal()
        self.gateway.bind_agent_capability_service(
            service=self.capability_service,
            principal=self.principal,
            session_registry=self.session_registry,
            session_id="runtime-session",
        )
        result = self.gateway.invoke_for_agent(
            operation_id="calculator.add",
            execution_id="gateway:agent-tool",
            context=self.context,
            principal=self.principal,
            arguments={"left": 8, "right": 9},
            agent=self.agent,
            capability_token=self.capability_token,
            task_id="task:gateway",
        )
        self.assertEqual(result, 17)
        self.assertEqual(calls, [17])
        self.assertEqual(self.gateway.execution_status("gateway:agent-tool"), "succeeded")

    def test_agent_tool_invocation_obeys_emergency_stop(self):
        calls = []
        self.gateway.register_operation(
            operation_id="calculator.add",
            action="tool.calculate",
            resource="calculator:add",
            budget=AgentResourceBudget(1, 1, 0, 0),
            handler=lambda left, right: calls.append(left + right) or left + right,
        )
        self.gateway.seal()
        self.gateway.bind_agent_capability_service(
            service=self.capability_service,
            principal=self.principal,
            session_registry=self.session_registry,
            session_id="runtime-session",
        )
        self.controller.request_stop(
            orchestration_id=self.context.orchestration_id,
            reason="agent tool stop gate test",
        )
        with self.assertRaises(SecureExecutionError):
            self.gateway.invoke_for_agent(
                operation_id="calculator.add",
                execution_id="gateway:agent-tool-stopped",
                context=self.context,
                principal=self.principal,
                arguments={"left": 8, "right": 9},
                agent=self.agent,
                capability_token=self.capability_token,
                task_id="task:gateway",
            )
        self.assertEqual(calls, [])

    def test_agent_tool_invocation_obeys_exhausted_budget(self):
        calls = []
        self.gateway.register_operation(
            operation_id="calculator.add",
            action="tool.calculate",
            resource="calculator:add",
            budget=AgentResourceBudget(1, 1, 0, 0),
            handler=lambda left, right: calls.append(left + right) or left + right,
        )
        self.gateway.seal()
        self.gateway.bind_agent_capability_service(
            service=self.capability_service,
            principal=self.principal,
            session_registry=self.session_registry,
            session_id="runtime-session",
        )
        self.ledger.consume(
            grant_id="budget:root",
            amount=AgentResourceBudget(0, 100, 0, 0),
        )
        with self.assertRaises(SecureExecutionError):
            self.gateway.invoke_for_agent(
                operation_id="calculator.add",
                execution_id="gateway:agent-tool-budget-exhausted",
                context=self.context,
                principal=self.principal,
                arguments={"left": 8, "right": 9},
                agent=self.agent,
                capability_token=self.capability_token,
                task_id="task:gateway",
            )
        self.assertEqual(calls, [])

    def test_agent_selects_registered_capability_not_callable(self):
        calls = []
        self.gateway.register_operation(
            operation_id="calculator.add",
            action="tool.calculate",
            resource="calculator:add",
            budget=AgentResourceBudget(1, 1, 0, 0),
            handler=lambda left, right: calls.append(left + right) or left + right,
        )
        self.gateway.seal()
        result = self._execute(
            operation_id="calculator.add",
            execution_id="gateway:1",
            context=self.context,
            principal=self.principal,
            arguments={"left": 2, "right": 3},
        )
        self.assertEqual(result, 5)
        self.assertEqual(calls, [5])

    def test_exhausted_budget_denies_operation_before_handler(self):
        calls = []
        self.gateway.register_operation(
            operation_id="calculator.add",
            action="tool.calculate",
            resource="calculator:add",
            budget=AgentResourceBudget(1, 1, 0, 0),
            handler=lambda left, right: calls.append(left + right) or left + right,
        )
        self.gateway.seal()
        self.ledger.consume(
            grant_id="budget:root",
            amount=AgentResourceBudget(0, 100, 0, 0),
        )
        with self.assertRaises(SecureExecutionError):
            self._execute(
                operation_id="calculator.add",
                execution_id="gateway:budget-exhausted",
                context=self.context,
                principal=self.principal,
                arguments={"left": 2, "right": 3},
            )
        self.assertEqual(calls, [])

    def test_emergency_stop_denies_operation_before_handler(self):
        calls = []
        self.gateway.register_operation(
            operation_id="calculator.add",
            action="tool.calculate",
            resource="calculator:add",
            budget=AgentResourceBudget(1, 1, 0, 0),
            handler=lambda left, right: calls.append(left + right) or left + right,
        )
        self.gateway.seal()
        self.controller.request_stop(
            orchestration_id=self.context.orchestration_id,
            reason="operator emergency stop test",
        )
        with self.assertRaises(SecureExecutionError):
            self._execute(
                operation_id="calculator.add",
                execution_id="gateway:stopped",
                context=self.context,
                principal=self.principal,
                arguments={"left": 2, "right": 3},
            )
        self.assertTrue(self.context.cancellation_requested)
        self.assertEqual(calls, [])

    def test_duplicate_execution_id_never_reinvokes_handler(self):
        calls = []
        self.gateway.register_operation(
            operation_id="calculator.add",
            action="tool.calculate",
            resource="calculator:add",
            budget=AgentResourceBudget(1, 1, 0, 0),
            handler=lambda left, right: calls.append(left + right) or left + right,
        )
        self.gateway.seal()
        kwargs = dict(
            operation_id="calculator.add",
            execution_id="gateway:replay",
            context=self.context,
            principal=self.principal,
            arguments={"left": 4, "right": 6},
        )
        self.assertEqual(self._execute(**kwargs), 10)
        with self.assertRaisesRegex(SecureExecutionError, "duplicate or previously attempted"):
            self._execute(**kwargs)
        self.assertEqual(calls, [10])
        self.assertEqual(self.gateway.execution_status("gateway:replay"), "completed")

    def test_uncertain_execution_is_not_replayed(self):
        calls = []
        self.gateway.register_operation(
            operation_id="calculator.add",
            action="tool.calculate",
            resource="calculator:add",
            budget=AgentResourceBudget(1, 1, 0, 0),
            handler=lambda left, right: calls.append(left + right) or (_ for _ in ()).throw(
                RuntimeError("provider response lost")
            ),
        )
        self.gateway.seal()
        kwargs = dict(
            operation_id="calculator.add",
            execution_id="gateway:uncertain",
            context=self.context,
            principal=self.principal,
            arguments={"left": 4, "right": 6},
        )
        with self.assertRaisesRegex(RuntimeError, "provider response lost"):
            self._execute(**kwargs)
        self.assertEqual(self.gateway.execution_status("gateway:uncertain"), "uncertain")
        with self.assertRaises(SecureExecutionError):
            self._execute(**kwargs)
        self.assertEqual(calls, [10])

    def test_execution_id_collision_with_changed_arguments_is_denied(self):
        calls = []
        self.gateway.register_operation(
            operation_id="calculator.add",
            action="tool.calculate",
            resource="calculator:add",
            budget=AgentResourceBudget(1, 1, 0, 0),
            handler=lambda left, right: calls.append(left + right) or left + right,
        )
        self.gateway.seal()
        base = dict(
            operation_id="calculator.add",
            execution_id="gateway:collision",
            context=self.context,
            principal=self.principal,
        )
        self._execute(**base, arguments={"left": 1, "right": 2})
        with self.assertRaisesRegex(SecureExecutionError, "execution ID collision"):
            self._execute(**base, arguments={"left": 9, "right": 9})
        self.assertEqual(calls, [3])

    def test_unregistered_operation_is_denied(self):
        self.gateway.register_operation(
            operation_id="calculator.add",
            action="tool.calculate",
            resource="calculator:add",
            budget=AgentResourceBudget(1, 1, 0, 0),
            handler=lambda left, right: left + right,
        )
        self.gateway.seal()
        with self.assertRaisesRegex(SecureExecutionError, "not registered"):
            self._execute(
                operation_id="filesystem.delete",
                execution_id="gateway:unknown",
                context=self.context,
                principal=self.principal,
                arguments={},
            )

    def test_registry_cannot_change_after_seal(self):
        self.gateway.register_operation(
            operation_id="calculator.add",
            action="tool.calculate",
            resource="calculator:add",
            budget=AgentResourceBudget(1, 1, 0, 0),
            handler=lambda left, right: left + right,
        )
        self.gateway.seal()
        with self.assertRaisesRegex(SecureExecutionError, "sealed"):
            self.gateway.register_operation(
                operation_id="danger",
                action="tool.calculate",
                resource="calculator:add",
                budget=AgentResourceBudget(1, 1, 0, 0),
                handler=lambda: "no",
            )

    def test_non_json_arguments_are_rejected_before_execution(self):
        self.gateway.register_operation(
            operation_id="calculator.add",
            action="tool.calculate",
            resource="calculator:add",
            budget=AgentResourceBudget(1, 1, 0, 0),
            handler=lambda left: left,
        )
        self.gateway.seal()
        with self.assertRaisesRegex(PermissionError, "canonical JSON"):
            self._execute(
                operation_id="calculator.add",
                execution_id="gateway:opaque",
                context=self.context,
                principal=self.principal,
                arguments={"opaque": object()},
            )


    def test_revoked_authority_after_envelope_issue_blocks_dispatch(self):
        calls = []
        self.gateway.register_operation(
            operation_id="calculator.add",
            action="tool.calculate",
            resource="calculator:add",
            budget=AgentResourceBudget(1, 1, 0, 0),
            handler=lambda left, right: calls.append(left + right) or left + right,
        )
        self.gateway.seal()
        self.gateway.bind_agent_capability_service(
            service=self.capability_service,
            principal=self.principal,
            session_registry=self.session_registry,
            session_id="runtime-session",
        )
        envelope = self.capability_service.issue_execution_envelope(
            agent=self.agent,
            capability_token=self.capability_token,
            task_id="task:gateway",
            delegation_token=None,
            orchestration_id=self.context.orchestration_id,
            operation_id="calculator.add",
            arguments={"left": 7, "right": 8},
            capability_resource="calculator:add",
        )

        # Revoke after the one-use envelope exists but before the Gateway
        # consumes it. Live policy must be checked again at dispatch time.
        self.security.revoke_authority(
            principal_id=self.principal.principal_id,
            action="agent.execute",
            resource="calculator:add",
            reason="revoke_after_envelope_issue",
        )
        with self.assertRaisesRegex(
            SecureExecutionError, "Runtime invocation envelope verification failed"
        ):
            self.gateway.execute(
                operation_id="calculator.add",
                execution_id="gateway:revoked-before-dispatch",
                context=self.context,
                principal=self.principal,
                arguments={"left": 7, "right": 8},
                invocation_envelope=envelope,
                agent=self.agent,
            )

        self.assertEqual(calls, [])
        self.assertIsNone(
            self.gateway.execution_status("gateway:revoked-before-dispatch")
        )


    def test_control_plane_invalidation_burns_all_pending_envelopes(self):
        self.gateway.register_operation(
            operation_id="calculator.add",
            action="tool.calculate",
            resource="calculator:add",
            budget=AgentResourceBudget(1, 1, 0, 0),
            handler=lambda left, right: left + right,
        )
        self.gateway.seal()
        self.gateway.bind_agent_capability_service(
            service=self.capability_service,
            principal=self.principal,
            session_registry=self.session_registry,
            session_id="runtime-session",
        )
        envelopes = [
            self.capability_service.issue_execution_envelope(
                agent=self.agent,
                capability_token=self.capability_token,
                task_id="task:gateway",
                delegation_token=None,
                orchestration_id=self.context.orchestration_id,
                operation_id="calculator.add",
                arguments={"left": value, "right": 1},
                capability_resource="calculator:add",
            )
            for value in (10, 20)
        ]

        self.assertEqual(
            self.capability_service.invalidate_pending_invocations(
                reason="runtime_session_revoked"
            ),
            2,
        )
        self.assertEqual(
            self.capability_service.invalidate_pending_invocations(
                reason="repeated_session_revocation"
            ),
            0,
        )
        for index, (envelope, value) in enumerate(zip(envelopes, (10, 20))):
            with self.assertRaisesRegex(
                SecureExecutionError, "Runtime invocation envelope verification failed"
            ):
                self.gateway.execute(
                    operation_id="calculator.add",
                    execution_id=f"gateway:invalidated:{index}",
                    context=self.context,
                    principal=self.principal,
                    arguments={"left": value, "right": 1},
                    invocation_envelope=envelope,
                    agent=self.agent,
                )
            self.assertIsNone(
                self.gateway.execution_status(f"gateway:invalidated:{index}")
            )


if __name__ == "__main__":
    unittest.main()
