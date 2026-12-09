import hashlib
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ENGINEERING.KNOWLEDGE.knowledge_graph import (
    KnowledgeConcept, KnowledgeSource, SQLiteKnowledgeGraph,
)
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_evidence_freshness import (
    assess_scientific_evidence_freshness,
)


class TestScientificEvidenceFreshness(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.graph = SQLiteKnowledgeGraph(Path(self.temp.name) / "kg.db")
        self.now = datetime(2026, 12, 9, tzinfo=timezone.utc)
        self.content = b"source paper content"
        self.graph.add_source(KnowledgeSource(
            source_id="source-1", source_type="paper", uri="https://example.invalid/paper",
            title="Paper", content_hash=hashlib.sha256(self.content).hexdigest(),
            observed_at=self.now - timedelta(days=10),
        ))
        self.graph.add_concept(KnowledgeConcept(
            concept_id="claim-1", domain="physics", concept_type="claim", label="Claim",
        ))
        self.graph.add_evidence(
            evidence_id="evidence-1", subject_id="claim-1", source_id="source-1",
            excerpt_sha256=hashlib.sha256(b"excerpt").hexdigest(),
        )
        self.model = {
            "model_id": "model-1",
            "provenance": [{
                "record_id": "eq-1", "subject_id": "claim-1",
                "evidence_refs": [{"evidence_id": "evidence-1", "source_id": "source-1"}],
            }],
        }

    def tearDown(self):
        self.graph.close()
        self.temp.cleanup()

    def assess(self, **kwargs):
        return assess_scientific_evidence_freshness(
            self.model, self.graph, now=self.now, **kwargs
        )

    def test_fresh_source_and_matching_content_hash(self):
        result = self.assess(source_contents={"source-1": self.content})
        self.assertEqual(result["status"], "evidence_fresh_for_policy")
        self.assertEqual(result["references"][0]["content_hash_status"], "verified")

    def test_stale_source_is_flagged(self):
        result = self.assess(max_age=timedelta(days=5))
        self.assertEqual(result["stale_reference_count"], 1)
        self.assertEqual(result["references"][0]["freshness_status"], "stale")

    def test_source_content_hash_mismatch_is_invalid(self):
        result = self.assess(source_contents={"source-1": b"tampered"})
        self.assertEqual(result["invalid_reference_count"], 1)
        self.assertIn("source_content_hash_mismatch", result["references"][0]["findings"])

    def test_future_timestamp_is_invalid(self):
        self.graph.add_source(KnowledgeSource(
            source_id="future", source_type="paper", uri="https://example.invalid/future",
            title="Future", content_hash=hashlib.sha256(b"future").hexdigest(),
            observed_at=self.now + timedelta(days=1),
        ))
        self.graph.add_evidence(
            evidence_id="evidence-future", subject_id="claim-1", source_id="future",
            excerpt_sha256=hashlib.sha256(b"future excerpt").hexdigest(),
        )
        self.model["provenance"][0]["evidence_refs"].append({
            "evidence_id": "evidence-future", "source_id": "future"
        })
        result = self.assess()
        self.assertEqual(result["invalid_reference_count"], 1)

    def test_unresolved_reference_is_invalid(self):
        self.model["provenance"][0]["evidence_refs"][0]["evidence_id"] = "missing"
        result = self.assess()
        self.assertEqual(result["invalid_reference_count"], 1)

    def test_rejects_naive_now(self):
        with self.assertRaises(ValueError):
            assess_scientific_evidence_freshness(
                self.model, self.graph, now=datetime(2026, 12, 9)
            )


if __name__ == "__main__":
    unittest.main()
