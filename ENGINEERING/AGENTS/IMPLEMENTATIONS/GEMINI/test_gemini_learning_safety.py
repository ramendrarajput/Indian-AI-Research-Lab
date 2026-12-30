import unittest

from ENGINEERING.AGENTS.CORE.agent_learning import LearningResult, LearningStatus
from ENGINEERING.AGENTS.IMPLEMENTATIONS.GEMINI.gemini_learning import GeminiLearning
from ENGINEERING.AGENTS.IMPLEMENTATIONS.GEMINI.gemini_response_adapter import (
    GeminiResponse,
    GeminiResponseAdapter,
)


class GeminiLearningSafetyTests(unittest.TestCase):
    class DurableSink:
        def append(self, record):
            return True

    def setUp(self):
        self.learning = GeminiLearning(client=None, configuration=None)

    def test_model_output_is_created_proposal_not_applied_learning(self):
        result = GeminiResponseAdapter().to_learning(
            GeminiResponse(text="Candidate improvement")
        )
        self.assertEqual(result.status, LearningStatus.CREATED)
        self.assertTrue(self.learning.validate(result))

    def test_apply_refuses_implicit_self_modification(self):
        proposal = LearningResult(knowledge=["Candidate improvement"])
        self.assertTrue(self.learning.validate(proposal))
        self.assertFalse(self.learning.apply(proposal))
        self.assertEqual(proposal.status, LearningStatus.CREATED)

    def test_validate_rejects_invalid_confidence(self):
        for confidence in (-0.1, 1.1, float("nan"), float("inf"), True):
            with self.subTest(confidence=confidence):
                proposal = LearningResult(
                    knowledge=["Candidate improvement"],
                    confidence=confidence,
                )
                self.assertFalse(self.learning.validate(proposal))

    def test_validate_rejects_empty_proposal(self):
        self.assertFalse(self.learning.validate(LearningResult()))

    def test_knowledge_promotion_requires_digest_bound_human_approval(self):
        from ENGINEERING.CORE.IMPLEMENTATION.security_manager import (
            PolicyRule, Principal, SecurityManager,
        )

        proposal = LearningResult(knowledge=["Reviewed factual observation"])
        resource = self.learning.knowledge_promotion_resource(proposal)
        principal = Principal(
            "operator:reviewer",
            frozenset({"agent.learning.promote.knowledge"}),
            authenticated=True,
        )

        class ApprovalProvider:
            consumed = False

            def verify(self, **kwargs):
                return (
                    kwargs["principal_id"] == "operator:reviewer"
                    and kwargs["action"] == "agent.learning.promote.knowledge"
                    and kwargs["resource"] == resource
                    and kwargs["approval_reference"] == "signed-reference"
                )

            def verify_and_consume(self, **kwargs):
                if self.consumed or not self.verify(**kwargs):
                    return False
                self.consumed = True
                return True

        manager = SecurityManager(
            rules=[PolicyRule(
                "operator:reviewer",
                "agent.learning.promote.knowledge",
                resource,
            )],
            approval_provider=ApprovalProvider(),
            audit_sink=self.DurableSink(),
        )
        manager.initialize()
        self.assertTrue(self.learning.authorize_knowledge_promotion(
            proposal,
            security_manager=manager,
            principal=principal,
            approval_reference="signed-reference",
        ))

        # Any proposal-content change creates a different resource digest.
        proposal.knowledge.append("Unreviewed addition")
        self.assertFalse(self.learning.authorize_knowledge_promotion(
            proposal,
            security_manager=manager,
            principal=principal,
            approval_reference="signed-reference",
        ))

    def test_knowledge_promotion_path_rejects_capability_or_constraint_changes(self):
        proposal = LearningResult(
            knowledge=["Candidate knowledge"],
            updated_capabilities=["filesystem.write"],
        )
        with self.assertRaises(ValueError):
            self.learning.knowledge_promotion_resource(proposal)

    def test_knowledge_promotion_approval_is_single_use(self):
        from ENGINEERING.CORE.IMPLEMENTATION.security_manager import (
            PolicyRule, Principal, SecurityManager,
        )

        proposal = LearningResult(knowledge=["Single-use review item"])
        resource = self.learning.knowledge_promotion_resource(proposal)
        principal = Principal(
            "operator:reviewer",
            frozenset({"agent.learning.promote.knowledge"}),
            authenticated=True,
        )

        class OneTimeProvider:
            consumed = False

            def verify(self, **kwargs):
                return kwargs["resource"] == resource

            def verify_and_consume(self, **kwargs):
                if self.consumed or not self.verify(**kwargs):
                    return False
                self.consumed = True
                return True

        manager = SecurityManager(
            rules=[PolicyRule(
                "operator:reviewer", "agent.learning.promote.knowledge", resource
            )],
            approval_provider=OneTimeProvider(),
            audit_sink=self.DurableSink(),
        )
        manager.initialize()
        kwargs = {
            "security_manager": manager,
            "principal": principal,
            "approval_reference": "one-time-ref",
        }
        self.assertTrue(self.learning.authorize_knowledge_promotion(proposal, **kwargs))
        self.assertFalse(self.learning.authorize_knowledge_promotion(proposal, **kwargs))

    def test_verify_only_provider_cannot_authorize_learning_promotion(self):
        from ENGINEERING.CORE.IMPLEMENTATION.security_manager import (
            PolicyRule, Principal, SecurityManager,
        )

        proposal = LearningResult(knowledge=["Requires atomic consume"])
        resource = self.learning.knowledge_promotion_resource(proposal)
        principal = Principal(
            "operator:reviewer",
            frozenset({"agent.learning.promote.knowledge"}),
            authenticated=True,
        )

        class VerifyOnlyProvider:
            def verify(self, **kwargs):
                return True

        manager = SecurityManager(
            rules=[PolicyRule(
                "operator:reviewer", "agent.learning.promote.knowledge", resource
            )],
            approval_provider=VerifyOnlyProvider(),
            audit_sink=self.DurableSink(),
        )
        manager.initialize()
        self.assertFalse(self.learning.authorize_knowledge_promotion(
            proposal,
            security_manager=manager,
            principal=principal,
            approval_reference="replayable-ref",
        ))


    def test_validate_rejects_malformed_status_without_raising(self):
        for status in ("created", None, object()):
            with self.subTest(status=status):
                proposal = LearningResult(knowledge=["Candidate improvement"])
                proposal.status = status
                self.assertFalse(self.learning.validate(proposal))

    def test_validate_rejects_malformed_knowledge_fields(self):
        malformed_fields = (
            ("knowledge", "not-a-list"),
            ("improvements", [""]),
            ("updated_capabilities", [None]),
            ("updated_constraints", [42]),
        )
        for field, value in malformed_fields:
            with self.subTest(field=field, value=value):
                proposal = LearningResult(knowledge=["Candidate improvement"])
                setattr(proposal, field, value)
                self.assertFalse(self.learning.validate(proposal))


    def test_knowledge_promotion_fails_closed_when_durable_audit_append_returns_false(self):
        from ENGINEERING.CORE.IMPLEMENTATION.security_manager import (
            PolicyRule, Principal, SecurityManager,
        )

        proposal = LearningResult(knowledge=["Audit failure must block promotion"])
        resource = self.learning.knowledge_promotion_resource(proposal)
        principal = Principal(
            "operator:reviewer",
            frozenset({"agent.learning.promote.knowledge"}),
            authenticated=True,
        )

        class OneTimeProvider:
            consumed = False

            def verify_and_consume(self, **kwargs):
                if self.consumed or kwargs["resource"] != resource:
                    return False
                self.consumed = True
                return True

        class UnavailableDurableSink:
            def append(self, record):
                return False

        provider = OneTimeProvider()
        manager = SecurityManager(
            rules=[PolicyRule(
                "operator:reviewer", "agent.learning.promote.knowledge", resource
            )],
            approval_provider=provider,
            audit_sink=UnavailableDurableSink(),
        )
        manager.initialize()

        self.assertFalse(self.learning.authorize_knowledge_promotion(
            proposal,
            security_manager=manager,
            principal=principal,
            approval_reference="audit-failure-ref",
        ))
        self.assertTrue(provider.consumed)
        # The failed attempt must not make the consumed approval reusable.
        self.assertFalse(self.learning.authorize_knowledge_promotion(
            proposal,
            security_manager=manager,
            principal=principal,
            approval_reference="audit-failure-ref",
        ))

    def test_knowledge_promotion_fails_closed_when_durable_audit_sink_raises(self):
        from ENGINEERING.CORE.IMPLEMENTATION.security_manager import (
            PolicyRule, Principal, SecurityManager,
        )

        proposal = LearningResult(knowledge=["Audit exception must block promotion"])
        resource = self.learning.knowledge_promotion_resource(proposal)
        principal = Principal(
            "operator:reviewer",
            frozenset({"agent.learning.promote.knowledge"}),
            authenticated=True,
        )

        class ApprovalProvider:
            def verify_and_consume(self, **kwargs):
                return kwargs["resource"] == resource

        class RaisingDurableSink:
            def append(self, record):
                raise OSError("durable audit store unavailable")

        manager = SecurityManager(
            rules=[PolicyRule(
                "operator:reviewer", "agent.learning.promote.knowledge", resource
            )],
            approval_provider=ApprovalProvider(),
            audit_sink=RaisingDurableSink(),
        )
        manager.initialize()

        self.assertFalse(self.learning.authorize_knowledge_promotion(
            proposal,
            security_manager=manager,
            principal=principal,
            approval_reference="audit-exception-ref",
        ))


if __name__ == "__main__":
    unittest.main()
