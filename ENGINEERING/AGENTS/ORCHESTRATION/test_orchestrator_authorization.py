"""Tests for the orchestrator's execution authorization boundary."""

import unittest

from ENGINEERING.AGENTS.ORCHESTRATION.orchestrator import Orchestrator


class FakeAgent:
    def __init__(self):
        self.executed = False

    def reason(self, **kwargs):
        return {"understanding": "test"}

    def plan(self, **kwargs):
        return {"steps": ["safe-test-step"]}

    def execute(self, **kwargs):
        self.executed = True
        return {"result": "ok"}

    def reflect(self, **kwargs):
        return {"reflection": "done"}

    def learn(self, **kwargs):
        return {"learned": True}


class ExecutionAuthorizationTests(unittest.TestCase):
    def test_missing_authorizer_denies_execution(self):
        agent = FakeAgent()
        orchestrator = Orchestrator()
        orchestrator.initialize(observation="test", objective="test")

        with self.assertRaises(PermissionError):
            orchestrator.execute_pipeline(agent)

        self.assertFalse(agent.executed)

    def test_explicit_authorization_allows_execution(self):
        agent = FakeAgent()
        calls = []

        def authorize(**kwargs):
            calls.append(kwargs)
            return True

        orchestrator = Orchestrator(execution_authorizer=authorize)
        orchestrator.initialize(observation="test", objective="test")
        result = orchestrator.execute_pipeline(agent)

        self.assertTrue(agent.executed)
        # Initial authorization plus before/after execution checkpoint checks.
        self.assertEqual(len(calls), 3)
        self.assertIsNotNone(result.execution)


    def test_runtime_gateway_dispatches_structured_plan_without_agent_execute(self):
        from ENGINEERING.CORE.IMPLEMENTATION.security_manager import Principal

        class PlannedAgent(FakeAgent):
            def plan(self, **kwargs):
                return {"operation_id": "calculator.add", "arguments": {"left": 2, "right": 3}}

        class Gateway:
            def __init__(self):
                self.calls = []
                self.bound_service = None
            def is_bound_to_agent_capability_service(self, service):
                return self.bound_service is service
            def execute(self, **kwargs):
                self.calls.append(kwargs)
                return 5

        from types import SimpleNamespace

        class CapabilityService:
            delegation_enabled = False
            def assert_registered_agent(self, candidate):
                if candidate is not agent:
                    raise PermissionError("unregistered Agent")
                return candidate.identity.uid
            def verify_for_use(self, token, *, agent, **scope):
                if token != "capability:signed" or agent is not candidate_agent:
                    raise PermissionError("invalid capability")
                if scope["task_id"] != "task:one":
                    raise PermissionError("invalid task scope")
                return True
            def issue_execution_envelope(self, **kwargs):
                if kwargs["agent"] is not candidate_agent:
                    raise PermissionError("invalid envelope Agent")
                if kwargs["capability_resource"] != "task:calculator":
                    raise PermissionError("invalid envelope resource")
                return {"test_envelope": True, "operation_id": kwargs["operation_id"]}

        agent = PlannedAgent()
        agent.identity = SimpleNamespace(uid="agent:planned-test")
        candidate_agent = agent
        gateway = Gateway()
        capability_service = CapabilityService()
        gateway.bound_service = capability_service
        principal = Principal("principal:runtime", frozenset({"tool.calculate"}), authenticated=True)
        orchestrator = Orchestrator(
            execution_authorizer=lambda **kwargs: True,
            runtime_execution_gateway=gateway,
            execution_principal=principal,
            agent_capability_service=capability_service,
            capability_resource="task:calculator",
        )
        orchestrator.initialize(observation="test", objective="calculate")
        result = orchestrator.execute_pipeline(
            agent, capability_token="capability:signed", task_id="task:one"
        )
        self.assertEqual(result.execution, 5)
        self.assertFalse(agent.executed)
        self.assertEqual(len(gateway.calls), 1)
        self.assertEqual(gateway.calls[0]["operation_id"], "calculator.add")
        self.assertEqual(gateway.calls[0]["arguments"], {"left": 2, "right": 3})
        self.assertIs(gateway.calls[0]["principal"], principal)
        self.assertEqual(gateway.calls[0]["invocation_envelope"], {"test_envelope": True, "operation_id": "calculator.add"})
        self.assertIs(gateway.calls[0]["agent"], agent)

    def test_runtime_gateway_rejects_unstructured_agent_plan(self):
        from ENGINEERING.CORE.IMPLEMENTATION.security_manager import Principal
        class Gateway:
            def execute(self, **kwargs):
                raise AssertionError("gateway must not receive malformed plans")
        agent = FakeAgent()
        orchestrator = Orchestrator(
            execution_authorizer=lambda **kwargs: True,
            runtime_execution_gateway=Gateway(),
            execution_principal=Principal("principal:runtime", frozenset(), authenticated=True),
        )
        orchestrator.initialize(observation="test", objective="test")
        with self.assertRaisesRegex(PermissionError, "structured plan mapping"):
            orchestrator.execute_pipeline(agent)
        self.assertFalse(agent.executed)

    def test_delegation_token_is_forwarded_at_every_execution_checkpoint(self):
        from types import SimpleNamespace

        class DelegationCapabilityService:
            delegation_enabled = True

            def __init__(self):
                self.verified = []
                self.registered = []

            def assert_registered_agent(self, agent):
                self.registered.append(agent)
                return agent.identity.uid

            def verify_for_use(self, token, **scope):
                self.verified.append((token, dict(scope)))
                return True

        agent = FakeAgent()
        agent.identity = SimpleNamespace(uid="agent:child")
        capability_service = DelegationCapabilityService()
        orchestrator = Orchestrator(
            execution_authorizer=lambda **kwargs: True,
            agent_capability_service=capability_service,
            capability_action="agent.execute",
            capability_resource="task:resource",
        )
        orchestrator.initialize(observation="test", objective="test")
        orchestrator.execute_pipeline(
            agent, capability_token="capability:signed",
            task_id="task:one", delegation_token="delegation:signed",
        )
        self.assertTrue(agent.executed)
        self.assertEqual(len(capability_service.verified), 3)
        for token, scope in capability_service.verified:
            self.assertEqual(token, "capability:signed")
            self.assertEqual(scope["delegation_token"], "delegation:signed")
            self.assertEqual(scope["task_id"], "task:one")
            self.assertEqual(scope["agent_id"], "agent:child")
        self.assertEqual(len(capability_service.registered), 3)

    def test_delegated_execution_without_grant_fails_before_agent_execute(self):
        from types import SimpleNamespace

        class DelegationCapabilityService:
            delegation_enabled = True

            def assert_registered_agent(self, agent):
                return agent.identity.uid

            def verify_for_use(self, token, **scope):
                raise AssertionError("must not reach capability verifier without grant")

        agent = FakeAgent()
        agent.identity = SimpleNamespace(uid="agent:child")
        orchestrator = Orchestrator(
            execution_authorizer=lambda **kwargs: True,
            agent_capability_service=DelegationCapabilityService(),
            capability_resource="task:resource",
        )
        orchestrator.initialize(observation="test", objective="test")
        with self.assertRaisesRegex(PermissionError, "signed delegation grant is required"):
            orchestrator.execute_pipeline(
                agent, capability_token="capability:signed", task_id="task:one"
            )
        self.assertFalse(agent.executed)

    def test_runtime_factory_requires_authenticated_principal_and_session_registry(self):
        from types import SimpleNamespace
        from ENGINEERING.CORE.IMPLEMENTATION.security_manager import Principal

        principal = Principal("agent:standalone", frozenset({"agent.execute"}), authenticated=True)
        runtime = SimpleNamespace(
            security_manager=object(),
            metadata=SimpleNamespace(session_id="session-standalone"),
            authenticated_principal=principal,
            session_registry=None,
        )
        with self.assertRaisesRegex(RuntimeError, "session registry is required"):
            Orchestrator.from_runtime_context(
                runtime, principal=principal, resource="standalone"
            )

    def test_runtime_factory_checks_session_before_binding(self):
        from types import SimpleNamespace
        from ENGINEERING.CORE.IMPLEMENTATION.security_manager import Principal

        principal = Principal("agent:standalone", frozenset({"agent.execute"}), authenticated=True)

        class RevokedRegistry:
            def assert_active(self, *, session_id, principal_id):
                self.arguments = (session_id, principal_id)
                raise PermissionError("Runtime session revoked")

        registry = RevokedRegistry()
        runtime = SimpleNamespace(
            security_manager=object(),
            metadata=SimpleNamespace(session_id="session-standalone"),
            authenticated_principal=principal,
            session_registry=registry,
        )
        with self.assertRaisesRegex(PermissionError, "Runtime session revoked"):
            Orchestrator.from_runtime_context(
                runtime, principal=principal, resource="standalone"
            )
        self.assertEqual(
            registry.arguments, ("session-standalone", "agent:standalone")
        )

    def test_non_true_authorization_denies_execution(self):
        agent = FakeAgent()
        orchestrator = Orchestrator(
            execution_authorizer=lambda **kwargs: "yes"
        )
        orchestrator.initialize(observation="test", objective="test")

        with self.assertRaises(PermissionError):
            orchestrator.execute_pipeline(agent)

        self.assertFalse(agent.executed)

    def test_authorizer_exception_denies_execution(self):
        agent = FakeAgent()

        def broken_authorizer(**kwargs):
            raise RuntimeError("policy service unavailable")

        orchestrator = Orchestrator(
            execution_authorizer=broken_authorizer
        )
        orchestrator.initialize(observation="test", objective="test")

        with self.assertRaises(PermissionError):
            orchestrator.execute_pipeline(agent)

        self.assertFalse(agent.executed)


    def test_emergency_stop_blocks_execution_before_agent_execute(self):
        from ENGINEERING.AGENTS.ORCHESTRATION.emergency_stop_controller import EmergencyStopController
        agent = FakeAgent()
        allow = lambda **kwargs: True
        controller = EmergencyStopController(authorize_stop=allow, authorize_resume=allow)
        orchestrator = Orchestrator(
            execution_authorizer=lambda **kwargs: True,
            emergency_stop_controller=controller,
        )
        orchestrator.initialize(observation="test", objective="test")
        controller.request_stop(
            orchestration_id=orchestrator.context.orchestration_id,
            reason="operator emergency stop",
        )
        with self.assertRaises(PermissionError):
            orchestrator.execute_pipeline(agent)
        self.assertFalse(agent.executed)

    def test_emergency_stop_checkpoint_revocation_cancels_during_execution(self):
        from ENGINEERING.AGENTS.ORCHESTRATION.emergency_stop_controller import EmergencyStopController
        allow = lambda **kwargs: True
        controller = EmergencyStopController(authorize_stop=allow, authorize_resume=allow)
        orchestrator = Orchestrator(
            execution_authorizer=lambda **kwargs: True,
            emergency_stop_controller=controller,
        )
        class StoppingAgent(FakeAgent):
            def execute(self, **kwargs):
                self.executed = True
                controller.request_stop(
                    orchestration_id=orchestrator.context.orchestration_id,
                    reason="stop during execution",
                )
                return {"result": "must be cancelled at post-execution checkpoint"}
        agent = StoppingAgent()
        orchestrator.initialize(observation="test", objective="test")
        with self.assertRaises(InterruptedError):
            orchestrator.execute_pipeline(agent)
        self.assertTrue(agent.executed)


if __name__ == "__main__":
    unittest.main()
