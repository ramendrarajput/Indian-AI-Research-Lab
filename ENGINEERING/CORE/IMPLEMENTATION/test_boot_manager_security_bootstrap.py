"""Protected Runtime bootstrap composition tests."""

import unittest
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ENGINEERING.AGENTS.ORCHESTRATION.authenticated_revocation import Ed25519SnapshotVerifier
from ENGINEERING.CORE.IMPLEMENTATION.agent_capability import AgentCapabilityAuthority
from ENGINEERING.CORE.IMPLEMENTATION.runtime_session_registry import (
    RuntimeSessionLease, RuntimeSessionRegistry, RuntimeAuditCheckpoint,
)
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import Principal, PolicyRule

from ENGINEERING.CORE.IMPLEMENTATION.boot_manager import BootManager
from ENGINEERING.CORE.IMPLEMENTATION.runtime_builder import RuntimeBuilder
from ENGINEERING.CORE.IMPLEMENTATION.security_manager import SecurityManager




class _ValidJournalCheckpointStore:
    def __init__(self, journal_store):
        self._journal_store = journal_store

    def verify_integrity(self):
        return None

    def load_latest(self):
        events = self._journal_store.events()
        return RuntimeAuditCheckpoint(
            chain_id=0,
            chain_hash=events[-1]["digest"] if events else "0" * 64,
            event_count=len(events),
            created_at=1_800_000_000,
            signature=b"test-signature",
            sequence_number=1,
            previous_checkpoint_hash="0" * 64,
            signing_key_id="test-key",
            signing_key_version=1,
        )

class _TestAuditKeyRegistry:
    def verify_checkpoint_signature(self, **kwargs):
        return None


class BootManagerSecurityBootstrapTests(unittest.TestCase):
    def _protected_manager(self, directory, *, allow_execution=True):
        now = 1_800_000_000
        private_key = Ed25519PrivateKey.generate()
        public_key = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        registry = RuntimeSessionRegistry(
            issuer="brahma-test-control-plane",
            database=Path(directory) / "sessions.sqlite3",
            signature_verifier=Ed25519SnapshotVerifier(public_key),
            clock=lambda: now,
            maximum_lifetime_seconds=600,
        )
        principal = Principal(
            "principal:test",
            frozenset({"agent.execute"}),
            authenticated=True,
        )
        lease = RuntimeSessionLease(
            issuer="brahma-test-control-plane",
            session_id="session:test",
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
                resource="resource:test",
            )]
            if allow_execution else []
        )
        policy = SecurityManager(rules=rules)
        return BootManager(
            session_registry=registry,
            session_lease=lease,
            session_signature=signature,
            authenticated_principal=principal,
            capability_authority=AgentCapabilityAuthority(secret=b"k" * 32),
            execution_resource="resource:test",
            security_manager=policy,
        ), registry, principal

    def test_signed_bootstrap_without_execution_gateway_denies_agent_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, registry, principal = self._protected_manager(directory)
            manager.boot()
            agent = _TestAgent("agent:trusted")
            with self.assertRaisesRegex(PermissionError, "execution gateway is not bound"):
                manager.execute_agent(
                    agent=agent, observation={"input": "hello"}, objective="respond",
                )
            self.assertEqual(agent.execution_calls, 0)
            session_id = manager.context.metadata.session_id
            self.assertTrue(registry.is_active(
                session_id=session_id, principal_id=principal.principal_id,
            ))
            manager.shutdown()
            self.assertFalse(registry.is_active(
                session_id=session_id, principal_id=principal.principal_id,
            ))

    def test_signed_bootstrap_denies_agent_when_policy_does_not_allow(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, registry, principal = self._protected_manager(
                directory, allow_execution=False,
            )
            manager.boot()
            agent = _TestAgent("agent:trusted")
            with self.assertRaisesRegex(PermissionError, "SAEL denied"):
                manager.execute_agent(
                    agent=agent, observation={"input": "hello"}, objective="respond",
                )
            self.assertEqual(agent.execution_calls, 0)
            manager.shutdown()

    def test_freshness_enforcement_requires_protected_bootstrap(self):
        with self.assertRaisesRegex(ValueError, "requires protected Runtime"):
            BootManager(require_checkpoint_freshness=True)

    def test_protected_freshness_mode_rejects_missing_dependencies_early(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, registry, principal = self._protected_manager(directory)
            with self.assertRaisesRegex(ValueError, "audit_checkpoint_store"):
                BootManager(
                    session_registry=manager._session_registry,
                    session_lease=manager._session_lease,
                    session_signature=manager._session_signature,
                    authenticated_principal=principal,
                    capability_authority=manager._capability_authority,
                    execution_resource=manager._execution_resource,
                    security_manager=manager._security_manager,
                    require_checkpoint_freshness=True,
                )

    def test_freshness_dependencies_are_passed_to_runtime_builder(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, _, _ = self._protected_manager(directory)
            marker = object()
            manager._audit_checkpoint_store = marker
            manager._audit_checkpoint_verifier = marker
            manager._audit_key_registry = marker
            manager._checkpoint_freshness_verifier = marker
            manager._timestamp_attestation_provider = marker
            manager._tsa_key_registry = marker
            manager._timestamp_nonce_replay_store = marker
            manager._require_checkpoint_freshness = True
            captured = {}
            class Builder:
                def build(self, **kwargs):
                    captured.update(kwargs)
                    return type("Context", (), {})()
            import ENGINEERING.CORE.IMPLEMENTATION.boot_manager as boot_module
            original = boot_module.RuntimeBuilder
            boot_module.RuntimeBuilder = Builder
            try:
                manager.boot()
            except Exception:
                # Runtime startup needs the full RuntimeContext contract; the builder
                # capture is the assertion target for this narrow delegation test.
                pass
            finally:
                boot_module.RuntimeBuilder = original
            self.assertIs(captured["audit_checkpoint_store"], marker)
            self.assertIs(captured["audit_checkpoint_verifier"], marker)
            self.assertIs(captured["audit_key_registry"], marker)
            self.assertIs(captured["checkpoint_freshness_verifier"], marker)
            self.assertIs(captured["timestamp_attestation_provider"], marker)
            self.assertIs(captured["tsa_key_registry"], marker)
            self.assertIs(captured["timestamp_nonce_replay_store"], marker)
            self.assertIs(captured["require_checkpoint_freshness"], True)

    def test_partial_protected_bootstrap_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Protected Runtime bootstrap requires"):
            BootManager(execution_resource="resource:protected")

    def test_protected_bootstrap_requires_injected_security_manager(self):
        # A security manager alone must activate protected mode and be required
        # with the rest of the deployment-owned bootstrap contract.
        with self.assertRaisesRegex(ValueError, "Protected Runtime bootstrap requires"):
            BootManager(security_manager=SecurityManager())

    def test_mandatory_emergency_stop_profile_rejects_missing_dependencies(self):
        with self.assertRaisesRegex(ValueError, "Protected production BootManager"):
            BootManager(require_emergency_stop=True)

    def test_mandatory_emergency_stop_profile_rejects_incomplete_pair(self):
        with self.assertRaisesRegex(ValueError, "must be supplied together"):
            BootManager(
                emergency_stop_store=object(),
                require_emergency_stop=True,
            )

    def test_mandatory_emergency_stop_denies_boot_when_global_stop_is_active(self):
        from ENGINEERING.AGENTS.ORCHESTRATION.durable_emergency_stop import SQLiteEmergencyStopStore
        from ENGINEERING.CORE.IMPLEMENTATION.agent_budget_ledger import SQLiteAgentBudgetLedger
        with tempfile.TemporaryDirectory() as directory:
            base, _, principal = self._protected_manager(directory)
            stop_store = SQLiteEmergencyStopStore(database=Path(directory) / "stop.sqlite3")
            ledger = SQLiteAgentBudgetLedger(database=Path(directory) / "budget.sqlite3")
            stop_store.set_state(scope="*", stopped=True, reason="test global stop")
            manager = BootManager(
                session_registry=base._session_registry,
                session_lease=base._session_lease,
                session_signature=base._session_signature,
                authenticated_principal=principal,
                capability_authority=base._capability_authority,
                execution_resource=base._execution_resource,
                security_manager=base._security_manager,
                emergency_stop_store=stop_store,
                agent_budget_ledger=ledger,
                emergency_stop_checkpoint_store=_ValidJournalCheckpointStore(stop_store),
                emergency_stop_key_registry=_TestAuditKeyRegistry(),
                require_emergency_stop=True,
            )
            with self.assertRaisesRegex(PermissionError, "Global Emergency Stop active"):
                manager.boot()
            self.assertIsNone(manager.context)

    def test_mandatory_emergency_stop_denies_boot_when_revocation_is_unresolved(self):
        from ENGINEERING.AGENTS.ORCHESTRATION.durable_emergency_stop import SQLiteEmergencyStopStore
        class FailingLedger:
            def revoke_subtree(self, *, grant_id):
                raise RuntimeError("simulated ledger outage")
        with tempfile.TemporaryDirectory() as directory:
            base, _, principal = self._protected_manager(directory)
            stop_store = SQLiteEmergencyStopStore(database=Path(directory) / "stop.sqlite3")
            stop_store.set_state(
                scope="orchestration:test", stopped=True,
                reason="test pending revocation", budget_grant_ids=("grant:test",),
            )
            manager = BootManager(
                session_registry=base._session_registry,
                session_lease=base._session_lease,
                session_signature=base._session_signature,
                authenticated_principal=principal,
                capability_authority=base._capability_authority,
                execution_resource=base._execution_resource,
                security_manager=base._security_manager,
                emergency_stop_store=stop_store,
                agent_budget_ledger=FailingLedger(),
                emergency_stop_checkpoint_store=_ValidEmptyCheckpointStore(),
                emergency_stop_key_registry=_TestAuditKeyRegistry(),
                require_emergency_stop=True,
            )
            with self.assertRaisesRegex(PermissionError, "recovery incomplete"):
                manager.boot()
            self.assertEqual(len(stop_store.pending_budget_revocations()), 1)
            self.assertIsNone(manager.context)

    def test_mandatory_emergency_stop_rejects_missing_checkpoint_trust(self):
        with self.assertRaisesRegex(ValueError, "signed Emergency Stop checkpoint"):
            BootManager(
                emergency_stop_store=object(),
                agent_budget_ledger=object(),
                require_emergency_stop=True,
            )

    def test_unprotected_manager_cannot_execute_agent(self):
        manager = BootManager()
        with self.assertRaisesRegex(PermissionError, "protected Runtime bootstrap"):
            manager.execute_agent(
                agent=object(), observation="test", objective="test",
            )

    def test_runtime_builder_uses_injected_security_manager(self):
        configured = SecurityManager()
        context = RuntimeBuilder().build(security_manager=configured)
        self.assertIs(context.security_manager, configured)

    def test_runtime_builder_keeps_deny_by_default_manager_without_injection(self):
        context = RuntimeBuilder().build()
        self.assertIsInstance(context.security_manager, SecurityManager)
        self.assertEqual(context.security_manager.health(), "unavailable")


    def test_protected_boot_binds_gateway_to_exact_runtime_security_dependencies(self):
        from ENGINEERING.AGENTS.ORCHESTRATION.emergency_stop_controller import EmergencyStopController
        from ENGINEERING.CORE.IMPLEMENTATION.agent_budget_ledger import SQLiteAgentBudgetLedger
        class Gateway:
            def __init__(self, security, stop, ledger):
                self.security, self.stop, self.ledger = security, stop, ledger
            def is_sealed(self):
                return True
            def is_bound_to_runtime_dependencies(self, *, security_manager, stop_controller, budget_ledger):
                return (security_manager is self.security
                        and stop_controller is self.stop and budget_ledger is self.ledger)

        with tempfile.TemporaryDirectory() as directory:
            base, _, principal = self._protected_manager(directory)
            ledger = SQLiteAgentBudgetLedger(database=Path(directory) / "budget.sqlite3")
            stop = EmergencyStopController(
                authorize_stop=lambda **_: True,
                authorize_resume=lambda **_: True,
                budget_ledger=ledger,
            )
            gateway = Gateway(base._security_manager, stop, ledger)
            manager = BootManager(
                session_registry=base._session_registry,
                session_lease=base._session_lease,
                session_signature=base._session_signature,
                authenticated_principal=principal,
                capability_authority=base._capability_authority,
                execution_resource=base._execution_resource,
                security_manager=base._security_manager,
                agent_budget_ledger=ledger,
                emergency_stop_controller=stop,
                runtime_execution_gateway=gateway,
            )
            manager.boot()
            self.assertIs(manager.context.runtime_execution_gateway, gateway)
            self.assertIs(manager.context.emergency_stop_controller, stop)
            self.assertIs(manager.context.agent_budget_ledger, ledger)
            self.assertIs(manager.context.resolve("runtime_execution_gateway"), gateway)
            manager.shutdown()

    def test_protected_boot_rejects_gateway_without_exact_stop_and_budget_dependencies(self):
        with tempfile.TemporaryDirectory() as directory:
            base, _, principal = self._protected_manager(directory)
            with self.assertRaisesRegex(ValueError, "requires the exact EmergencyStopController"):
                BootManager(
                    session_registry=base._session_registry,
                    session_lease=base._session_lease,
                    session_signature=base._session_signature,
                    authenticated_principal=principal,
                    capability_authority=base._capability_authority,
                    execution_resource=base._execution_resource,
                    security_manager=base._security_manager,
                    runtime_execution_gateway=object(),
                )

    def test_protected_boot_rejects_unsealed_execution_gateway(self):
        from ENGINEERING.AGENTS.ORCHESTRATION.emergency_stop_controller import EmergencyStopController
        from ENGINEERING.CORE.IMPLEMENTATION.agent_budget_ledger import SQLiteAgentBudgetLedger
        class UnsealedGateway:
            def is_sealed(self):
                return False
            def is_bound_to_runtime_dependencies(self, **_kwargs):
                return True

        with tempfile.TemporaryDirectory() as directory:
            base, registry, principal = self._protected_manager(directory)
            ledger = SQLiteAgentBudgetLedger(database=Path(directory) / "budget.sqlite3")
            stop = EmergencyStopController(
                authorize_stop=lambda **_: True,
                authorize_resume=lambda **_: True,
                budget_ledger=ledger,
            )
            manager = BootManager(
                session_registry=base._session_registry,
                session_lease=base._session_lease,
                session_signature=base._session_signature,
                authenticated_principal=principal,
                capability_authority=base._capability_authority,
                execution_resource=base._execution_resource,
                security_manager=base._security_manager,
                agent_budget_ledger=ledger,
                emergency_stop_controller=stop,
                runtime_execution_gateway=UnsealedGateway(),
            )
            with self.assertRaisesRegex(PermissionError, "must be sealed"):
                manager.boot()
            self.assertIsNone(manager.context.runtime_execution_gateway)
            self.assertFalse(registry.is_active(
                session_id="session:test", principal_id=principal.principal_id,
            ))


class _TestAgent:
    def __init__(self, uid):
        self.identity = type("Identity", (), {"uid": uid})()
        self.execution_calls = 0

    def reason(self, **kwargs):
        return {"reasoning": "test"}

    def plan(self, **kwargs):
        return {"plan": "test"}

    def execute(self, **kwargs):
        self.execution_calls += 1
        return {"ok": True}

    def reflect(self, **kwargs):
        return {"reflection": "test"}

    def learn(self, **kwargs):
        return {"learning": "test"}


if __name__ == "__main__":
    unittest.main()
