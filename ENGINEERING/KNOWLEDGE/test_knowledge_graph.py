from datetime import datetime, timezone
import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path

from ENGINEERING.KNOWLEDGE.knowledge_graph import (
    KnowledgeConcept,
    KnowledgeRelation,
    KnowledgeSource,
    SQLiteKnowledgeGraph,
)


class TestSQLiteKnowledgeGraph(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.graph = SQLiteKnowledgeGraph(Path(self.temp.name) / "knowledge.db")
        self.now = datetime.now(timezone.utc)
        self.source = KnowledgeSource(
            "src-1", "research-paper", "https://example.org/paper",
            "Example source", hashlib.sha256(b"source").hexdigest(),
            self.now, "reviewed",
        )
        self.graph.add_source(self.source)
        self.graph.add_concept(KnowledgeConcept(
            "physics:mass", "physics", "quantity", "Mass",
            "Measure of inertia", {"unit": "kg"},
        ))
        self.graph.add_concept(KnowledgeConcept(
            "biology:cell", "biology", "structure", "Cell",
        ))

    def tearDown(self):
        self.graph.close()
        self.temp.cleanup()

    def test_relation_requires_existing_source_and_concepts(self):
        relation = KnowledgeRelation(
            "rel-1", "physics:mass", "analogous_to",
            "biology:cell", "src-1", 0.75,
        )
        self.graph.add_relation(relation)
        found = self.graph.relations_from("physics:mass", "analogous_to")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["source_id"], "src-1")
        self.assertEqual(found[0]["confidence"], 0.75)

    def test_foreign_keys_reject_unprovenanced_relation(self):
        relation = KnowledgeRelation(
            "rel-missing", "physics:mass", "related_to",
            "biology:cell", "missing-source",
        )
        with self.assertRaises(Exception):
            self.graph.add_relation(relation)

    def test_domain_query_and_structured_attributes(self):
        concepts = self.graph.concepts_in_domain("physics")
        self.assertEqual([item["concept_id"] for item in concepts], ["physics:mass"])
        self.assertEqual(concepts[0]["attributes"], {"unit": "kg"})

    def test_invalid_confidence_and_time_window_rejected(self):
        with self.assertRaises(ValueError):
            KnowledgeRelation(
                "bad-confidence", "physics:mass", "related_to",
                "biology:cell", "src-1", 1.1,
            )
        with self.assertRaises(ValueError):
            KnowledgeRelation(
                "bad-window", "physics:mass", "related_to",
                "biology:cell", "src-1", 0.5,
                self.now, datetime(2000, 1, 1, tzinfo=timezone.utc),
            )

    def test_bounded_traversal_respects_depth_node_limit_and_cycles(self):
        self.graph.add_concept(KnowledgeConcept(
            "math:number", "mathematics", "concept", "Number",
        ))
        self.graph.add_relation(KnowledgeRelation(
            "rel-physics-biology", "physics:mass", "related_to",
            "biology:cell", "src-1",
        ))
        self.graph.add_relation(KnowledgeRelation(
            "rel-biology-math", "biology:cell", "related_to",
            "math:number", "src-1",
        ))
        self.graph.add_relation(KnowledgeRelation(
            "rel-math-physics", "math:number", "related_to",
            "physics:mass", "src-1",
        ))

        shallow = self.graph.bounded_traversal("physics:mass", max_depth=1)
        self.assertEqual(
            [(item["concept"]["concept_id"], item["depth"]) for item in shallow],
            [("physics:mass", 0), ("biology:cell", 1)],
        )
        bounded = self.graph.bounded_traversal(
            "physics:mass", max_depth=8, max_nodes=2
        )
        self.assertEqual(len(bounded), 2)
        self.assertEqual(bounded[1]["via_relation"]["relation_id"], "rel-physics-biology")

    def test_bounded_traversal_rejects_invalid_limits_and_unknown_root(self):
        with self.assertRaises(ValueError):
            self.graph.bounded_traversal("physics:mass", max_depth=9)
        with self.assertRaises(ValueError):
            self.graph.bounded_traversal("physics:mass", max_nodes=0)
        with self.assertRaises(KeyError):
            self.graph.bounded_traversal("missing:concept")

    def test_persistent_evidence_preserves_disagreement_and_source(self):
        relation = KnowledgeRelation(
            "rel-evidence", "physics:mass", "related_to",
            "biology:cell", "src-1",
        )
        self.graph.add_relation(relation)
        self.graph.add_evidence(
            evidence_id="evidence-support", subject_id="rel-evidence",
            source_id="src-1", excerpt_sha256=hashlib.sha256(b"supports").hexdigest(),
            stance="supports", confidence=0.8, created_at=self.now,
        )
        self.graph.add_evidence(
            evidence_id="evidence-refute", subject_id="rel-evidence",
            source_id="src-1", excerpt_sha256=hashlib.sha256(b"refutes").hexdigest(),
            stance="refutes", confidence=0.6, created_at=self.now,
        )
        report = self.graph.evidence_report("rel-evidence")
        self.assertTrue(report["has_disagreement"])
        self.assertEqual(report["counts_by_stance"], {
            "supports": 1, "refutes": 1, "context": 0,
        })
        self.assertEqual(report["items"][0]["trust_level"], "reviewed")
        self.assertNotIn("truth_score", report)

    def test_persistent_evidence_is_immutable_and_requires_known_subject(self):
        digest = hashlib.sha256(b"evidence").hexdigest()
        args = dict(evidence_id="immutable", subject_id="physics:mass",
                    source_id="src-1", excerpt_sha256=digest, stance="supports",
                    created_at=self.now)
        self.graph.add_evidence(**args)
        self.graph.add_evidence(**args)  # exact replay is idempotent
        with self.assertRaises(ValueError):
            self.graph.add_evidence(**{**args, "stance": "refutes"})
        with self.assertRaises(KeyError):
            self.graph.add_evidence(**{**args, "evidence_id": "unknown", "subject_id": "missing"})

    def test_evidence_context_returns_bounded_source_linked_evidence_without_inference(self):
        self.graph.add_concept(KnowledgeConcept(
            "math:number", "mathematics", "concept", "Number",
        ))
        self.graph.add_relation(KnowledgeRelation(
            "rel-cross-domain", "physics:mass", "related_to",
            "biology:cell", "src-1",
        ))
        self.graph.add_evidence(
            evidence_id="support-cell", subject_id="biology:cell", source_id="src-1",
            excerpt_sha256=hashlib.sha256(b"supports").hexdigest(),
            stance="supports", confidence=0.7, created_at=self.now,
        )
        self.graph.add_evidence(
            evidence_id="refute-cell", subject_id="biology:cell", source_id="src-1",
            excerpt_sha256=hashlib.sha256(b"refutes").hexdigest(),
            stance="refutes", confidence=0.4, created_at=self.now,
        )
        context = self.graph.evidence_context("physics:mass", max_depth=1, max_nodes=2)
        self.assertEqual(len(context["items"]), 2)
        cell = context["items"][1]
        self.assertEqual(cell["concept"]["concept_id"], "biology:cell")
        self.assertTrue(cell["evidence"]["has_disagreement"])
        self.assertEqual(cell["evidence"]["counts_by_stance"]["supports"], 1)
        self.assertEqual(cell["evidence"]["counts_by_stance"]["refutes"], 1)
        self.assertTrue(context["has_any_disagreement"])
        self.assertFalse(context["inference_performed"])


    def test_evidence_assessment_classifies_disagreement_without_truth_score(self):
        self.graph.add_relation(KnowledgeRelation(
            "rel-assessment", "physics:mass", "related_to", "biology:cell", "src-1",
        ))
        self.graph.add_evidence(
            evidence_id="assessment-support", subject_id="rel-assessment", source_id="src-1",
            excerpt_sha256=hashlib.sha256(b"supports").hexdigest(), stance="supports",
            confidence=0.8, created_at=self.now,
        )
        self.graph.add_evidence(
            evidence_id="assessment-refute", subject_id="rel-assessment", source_id="src-1",
            excerpt_sha256=hashlib.sha256(b"refutes").hexdigest(), stance="refutes",
            confidence=0.5, created_at=self.now,
        )
        result = self.graph.evidence_assessment("rel-assessment")
        self.assertEqual(result["evidence_state"], "disputed")
        self.assertFalse(result["truth_determined"])
        self.assertFalse(result["inference_performed"])

    def test_legacy_database_migrates_additively_and_preserves_rows(self):
        legacy_path = Path(self.temp.name) / "legacy.db"
        legacy = sqlite3.connect(legacy_path)
        legacy.executescript("""
            CREATE TABLE knowledge_sources (
                source_id TEXT PRIMARY KEY, source_type TEXT NOT NULL,
                uri TEXT NOT NULL, title TEXT NOT NULL, content_hash TEXT NOT NULL,
                observed_at TEXT NOT NULL, trust_level TEXT NOT NULL
            );
            CREATE TABLE knowledge_concepts (
                concept_id TEXT PRIMARY KEY, domain TEXT NOT NULL,
                concept_type TEXT NOT NULL, label TEXT NOT NULL,
                description TEXT NOT NULL, attributes_json TEXT NOT NULL
            );
            CREATE TABLE knowledge_relations (
                relation_id TEXT PRIMARY KEY, subject_id TEXT NOT NULL,
                predicate TEXT NOT NULL, object_id TEXT NOT NULL,
                source_id TEXT NOT NULL, confidence REAL NOT NULL,
                valid_from TEXT, valid_until TEXT
            );
            INSERT INTO knowledge_sources VALUES
                ('legacy-source','paper','urn:legacy','Legacy',
                 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                 '2026-01-01T00:00:00+00:00','reviewed');
            INSERT INTO knowledge_concepts VALUES
                ('legacy:concept','legacy','entity','Legacy concept','', '{}');
        """)
        legacy.close()
        migrated = SQLiteKnowledgeGraph(legacy_path)
        try:
            self.assertIsNotNone(migrated.get_concept("legacy:concept"))
            self.assertEqual(migrated._connection.execute(
                "SELECT source_id FROM knowledge_sources"
            ).fetchone()[0], "legacy-source")
            self.assertEqual(migrated._connection.execute(
                "PRAGMA user_version"
            ).fetchone()[0], 1)
            self.assertEqual(migrated.evidence_report("legacy:concept")["items"], [])
        finally:
            migrated.close()

    def test_integrity_check_detects_tampered_evidence_hash(self):
        self.graph.add_evidence(
            evidence_id="integrity-evidence", subject_id="physics:mass",
            source_id="src-1", excerpt_sha256=hashlib.sha256(b"valid").hexdigest(),
            stance="supports", created_at=self.now,
        )
        self.assertTrue(self.graph.verify_integrity()["ok"])
        # Simulate out-of-band tampering by disabling the guard in this test DB.
        self.graph._connection.execute("DROP TRIGGER trg_evidence_immutable_update")
        self.graph._connection.execute(
            "UPDATE knowledge_evidence SET excerpt_sha256='tampered' "
            "WHERE evidence_id='integrity-evidence'"
        )
        report = self.graph.verify_integrity()
        self.assertFalse(report["ok"])
        self.assertIn("invalid_evidence_hash:integrity-evidence", report["errors"])

    def test_database_guards_evidence_append_only_and_subject_integrity(self):
        args = dict(
            evidence_id="guarded", subject_id="physics:mass", source_id="src-1",
            excerpt_sha256=hashlib.sha256(b"guarded").hexdigest(),
            stance="supports", created_at=self.now,
        )
        self.graph.add_evidence(**args)
        with self.assertRaises(sqlite3.IntegrityError):
            self.graph._connection.execute(
                "UPDATE knowledge_evidence SET stance='refutes' WHERE evidence_id='guarded'"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.graph._connection.execute(
                "DELETE FROM knowledge_evidence WHERE evidence_id='guarded'"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.graph._connection.execute(
                "INSERT INTO knowledge_evidence VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("bad-subject", "missing", "src-1", hashlib.sha256(b"x").hexdigest(),
                 "supports", 1.0, self.now.isoformat()),
            )

    def test_source_requires_sha256_digest(self):
        with self.assertRaises(ValueError):
            KnowledgeSource(
                "bad", "web", "https://example.org", "Bad", "not-a-hash",
                self.now,
            )


if __name__ == "__main__":
    unittest.main()
