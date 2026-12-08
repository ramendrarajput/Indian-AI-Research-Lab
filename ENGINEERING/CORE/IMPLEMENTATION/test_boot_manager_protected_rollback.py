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
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import Principal, SecurityManager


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
            "principal:boot-rollback", frozenset({"runtime.execute"}), True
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
            security_manager=SecurityManager(),
        )


    def test_successful_protected_boot_then_shutdown_revokes_session(self):
        with (
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.StartupSequence") as startup,
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.Orchestrator.from_runtime_context") as orchestrator_factory,
            patch("ENGINEERING.CORE.IMPLEMENTATION.boot_manager.ShutdownSequence") as shutdown,
        ):
            startup.return_value.execute.return_value = None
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
        self.assertEqual(self.manager.context.runtime_kernel.state.name, "INITIALIZED")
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
            startup.return_value.execute.side_effect = lambda: self.manager.context.security_manager.initialize()
            with self.assertRaisesRegex(RuntimeError, "simulated security binding failure"):
                self.manager.boot()

        self.assertFalse(self.registry.is_active(
            session_id=self.lease.session_id,
            principal_id=self.principal.principal_id,
        ))
        self.assertFalse(self.manager.context.runtime_kernel.is_running)


if __name__ == "__main__":
    unittest.main()
