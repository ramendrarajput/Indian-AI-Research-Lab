"""Unit tests for the initial BRAHMA Security & Authority Enforcement Layer."""
import unittest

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
            "agent:research", frozenset({"memory.read"}), authenticated=True
        )
        self.manager = SecurityManager(rules=[
            PolicyRule("agent:research", "memory.read", "memory:public")
        ])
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
            "operator:1", frozenset({"data.delete"}), authenticated=True
        )
        manager = SecurityManager(rules=[
            PolicyRule("operator:1", "data.delete", "record:42")
        ])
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

        principal = Principal("operator:1", frozenset({"data.delete"}), authenticated=True)
        manager = SecurityManager(
            rules=[PolicyRule("operator:1", "data.delete", "record:42")],
            approval_provider=Approver(),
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
        )
        manager.initialize()
        decision = manager.authorize(AuthorizationRequest(
            self.principal, "memory.read", "memory:public"
        ))
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "audit_sink_unavailable_fail_closed")


    def test_revoked_authority_denies_subsequent_authorization(self):
        self.manager.revoke_authority(
            principal_id="agent:research",
            action="memory.read",
            resource="memory:public",
        )
        decision = self.manager.authorize(AuthorizationRequest(
            self.principal, "memory.read", "memory:public"
        ))
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "authority_revoked")

    def test_revocation_is_exact_to_principal_action_and_resource(self):
        self.manager.revoke_authority(
            principal_id="agent:research",
            action="memory.read",
            resource="memory:public",
        )
        other_resource = self.manager.authorize(AuthorizationRequest(
            self.principal, "memory.read", "memory:other"
        ))
        self.assertFalse(other_resource.allowed)
        self.assertEqual(other_resource.reason, "explicit_permission_or_policy_missing")
        self.assertTrue(self.manager.is_authority_revoked(
            principal_id="agent:research",
            action="memory.read",
            resource="memory:public",
        ))

    def test_revocation_requires_non_empty_identity_tuple(self):
        with self.assertRaises(ValueError):
            self.manager.revoke_authority(
                principal_id="agent:research", action="", resource="memory:public"
            )

    def test_non_overridable_safety_denials_cannot_be_overridden_by_wildcard_policy(self):
        manager = SecurityManager(rules=[
            PolicyRule("*", "*", "*"),
        ], approval_provider=type("Approver", (), {
            "verify": lambda self, **kwargs: True,
        })())
        manager.initialize()
        principal = Principal(
            "agent:untrusted",
            frozenset({"data.exfiltrate", "security.disable_safety"}),
            authenticated=True,
        )
        for action in ("data.exfiltrate", "security.disable_safety"):
            decision = manager.authorize(AuthorizationRequest(
                principal, action, "resource:any", "apparently-approved",
            ))
            self.assertFalse(decision.allowed)
            self.assertEqual(
                decision.reason, "non_overridable_ethical_safety_denial"
            )

    def test_agent_delegation_and_policy_mutation_require_human_approval(self):
        principal = Principal(
            "agent:orchestrator",
            frozenset({"agent.delegate", "security.policy_mutate"}),
            authenticated=True,
        )
        manager = SecurityManager(rules=[
            PolicyRule("agent:orchestrator", "agent.delegate", "agent:child"),
            PolicyRule("agent:orchestrator", "security.policy_mutate", "runtime:policy"),
        ])
        manager.initialize()
        for action, resource in (
            ("agent.delegate", "agent:child"),
            ("security.policy_mutate", "runtime:policy"),
        ):
            decision = manager.authorize(AuthorizationRequest(
                principal, action, resource, "unverified-approval",
            ))
            self.assertFalse(decision.allowed)
            self.assertEqual(decision.reason, "human_approval_required")

    def test_knowledge_learning_promotion_is_high_impact_and_requires_exact_approval(self):
        expected = {
            "principal_id": "operator:reviewer",
            "action": "agent.learning.promote.knowledge",
            "resource": "learning-proposal:sha256:abc123",
            "approval_reference": "signed-learning-approval",
        }

        class Approver:
            consumed = False

            def verify(self, **kwargs):
                return kwargs == expected

            def verify_and_consume(self, **kwargs):
                if self.consumed or kwargs != expected:
                    return False
                self.consumed = True
                return True

        principal = Principal(
            "operator:reviewer",
            frozenset({"agent.learning.promote.knowledge"}),
            authenticated=True,
        )
        manager = SecurityManager(
            rules=[PolicyRule(
                "operator:reviewer",
                "agent.learning.promote.knowledge",
                "learning-proposal:sha256:abc123",
            )],
            approval_provider=Approver(),
            audit_sink=type("DurableSink", (), {"append": lambda self, record: True})(),
        )
        manager.initialize()
        accepted = manager.authorize(AuthorizationRequest(
            principal,
            "agent.learning.promote.knowledge",
            "learning-proposal:sha256:abc123",
            "signed-learning-approval",
        ))
        substituted = manager.authorize(AuthorizationRequest(
            principal,
            "agent.learning.promote.knowledge",
            "learning-proposal:sha256:changed",
            "signed-learning-approval",
        ))
        self.assertTrue(accepted.allowed)
        self.assertFalse(substituted.allowed)
        replayed = manager.authorize(AuthorizationRequest(
            principal,
            "agent.learning.promote.knowledge",
            "learning-proposal:sha256:abc123",
            "signed-learning-approval",
        ))
        self.assertFalse(replayed.allowed)
        self.assertEqual(replayed.reason, "human_approval_not_valid")
        self.assertEqual(substituted.reason, "explicit_permission_or_policy_missing")

    def test_learning_promotion_requires_durable_audit_sink(self):
        class Approver:
            def verify_and_consume(self, **kwargs):
                return True

        principal = Principal(
            "operator:reviewer",
            frozenset({"agent.learning.promote.knowledge"}),
            authenticated=True,
        )
        manager = SecurityManager(
            rules=[PolicyRule(
                "operator:reviewer",
                "agent.learning.promote.knowledge",
                "learning-proposal:sha256:abc123",
            )],
            approval_provider=Approver(),
        )
        manager.initialize()
        decision = manager.authorize(AuthorizationRequest(
            principal,
            "agent.learning.promote.knowledge",
            "learning-proposal:sha256:abc123",
            "single-use-ref",
        ))
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "durable_audit_sink_required")

    def test_learning_promotion_requires_acknowledged_append_only_sink(self):
        class Approver:
            def verify_and_consume(self, **kwargs):
                return True

        class NonAcknowledgingSink:
            def append(self, record):
                return None

        principal = Principal(
            "operator:reviewer",
            frozenset({"agent.learning.promote.knowledge"}),
            authenticated=True,
        )
        manager = SecurityManager(
            rules=[PolicyRule(
                "operator:reviewer",
                "agent.learning.promote.knowledge",
                "learning-proposal:sha256:abc123",
            )],
            approval_provider=Approver(),
            audit_sink=NonAcknowledgingSink(),
        )
        manager.initialize()
        decision = manager.authorize(AuthorizationRequest(
            principal, "agent.learning.promote.knowledge",
            "learning-proposal:sha256:abc123", "single-use-ref",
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
