import hashlib
import unittest
from datetime import datetime, timezone

from ENGINEERING.KNOWLEDGE.knowledge_model import (
    EvidenceStance, KnowledgeEvidence, KnowledgeGraph, KnowledgeNode,
    KnowledgeSource, SourceType, TrustLevel,
)


class TestKnowledgeEvidenceReport(unittest.TestCase):
    def setUp(self):
        self.graph = KnowledgeGraph()
        self.node = self.graph.add_node(KnowledgeNode(
            node_id="claim:water", domain="chemistry", label="Water is H2O"
        ))
        self.source_a = KnowledgeSource(
            "source:a", SourceType.DOCUMENT, "urn:source:a",
            hashlib.sha256(b"source-a").hexdigest(), TrustLevel.REVIEWED,
            datetime.now(timezone.utc),
        )
        self.source_b = KnowledgeSource(
            "source:b", SourceType.EXPERIMENT, "urn:source:b",
            hashlib.sha256(b"source-b").hexdigest(), TrustLevel.VERIFIED,
            datetime.now(timezone.utc),
        )

    def test_report_preserves_support_and_refutation_without_truth_score(self):
        self.graph.add_evidence(KnowledgeEvidence(
            self.node.node_id, self.source_a,
            hashlib.sha256(b"support excerpt").hexdigest(),
            EvidenceStance.SUPPORTS, 0.8, evidence_id="evidence:a",
        ))
        self.graph.add_evidence(KnowledgeEvidence(
            self.node.node_id, self.source_b,
            hashlib.sha256(b"refutation excerpt").hexdigest(),
            EvidenceStance.REFUTES, 0.7, evidence_id="evidence:b",
        ))
        report = self.graph.evidence_report(self.node.node_id)
        self.assertEqual(report["counts_by_stance"], {
            "supports": 1, "refutes": 1, "context": 0,
        })
        self.assertTrue(report["has_disagreement"])
        self.assertEqual(
            [item["evidence_id"] for item in report["items"]],
            ["evidence:a", "evidence:b"],
        )
        self.assertNotIn("truth_score", report)
        self.assertEqual(report["items"][1]["source_trust_level"], "verified")

    def test_empty_report_and_unknown_subject(self):
        report = self.graph.evidence_report(self.node.node_id)
        self.assertFalse(report["has_disagreement"])
        self.assertEqual(sum(report["counts_by_stance"].values()), 0)
        with self.assertRaises(ValueError):
            self.graph.evidence_report("missing")


if __name__ == "__main__":
    unittest.main()
