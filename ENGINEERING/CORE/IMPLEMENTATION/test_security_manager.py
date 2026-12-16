"""Unit tests for the initial BRAHMA Security & Authority Enforcement Layer."""
import unittest
from types import SimpleNamespace

try:
    from .security_manager import (
        AuthorizationError, AuthorizationRequest, PolicyRule, Principal, SecurityManager
    )
except ImportError:  # Direct execution from this directory.
    from security_manager import (
        AuthorizationError, AuthorizationRequest, PolicyRule, Principal, SecurityManager
    )


class SecurityManagerTests(unittest.TestCase):
    def setUp(self):
        self.principal = Principal(
            "agent:research", frozenset({"memory.read"}), authenticated=True, credential="valid"
        )
        self.manager = SecurityManager(rules=[
            PolicyRule("agent:research", "memory.read", "memory:public")
        ], principal_verifier=lambda token: SimpleNamespace(subject="agent:research", permissions=frozenset({"memory.read"})))
        self.manager.initialize()

    def test_explicit_policy_and_permission_allow(self):
        decision = self.manager.authorize(AuthorizationRequest(
            self.principal, "memory.read", "memory:public"
        ))
        self.assertTrue(decision.allowed)

    def test_missing_policy_denies(self):
        decision = self.manager.authorize(AuthorizationRequest(
            self.principal, "memory.read", "memory:private"
        ))
        self.assertFalse(decision.allowed)

    def test_unauthenticated_principal_denies(self):
        principal = Principal("agent:unknown", frozenset({"memory.read"}))
        decision = self.manager.authorize(AuthorizationRequest(
            principal, "memory.read", "memory:public"
        ))
        self.assertFalse(decision.allowed)

    def test_high_impact_action_denies_without_approval_provider(self):
        principal = Principal(
            "operator:1", frozenset({"data.delete"}), authenticated=True, credential="valid"
        )
        manager = SecurityManager(rules=[
            PolicyRule("operator:1", "data.delete", "record:42")
        ], principal_verifier=lambda token: SimpleNamespace(subject="operator:1", permissions=frozenset({"data.delete"})))
        manager.initialize()
        decision = manager.authorize(AuthorizationRequest(
            principal, "data.delete", "record:42", "approval-123"
        ))
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "human_approval_required")

    def test_emergency_stop_denies(self):
        self.manager.activate_emergency_stop()
        decision = self.manager.authorize(AuthorizationRequest(
            self.principal, "memory.read", "memory:public"
        ))
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "emergency_stop_active")

    def test_require_raises_on_denial(self):
        with self.assertRaises(AuthorizationError):
            self.manager.require(AuthorizationRequest(
                self.principal, "memory.write", "memory:public"
            ))

    def test_approval_provider_must_verify_exact_high_impact_action(self):
        class Approver:
            def verify(self, **kwargs):
                return (
                    kwargs["principal_id"] == "operator:1"
                    and kwargs["action"] == "data.delete"
                    and kwargs["resource"] == "record:42"
                    and kwargs["approval_reference"] == "signed-ref"
                )

        principal = Principal("operator:1", frozenset({"data.delete"}), authenticated=True, credential="valid")
        manager = SecurityManager(
            rules=[PolicyRule("operator:1", "data.delete", "record:42")],
            approval_provider=Approver(),
            principal_verifier=lambda token: SimpleNamespace(subject="operator:1", permissions=frozenset({"data.delete"})),
        )
        manager.initialize()
        approved = manager.authorize(AuthorizationRequest(
            principal, "data.delete", "record:42", "signed-ref"
        ))
        rejected = manager.authorize(AuthorizationRequest(
            principal, "data.delete", "record:43", "signed-ref"
        ))
        self.assertTrue(approved.allowed)
        self.assertFalse(rejected.allowed)

    def test_audit_sink_failure_blocks_otherwise_allowed_action(self):
        def broken_sink(record):
            raise OSError("audit store unavailable")

        manager = SecurityManager(
            rules=[PolicyRule("agent:research", "memory.read", "memory:public")],
            audit_sink=broken_sink,
            principal_verifier=lambda token: SimpleNamespace(subject="agent:research", permissions=frozenset({"memory.read"})),
        )
        manager.initialize()
        decision = manager.authorize(AuthorizationRequest(
            self.principal, "memory.read", "memory:public"
        ))
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "audit_sink_unavailable_fail_closed")

    def test_audit_records_are_created(self):
        self.manager.authorize(AuthorizationRequest(
            self.principal, "memory.read", "memory:public"
        ))
        self.assertEqual(len(self.manager.audit_records()), 1)


if __name__ == "__main__":
    unittest.main()
