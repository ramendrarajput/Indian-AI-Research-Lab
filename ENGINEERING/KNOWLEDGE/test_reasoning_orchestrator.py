import unittest

from ENGINEERING.KNOWLEDGE.reasoning_orchestrator import KnowledgeReasoningOrchestrator


class FakeAuthorizedGateway:
    def __init__(self):
        self.calls = []
        self.report = {
            "subject_id": "claim-42",
            "items": [
                {"evidence_id": "e-1", "source_id": "s-1", "stance": "supports",
                 "source_trust_level": "reviewed"},
                {"evidence_id": "e-2", "source_id": "s-2", "stance": "refutes",
                 "source_trust_level": "verified"},
            ],
        }

    def evidence_report(self, subject_id, *, principal_id):
        self.calls.append(("evidence_report", subject_id, principal_id))
        return self.report

    def analyze_evidence_conflicts(self, subject_id, *, principal_id):
        self.calls.append(("analyze_evidence_conflicts", subject_id, principal_id))
        return {"subject_id": subject_id, "conflict_type": "cross_source_disagreement",
                "conflict_resolved": False}


class TestKnowledgeReasoningOrchestrator(unittest.TestCase):
    def setUp(self):
        self.gateway = FakeAuthorizedGateway()
        self.orchestrator = KnowledgeReasoningOrchestrator(knowledge_gateway=self.gateway)

    def inputs(self):
        return {
            "subject_id": "claim-42",
            "principal_id": "runtime:agent-7",
            "reasoning_id": "reason-42",
            "premises": [
                {"premise_id": "p1", "domain": "mathematics", "statement": "Model premise"},
                {"premise_id": "p2", "domain": "physics", "statement": "Observation premise"},
            ],
            "bridges": [{
                "bridge_id": "b1",
                "statement": "Caller-supplied relationship for review",
                "premise_refs": ["p1", "p2"],
                "evidence_refs": ["e-1", "e-2"],
            }],
            "assumptions": ["Input premises are in scope"],
            "limitations": ["No inference has been performed"],
            "uncertainty": "high",
        }

    def test_authorized_evidence_is_composed_into_candidate(self):
        result = self.orchestrator.prepare_candidate(**self.inputs())
        self.assertTrue(result["validated"])
        self.assertTrue(result["cross_domain"])
        self.assertEqual(result["orchestration_status"], "prepared_not_executed")
        self.assertEqual(result["evidence_conflict_analysis"]["conflict_type"],
                         "cross_source_disagreement")
        self.assertEqual([call[0] for call in self.gateway.calls],
                         ["evidence_report", "analyze_evidence_conflicts"])
        self.assertFalse(result["inference_performed"])
        self.assertFalse(result["knowledge_storage_owned_by_orchestrator"])

    def test_gateway_denial_propagates_and_stops_pipeline(self):
        class DeniedGateway(FakeAuthorizedGateway):
            def evidence_report(self, subject_id, *, principal_id):
                raise PermissionError("SAEL denied")
        orchestrator = KnowledgeReasoningOrchestrator(knowledge_gateway=DeniedGateway())
        with self.assertRaises(PermissionError):
            orchestrator.prepare_candidate(**self.inputs())

    def test_mismatched_subject_report_is_rejected(self):
        self.gateway.report["subject_id"] = "different-claim"
        with self.assertRaises(ValueError):
            self.orchestrator.prepare_candidate(**self.inputs())

    def test_missing_evidence_reference_fails_closed(self):
        self.gateway.report["items"] = self.gateway.report["items"][:1]
        with self.assertRaises(ValueError):
            self.orchestrator.prepare_candidate(**self.inputs())

    def test_malformed_provenance_is_rejected(self):
        self.gateway.report["items"][0]["source_id"] = ""
        with self.assertRaises(ValueError):
            self.orchestrator.prepare_candidate(**self.inputs())


if __name__ == "__main__":
    unittest.main()
