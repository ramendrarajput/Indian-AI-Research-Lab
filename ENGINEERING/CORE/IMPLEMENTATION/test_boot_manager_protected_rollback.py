"""Protected BootManager startup-failure rollback with real signed session registry."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import Ed25519SnapshotVerifier
from ENGINEERING.CORE.IMPLEMENTATION.agent_capability import AgentCapabilityAuthority
from ENGINEERING.CORE.IMPLEMENTATION.boot_manager import BootManager
from ENGINEERING.CORE.IMPLEMENTATION.runtime_session_registry import RuntimeSessionLeaseIssuer, RuntimeSessionRegistry
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import Principal, PolicyRule, SecurityManager
from ENGINEERING.CORE.IMPLEMENTATION.startup_sequence import StartupSequence as RealStartupSequence


class Signer:
    def __init__(self, key):
        self.key = key
    def sign(self, payload):
        return self.key.sign(payload)


class ProtectedBootManagerRollbackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = 1_800_000_000
        self.key = Ed25519PrivateKey.generate()
        public_key = self.key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.database = str(Path(self.temp.name) / "runtime-authority.sqlite3")
        self.registry = RuntimeSessionRegistry(
            issuer="brahma-control-plane",
            database=self.database,
            signature_verifier=Ed25519SnapshotVerifier(public_key),
            clock=lambda: self.now,
        )
        self.principal = Principal(
            "principal:boot-rollback", frozenset({"runtime.execute", "agent.execute"}), True
        )
        self.lease_issuer = RuntimeSessionLeaseIssuer(
            issuer="brahma-control-plane",
            registry=self.registry,
            signer=Signer(self.key),
            clock=lambda: self.now,
        )
        self.lease, self.signature = self.lease_issuer.issue(
            session_id="boot-rollback-session",
            principal_id=self.principal.principal_id,
            lifetime_seconds=300,
        )
        self.manager = BootManager(
            session_registry=self.registry,
            session_lease=self.lease,
            session_signature=self.signature,
            authenticated_principal=self.principal,
            capability_authority=AgentCapabilityAuthority(secret=b"c" * 32),
            execution_resource="brahma:runtime:primary",
            security_manager=SecurityManager(rules=[PolicyRule(
                principal_id=self.principal.principal_id,
                action="agent.execute",
                resource="brahma:runtime:primary",
            )]),
        )





    def test_live_policy_revocation_denies_next_agent_dispatch(self):
        agent = type("Agent", (), {
            "identity": type("Identity", (), {"uid": "agent:policy-revoked"})()
        })()
        with (
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.StartupSequence") as startup,
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.Orchestrator.from_runtime_context") as factory,
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.ShutdownSequence"),
        ):
            startup.return_value.execute.side_effect = lambda: RealStartupSequence(self.manager.context).execute()
            factory.return_value = type("OrchestratorStub", (), {
                "initialize": lambda self, **kwargs: None,
                "execute_pipeline": lambda self, *args, **kwargs: {"executed": True},
            })()
            self.manager.boot()
            self.manager.context.security_manager.revoke_authority(
                principal_id=self.principal.principal_id,
                action="agent.execute",
                resource="brahma:runtime:primary",
                reason="test_policy_revocation",
            )
            with self.assertRaises(PermissionError):
                self.manager.execute_agent(
                    agent=agent, observation={}, objective="must be denied"
                )

    def test_revoked_session_denies_protected_agent_dispatch(self):
        agent = type("Agent", (), {
            "identity": type("Identity", (), {"uid": "agent:revoked-session"})()
        })()
        with (
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.StartupSequence") as startup,
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.Orchestrator.from_runtime_context") as factory,
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.ShutdownSequence"),
        ):
            startup.return_value.execute.side_effect = lambda: RealStartupSequence(self.manager.context).execute()
            factory.return_value = type("OrchestratorStub", (), {
                "initialize": lambda self, **kwargs: None,
                "execute_pipeline": lambda self, *args, **kwargs: {"unexpected": True},
            })()
            self.manager.boot()
            self.registry.revoke(session_id=self.lease.session_id, reason="test_revocation")
            with self.assertRaises(PermissionError):
                self.manager.execute_agent(agent=agent, observation={}, objective="denied")
            self.assertFalse(self.registry.is_active(
                session_id=self.lease.session_id,
                principal_id=self.principal.principal_id,
            ))

    def test_capability_verification_scope_mismatch_denies_dispatch(self):
        agent = type("Agent", (), {
            "identity": type("Identity", (), {"uid": "agent:scope-mismatch"})()
        })()
        class RejectingOrchestrator:
            def initialize(self, **kwargs):
                pass
            def execute_pipeline(self, received_agent, *, capability_token=None):
                context.agent_capability_service.verify_for_use(
                    capability_token,
                    agent_id=received_agent.identity.uid,
                    action="agent.execute",
                    resource="brahma:runtime:other",
                )
                return {"unexpected": True}

        with (
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.StartupSequence") as startup,
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.Orchestrator.from_runtime_context") as factory,
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.ShutdownSequence"),
        ):
            startup.return_value.execute.side_effect = lambda: RealStartupSequence(self.manager.context).execute()
            factory.side_effect = lambda runtime_context, **kwargs: RejectingOrchestrator()
            self.manager.boot()
            context = self.manager.context
            with self.assertRaises(PermissionError):
                self.manager.execute_agent(agent=agent, observation={}, objective="scope mismatch")

    def test_protected_agent_dispatch_uses_runtime_capability_then_shutdown_revokes(self):
        agent = type("Agent", (), {
            "identity": type("Identity", (), {"uid": "agent:protected-test"})()
        })()
        dispatch_results = []

        class OrchestratorStub:
            def initialize(self, *, observation, objective):
                self.observation = observation
                self.objective = objective

            def execute_pipeline(self, received_agent, *, capability_token=None):
                self.asserted_agent = received_agent
                context.agent_capability_service.verify_for_use(
                    capability_token,
                    agent_id=received_agent.identity.uid,
                    action="agent.execute",
                    resource="brahma:runtime:primary",
                )
                dispatch_results.append((received_agent, bool(capability_token)))
                return {"executed": True}

        with (
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.StartupSequence") as startup,
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.Orchestrator.from_runtime_context") as factory,
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.ShutdownSequence"),
        ):
            startup.return_value.execute.side_effect = lambda: RealStartupSequence(self.manager.context).execute()
            factory.side_effect = lambda runtime_context, **kwargs: OrchestratorStub()
            self.manager.boot()
            context = self.manager.context
            result = self.manager.execute_agent(
                agent=agent, observation={"input": "safe"}, objective="test objective"
            )
            self.assertEqual(result, {"executed": True})
            self.assertEqual(dispatch_results, [(agent, True)])
            self.assertTrue(self.registry.is_active(
                session_id=self.lease.session_id,
                principal_id=self.principal.principal_id,
            ))
            self.manager.shutdown()

        self.assertFalse(self.registry.is_active(
            session_id=self.lease.session_id,
            principal_id=self.principal.principal_id,
        ))
        with self.assertRaises(PermissionError):
            context.agent_capability_service.issue(
                agent_id=agent.identity.uid,
                action="agent.execute",
                resource="brahma:runtime:primary",
            )


    def test_successful_protected_boot_then_shutdown_revokes_session(self):
        with (
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.StartupSequence") as startup,
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.Orchestrator.from_runtime_context") as orchestrator_factory,
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.ShutdownSequence") as shutdown,
        ):
            startup.return_value.execute.side_effect = lambda: RealStartupSequence(self.manager.context).execute()
            orchestrator_factory.return_value = object()
            self.manager.boot()

            self.assertTrue(self.registry.is_active(
                session_id=self.lease.session_id,
                principal_id=self.principal.principal_id,
            ))
            self.assertTrue(self.manager.context.runtime_kernel.is_running)

            self.manager.shutdown()

        self.assertFalse(self.registry.is_active(
            session_id=self.lease.session_id,
            principal_id=self.principal.principal_id,
        ))
        self.assertFalse(self.manager.context.runtime_kernel.is_running)
        shutdown.return_value.execute.assert_called_once()


    def test_startup_failure_revokes_registered_session_and_never_starts_kernel(self):
        with patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.StartupSequence") as startup, \
             patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.ShutdownSequence") as shutdown:
            startup.return_value.execute.side_effect = RuntimeError("simulated startup sequence failure")
            with self.assertRaisesRegex(RuntimeError, "simulated startup sequence failure"):
                self.manager.boot()
            shutdown.return_value.execute.assert_called_once()

        self.assertFalse(self.registry.is_active(
            session_id=self.lease.session_id,
            principal_id=self.principal.principal_id,
        ))
        self.assertEqual(self.manager.context.runtime_kernel.state.name, "CREATED")
        self.assertFalse(self.manager.context.runtime_kernel.is_running)

    def test_security_binding_failure_revokes_session_before_kernel_start(self):
        with (
            patch(
                "ENGINEERING.CORE.IMPLEMENTATION.boot_manager.Orchestrator.from_runtime_context",
                side_effect=RuntimeError("simulated security binding failure"),
            ),
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.StartupSequence") as startup,
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.ShutdownSequence"),
        ):
            startup.return_value.execute.side_effect = lambda: RealStartupSequence(self.manager.context).execute()
            with self.assertRaisesRegex(RuntimeError, "simulated security binding failure"):
                self.manager.boot()

        self.assertFalse(self.registry.is_active(
            session_id=self.lease.session_id,
            principal_id=self.principal.principal_id,
        ))
        self.assertFalse(self.manager.context.runtime_kernel.is_running)


if __name__ == "__main__":
    unittest.main()
