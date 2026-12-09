import unittest
from types import SimpleNamespace

from ENGINEERING.KNOWLEDGE.authorized_knowledge_gateway import AuthorizedKnowledgeGateway


class FakeKnowledgeGraph:
    def __init__(self):
        self.calls = []
        self.value = {"concept_id": "c-1", "label": "Mutable"}

    def get_concept(self, concept_id):
        self.calls.append(("get_concept", concept_id))
        return self.value

    def add_concept(self, concept):
        self.calls.append(("add_concept", concept.concept_id))

    def bounded_traversal(self, start_concept_id, *, max_depth=2, max_nodes=100):
        self.calls.append(("bounded_traversal", start_concept_id, max_depth, max_nodes))
        return [{"depth": 0, "concept_id": start_concept_id}]

    def evidence_context(self, start_concept_id, *, max_depth=2, max_nodes=100):
        self.calls.append(("evidence_context", start_concept_id, max_depth, max_nodes))
        return {"start_concept_id": start_concept_id, "items": [], "inference_performed": False}

    def evidence_report(self, subject_id):
        self.calls.append(("evidence_report", subject_id))
        return {"subject_id": subject_id, "items": [
            {"evidence_id": "e1", "source_id": "s1", "stance": "supports", "trust_level": "verified"},
            {"evidence_id": "e2", "source_id": "s2", "stance": "refutes", "trust_level": "verified"},
        ]}


class AuthorizedKnowledgeGatewayTests(unittest.TestCase):
    def setUp(self):
        self.graph = FakeKnowledgeGraph()
        self.audit = []
        self.decisions = []
        self.gateway = AuthorizedKnowledgeGateway(
            knowledge_graph=self.graph,
            authorizer=lambda **request: self.decisions.append(request) or True,
            audit_sink=self.audit.append,
        )

    def test_read_requires_policy_and_returns_detached_copy(self):
        result = self.gateway.get_concept("c-1", principal_id="runtime:agent-1")
        result["label"] = "tampered"
        self.assertEqual(self.graph.value["label"], "Mutable")
        self.assertEqual(self.decisions[0]["action"], "knowledge.read")
        self.assertTrue(self.audit[0].allowed)

    def test_denial_prevents_backend_access(self):
        gateway = AuthorizedKnowledgeGateway(
            knowledge_graph=self.graph,
            authorizer=lambda **_: False, audit_sink=self.audit.append,
        )
        with self.assertRaises(PermissionError):
            gateway.get_concept("c-1", principal_id="runtime:agent-1")
        self.assertEqual(self.graph.calls, [])

    def test_missing_principal_denies_without_authorizer_call(self):
        with self.assertRaises(PermissionError):
            self.gateway.get_concept("c-1", principal_id=" ")
        self.assertEqual(self.decisions, [])

    def test_audit_failure_fails_closed(self):
        gateway = AuthorizedKnowledgeGateway(
            knowledge_graph=self.graph, authorizer=lambda **_: True,
            audit_sink=lambda _: (_ for _ in ()).throw(RuntimeError("audit offline")),
        )
        with self.assertRaises(PermissionError):
            gateway.get_concept("c-1", principal_id="runtime:agent-1")
        self.assertEqual(self.graph.calls, [])

    def test_write_is_authorized_and_audited(self):
        concept = SimpleNamespace(concept_id="c-2")
        self.gateway.add_concept(concept, principal_id="runtime:agent-1")
        self.assertEqual(self.graph.calls, [("add_concept", concept.concept_id)])
        self.assertEqual(self.decisions[0]["action"], "knowledge.concept.write")


    def test_bounded_traversal_is_authorized_and_audited(self):
        result = self.gateway.bounded_traversal(
            "c-1", principal_id="runtime:agent-1", max_depth=3, max_nodes=25
        )
        self.assertEqual(result, [{"depth": 0, "concept_id": "c-1"}])
        self.assertEqual(self.graph.calls, [("bounded_traversal", "c-1", 3, 25)])
        self.assertEqual(self.decisions[0]["action"], "knowledge.graph.traverse")
        self.assertEqual(self.audit[0].action, "knowledge.graph.traverse")

    def test_denied_bounded_traversal_never_reaches_backend(self):
        gateway = AuthorizedKnowledgeGateway(
            knowledge_graph=self.graph, authorizer=lambda **_: False,
            audit_sink=self.audit.append,
        )
        with self.assertRaises(PermissionError):
            gateway.bounded_traversal("c-1", principal_id="runtime:agent-1")
        self.assertEqual(self.graph.calls, [])


    def test_evidence_context_requires_distinct_sael_authorization(self):
        result = self.gateway.evidence_context(
            "c-1", principal_id="runtime:agent-1", max_depth=2, max_nodes=10
        )
        self.assertFalse(result["inference_performed"])
        self.assertEqual(self.decisions[0]["action"], "knowledge.evidence_context.read")
        self.assertEqual(self.audit[0].action, "knowledge.evidence_context.read")
        self.assertEqual(self.graph.calls, [("evidence_context", "c-1", 2, 10)])

    def test_conflict_analysis_requires_distinct_sael_permission(self):
        result = self.gateway.analyze_evidence_conflicts(
            "claim-1", principal_id="runtime:agent-1"
        )
        self.assertEqual(result["conflict_type"], "cross_source_disagreement")
        self.assertEqual(self.decisions[0]["action"], "knowledge.evidence.conflict_analyze")
        self.assertEqual(self.audit[0].action, "knowledge.evidence.conflict_analyze")
        self.assertEqual(self.graph.calls, [("evidence_report", "claim-1")])

    def test_denied_conflict_analysis_never_reaches_backend(self):
        gateway = AuthorizedKnowledgeGateway(
            knowledge_graph=self.graph, authorizer=lambda **_: False,
            audit_sink=self.audit.append,
        )
        with self.assertRaises(PermissionError):
            gateway.analyze_evidence_conflicts("claim-1", principal_id="runtime:agent-1")
        self.assertEqual(self.graph.calls, [])

    def test_denied_evidence_context_never_reaches_backend(self):
        gateway = AuthorizedKnowledgeGateway(
            knowledge_graph=self.graph, authorizer=lambda **_: False,
            audit_sink=self.audit.append,
        )
        with self.assertRaises(PermissionError):
            gateway.evidence_context("c-1", principal_id="runtime:agent-1")
        self.assertEqual(self.graph.calls, [])


if __name__ == "__main__":
    unittest.main()
