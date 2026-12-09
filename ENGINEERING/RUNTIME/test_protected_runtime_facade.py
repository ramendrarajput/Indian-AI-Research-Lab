"""Compatibility tests for the public Runtime protected-bootstrap facade."""

import unittest
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import Ed25519SnapshotVerifier
from ENGINEERING.CORE.IMPLEMENTATION.agent_capability import AgentCapabilityAuthority
from ENGINEERING.CORE.IMPLEMENTATION.runtime_session_registry import (
    RuntimeSessionLease, RuntimeSessionRegistry,
)
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import Principal, PolicyRule, SecurityManager
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ENGINEERING.RUNTIME.runtime import Runtime


class ProtectedRuntimeFacadeTests(unittest.TestCase):
    def setUp(self):
        self.context = SimpleNamespace(
            runtime_kernel=SimpleNamespace(is_running=True, start=Mock()),
        )
        self.manager = Mock()
        self.manager.runtime = self.context
        self.runtime = Runtime(protected_boot_manager=self.manager)

    def test_boot_delegates_to_protected_boot_manager_and_returns_core_context(self):
        result = self.runtime.boot()

        self.manager.boot.assert_called_once_with()
        self.assertIs(result, self.context)
        self.assertTrue(self.runtime._protected_booted)

    def test_start_is_compatibility_noop_when_boot_manager_already_started_kernel(self):
        self.runtime.boot()

        self.runtime.start()

        self.context.runtime_kernel.start.assert_not_called()

    def test_execute_routes_only_through_boot_manager_security_gate(self):
        self.runtime.boot()
        agent = SimpleNamespace(identity=SimpleNamespace(uid="agent:facade"))
        self.runtime.register_agent(agent)
        expected = {"result": "delegated"}
        self.manager.execute_agent.return_value = expected

        result = self.runtime.execute(
            agent=agent, observation={"x": 1}, objective="test",
        )

        self.manager.execute_agent.assert_called_once_with(
            agent=agent, observation={"x": 1}, objective="test",
        )
        self.assertIs(result, expected)

    def test_unregistered_agent_is_rejected_before_security_dispatch(self):
        self.runtime.boot()
        agent = SimpleNamespace(identity=SimpleNamespace(uid="agent:unregistered"))

        with self.assertRaisesRegex(PermissionError, "exact registered Agent instance"):
            self.runtime.execute(agent=agent, observation=None, objective="test")
        self.manager.execute_agent.assert_not_called()

    def test_execute_before_protected_boot_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "must be booted"):
            self.runtime.execute(agent=object(), observation=None, objective=None)
        self.manager.execute_agent.assert_not_called()

    def test_shutdown_delegates_to_boot_manager(self):
        self.runtime.boot()
        with patch("ENGINEERING.RUNTIME.runtime.runtime_metadata.record_shutdown") as record:
            self.runtime.shutdown()

        self.manager.shutdown.assert_called_once_with()
        record.assert_called_once_with()
        self.assertFalse(self.runtime._protected_booted)

    def test_factory_constructs_protected_boot_manager_from_trusted_inputs(self):
        with patch("ENGINEERING.RUNTIME.runtime.BootManager") as boot_manager:
            instance = Runtime.from_protected_bootstrap(
                session_registry=object(), execution_resource="resource:test",
            )

        boot_manager.assert_called_once_with(
            session_registry=unittest.mock.ANY,
            execution_resource="resource:test",
        )
        self.assertIs(instance._protected_boot_manager, boot_manager.return_value)

    def _signed_bootstrap_inputs(self, directory, *, allow_execution=True):
        now = 1_800_000_000
        private_key = Ed25519PrivateKey.generate()
        public_key = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        registry = RuntimeSessionRegistry(
            issuer="brahma-public-runtime-test",
            database=Path(directory) / "runtime_sessions.sqlite3",
            signature_verifier=Ed25519SnapshotVerifier(public_key),
            clock=lambda: now,
            maximum_lifetime_seconds=600,
        )
        principal = Principal(
            "principal:public-runtime-test",
            frozenset({"agent.execute"}),
            authenticated=True,
        )
        lease = RuntimeSessionLease(
            issuer="brahma-public-runtime-test",
            session_id="session:public-runtime-test",
            principal_id=principal.principal_id,
            issued_at=now - 1,
            expires_at=now + 300,
            authority_epoch=registry.initialize_principal(
                principal_id=principal.principal_id
            ),
            contract_version=2,
        )
        signature = private_key.sign(lease.canonical_bytes())
        rules = (
            [PolicyRule(
                principal_id=principal.principal_id,
                action="agent.execute",
                resource="resource:public-runtime-test",
            )]
            if allow_execution else []
        )
        return {
            "session_registry": registry,
            "session_lease": lease,
            "session_signature": signature,
            "authenticated_principal": principal,
            "capability_authority": AgentCapabilityAuthority(secret=b"p" * 32),
            "execution_resource": "resource:public-runtime-test",
            "security_manager": SecurityManager(rules=rules),
        }, registry, principal

    def test_real_signed_bootstrap_executes_registered_agent_and_revokes_on_shutdown(self):
        with tempfile.TemporaryDirectory() as directory:
            inputs, registry, principal = self._signed_bootstrap_inputs(directory)
            runtime = Runtime.from_protected_bootstrap(**inputs)
            runtime.boot()
            agent = _FacadeTestAgent("agent:public-facade")
            runtime.register_agent(agent)

            result = runtime.execute(
                agent=agent,
                observation={"input": "hello"},
                objective="respond",
            )

            self.assertEqual(result.execution, {"ok": True})
            self.assertEqual(agent.execution_calls, 1)
            session_id = runtime.context.metadata.session_id
            self.assertTrue(registry.is_active(
                session_id=session_id, principal_id=principal.principal_id,
            ))

            runtime.shutdown()
            self.assertFalse(registry.is_active(
                session_id=session_id, principal_id=principal.principal_id,
            ))

    def test_public_facade_policy_denial_never_enters_agent_executor(self):
        with tempfile.TemporaryDirectory() as directory:
            inputs, _, _ = self._signed_bootstrap_inputs(
                directory, allow_execution=False,
            )
            runtime = Runtime.from_protected_bootstrap(**inputs)
            runtime.boot()
            agent = _FacadeTestAgent("agent:policy-denied")
            runtime.register_agent(agent)

            with self.assertRaisesRegex(PermissionError, "SAEL denied"):
                runtime.execute(
                    agent=agent,
                    observation={"input": "hello"},
                    objective="respond",
                )

            self.assertEqual(agent.execution_calls, 0)
            runtime.shutdown()

    def test_public_facade_rejects_unregistered_agent_before_capability_issuance(self):
        with tempfile.TemporaryDirectory() as directory:
            inputs, _, _ = self._signed_bootstrap_inputs(directory)
            runtime = Runtime.from_protected_bootstrap(**inputs)
            runtime.boot()
            agent = _FacadeTestAgent("agent:not-registered")

            with self.assertRaisesRegex(PermissionError, "exact registered Agent instance"):
                runtime.execute(
                    agent=agent,
                    observation=None,
                    objective="respond",
                )

            runtime.shutdown()

    def test_legacy_runtime_path_remains_default(self):
        runtime = Runtime()
        self.assertIsNone(runtime._protected_boot_manager)


class _FacadeTestAgent:
    def __init__(self, uid):
        self.identity = type("Identity", (), {"uid": uid})()
        self.execution_calls = 0

    def reason(self, **kwargs):
        return {"reasoning": "facade integration"}

    def plan(self, **kwargs):
        return {"plan": "facade integration"}

    def execute(self, **kwargs):
        self.execution_calls += 1
        return {"ok": True}

    def reflect(self, **kwargs):
        return {"reflection": "facade integration"}

    def learn(self, **kwargs):
        return {"learning": "facade integration"}


if __name__ == "__main__":
    unittest.main()
