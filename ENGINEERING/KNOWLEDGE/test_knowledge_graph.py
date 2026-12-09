from datetime import datetime, timezone
import hashlib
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

    def test_source_requires_sha256_digest(self):
        with self.assertRaises(ValueError):
            KnowledgeSource(
                "bad", "web", "https://example.org", "Bad", "not-a-hash",
                self.now,
            )


if __name__ == "__main__":
    unittest.main()
