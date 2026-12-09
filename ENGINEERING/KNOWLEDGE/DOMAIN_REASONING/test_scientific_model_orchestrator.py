import hashlib
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from ENGINEERING.KNOWLEDGE.knowledge_graph import (
    KnowledgeConcept, KnowledgeSource, SQLiteKnowledgeGraph,
)

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.dimensional_analysis import quantity
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_model_orchestrator import (
    orchestrate_scientific_model_validation,
)


class TestScientificModelOrchestrator(unittest.TestCase):
    def test_clean_model_completes_all_stages(self):
        report = orchestrate_scientific_model_validation({
            "model_id": "clean",
            "variables": {"x": quantity("2", "m")},
            "equations": [{"equation_id": "identity", "lhs": "x", "rhs": "x"}],
        })
        self.assertEqual(report["status"], "validated_for_supplied_values")
        self.assertEqual(report["pipeline_status"], "completed")
        self.assertEqual([s["status"] for s in report["stages"]], ["completed"] * 3)

    def test_conflicting_constraints_are_in_unified_result(self):
        report = orchestrate_scientific_model_validation({
            "model_id": "conflict",
            "variables": {
                "x": quantity("1", "m"),
                "y": quantity("1", "m"),
                "z": quantity("2", "m"),
            },
            "equations": [{"equation_id": "identity", "lhs": "x", "rhs": "x"}],
            "constraints": [
                {"constraint_id": "c1", "lhs": "x", "rhs": "y"},
                {"constraint_id": "c2", "lhs": "x", "rhs": "z"},
            ],
        })
        self.assertEqual(report["status"], "validation_findings")
        self.assertEqual(report["summary"]["constraint_conflicts"], 1)
        self.assertIsNotNone(report["diagnostics"])

    def test_invalid_contract_fails_closed(self):
        report = orchestrate_scientific_model_validation({
            "model_id": "invalid", "variables": {}, "equations": [],
        })
        self.assertEqual(report["status"], "validation_failed")
        self.assertEqual(report["pipeline_status"], "failed")
        self.assertEqual(report["stages"][0]["stage"], "scientific_model_validation")
        self.assertIsNone(report["constraint_analysis"])

    def test_dimension_mismatch_is_not_marked_valid(self):
        report = orchestrate_scientific_model_validation({
            "model_id": "dimensions",
            "variables": {
                "distance": quantity("2", "m"),
                "time": quantity("3", "s"),
            },
            "equations": [{"equation_id": "bad", "lhs": "distance", "rhs": "time"}],
        })
        self.assertEqual(report["status"], "validation_findings")
        self.assertGreater(report["summary"]["diagnostic_count"], 0)

    def test_optional_knowledge_graph_provenance_stage(self):
        with tempfile.TemporaryDirectory() as directory:
            graph = SQLiteKnowledgeGraph(Path(directory) / "knowledge.db")
            try:
                graph.add_source(KnowledgeSource(
                    source_id="source-1", source_type="paper",
                    uri="https://example.invalid/paper", title="Paper",
                    content_hash=hashlib.sha256(b"paper").hexdigest(),
                    observed_at=datetime.now(timezone.utc),
                ))
                graph.add_concept(KnowledgeConcept(
                    concept_id="claim-1", domain="physics",
                    concept_type="claim", label="Claim",
                ))
                graph.add_evidence(
                    evidence_id="evidence-1", subject_id="claim-1",
                    source_id="source-1",
                    excerpt_sha256=hashlib.sha256(b"excerpt").hexdigest(),
                )
                model = {
                    "model_id": "provenance-model",
                    "variables": {"x": quantity("2", "m")},
                    "equations": [{"equation_id": "eq-1", "lhs": "x", "rhs": "x"}],
                    "provenance": [{
                        "record_id": "eq-1", "subject_id": "claim-1",
                        "evidence_refs": [{
                            "evidence_id": "evidence-1", "source_id": "source-1"
                        }],
                    }],
                }
                report = orchestrate_scientific_model_validation(
                    model, knowledge_graph=graph
                )
                self.assertEqual(report["provenance"]["status"], "all_references_verified")
                self.assertEqual(report["summary"]["provenance_status"], "all_references_verified")
                self.assertEqual(
                    report["evidence_freshness"]["status"], "evidence_fresh_for_policy"
                )
                self.assertEqual(
                    report["summary"]["evidence_freshness_status"], "evidence_fresh_for_policy"
                )
                self.assertEqual(report["status"], "validated_for_supplied_values")
            finally:
                graph.close()

    def test_non_mapping_input_is_rejected(self):
        with self.assertRaises(TypeError):
            orchestrate_scientific_model_validation([])


if __name__ == "__main__":
    unittest.main()
