import hashlib
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from ENGINEERING.KNOWLEDGE.knowledge_graph import (
    KnowledgeConcept, KnowledgeSource, SQLiteKnowledgeGraph,
)
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_model_provenance import (
    bind_scientific_model_provenance,
)


class TestScientificModelProvenance(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.graph = SQLiteKnowledgeGraph(Path(self.temp.name) / "knowledge.db")
        self.source = KnowledgeSource(
            source_id="source-1", source_type="paper", uri="https://example.invalid/paper",
            title="Example paper", content_hash=hashlib.sha256(b"paper").hexdigest(),
            observed_at=datetime.now(timezone.utc), trust_level="unverified",
        )
        self.graph.add_source(self.source)
        self.graph.add_concept(KnowledgeConcept(
            concept_id="claim-1", domain="physics", concept_type="scientific_claim",
            label="Example claim",
        ))
        self.graph.add_evidence(
            evidence_id="evidence-1", subject_id="claim-1", source_id="source-1",
            excerpt_sha256=hashlib.sha256(b"excerpt").hexdigest(), stance="supports",
        )

    def tearDown(self):
        self.graph.close()
        self.temp.cleanup()

    def model(self, evidence_id="evidence-1", source_id="source-1"):
        return {
            "model_id": "model-1",
            "equations": [{"equation_id": "eq-1", "lhs": "x", "rhs": "x"}],
            "constraints": [],
            "provenance": [{
                "record_id": "eq-1", "subject_id": "claim-1",
                "evidence_refs": [{"evidence_id": evidence_id, "source_id": source_id}],
            }],
        }

    def test_verifies_exact_evidence_and_source_pair(self):
        result = bind_scientific_model_provenance(self.model(), self.graph)
        self.assertEqual(result["status"], "all_references_verified")
        self.assertEqual(result["records"][0]["status"], "verified_references")
        self.assertFalse(result["source_truth_verified"])

    def test_rejects_dangling_or_wrong_source_reference(self):
        result = bind_scientific_model_provenance(
            self.model(source_id="different-source"), self.graph
        )
        self.assertEqual(result["status"], "provenance_findings")
        self.assertEqual(result["unresolved_reference_record_ids"], ["eq-1"])

    def test_reports_missing_record_provenance(self):
        model = self.model()
        model["provenance"] = []
        result = bind_scientific_model_provenance(model, self.graph)
        self.assertEqual(result["missing_provenance_record_ids"], ["eq-1"])
        self.assertEqual(result["status"], "provenance_findings")

    def test_reports_disputed_evidence_without_adjudicating(self):
        self.graph.add_source(KnowledgeSource(
            source_id="source-2", source_type="paper", uri="https://example.invalid/other",
            title="Contrary paper", content_hash=hashlib.sha256(b"other").hexdigest(),
            observed_at=datetime.now(timezone.utc), trust_level="unverified",
        ))
        self.graph.add_evidence(
            evidence_id="evidence-2", subject_id="claim-1", source_id="source-2",
            excerpt_sha256=hashlib.sha256(b"other excerpt").hexdigest(), stance="refutes",
        )
        result = bind_scientific_model_provenance(self.model(), self.graph)
        self.assertEqual(result["status"], "provenance_findings")
        self.assertEqual(result["disputed_evidence_record_ids"], ["eq-1"])
        self.assertEqual(result["records"][0]["evidence_assessment"]["evidence_state"], "disputed")

    def test_rejects_unknown_model_record_and_duplicate_bindings(self):
        model = self.model()
        model["provenance"].append(dict(model["provenance"][0], record_id="missing"))
        with self.assertRaises(ValueError):
            bind_scientific_model_provenance(model, self.graph)


if __name__ == "__main__":
    unittest.main()
