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


if __name__ == "__main__":
    unittest.main()
