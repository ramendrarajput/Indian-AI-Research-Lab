import tempfile
import unittest
from pathlib import Path

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.dimensional_analysis import quantity
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_evidence_revalidation import (
    revalidate_after_evidence_change,
)
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_validation_history import (
    SQLiteScientificValidationHistory,
)


def freshness(status="fresh", content_hash="a" * 64):
    return {
        "model_id": "model-1",
        "policy": {"evaluated_at": "2026-12-09T00:00:00+00:00"},
        "references": [{
            "record_id": "eq-1", "evidence_id": "e-1", "source_id": "s-1",
            "source_content_hash": content_hash,
            "freshness_status": status, "content_hash_status": "verified",
            "findings": [],
        }],
    }


def model():
    return {
        "model_id": "model-1",
        "variables": {"x": quantity("2", "m")},
        "equations": [{"equation_id": "eq-1", "lhs": "x", "rhs": "x"}],
    }


class TestScientificEvidenceRevalidation(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.history = SQLiteScientificValidationHistory(
            Path(self.temp.name) / "history.db"
        )

    def test_no_evidence_change_does_not_execute_or_append(self):
        result = revalidate_after_evidence_change(
            model(), previous_freshness_report=freshness(),
            current_freshness_report=freshness(),
            validation_history=self.history, new_event_id="no-change",
            previous_validation_event_id="old-run",
        )
        self.assertEqual(result["status"], "no_revalidation_required")
        self.assertFalse(result["revalidation_executed"])
        self.assertEqual(self.history.list_events("model-1"), [])

    def test_changed_evidence_runs_and_persists_linked_report(self):
        result = revalidate_after_evidence_change(
            model(), previous_freshness_report=freshness(),
            current_freshness_report=freshness("stale", "b" * 64),
            validation_history=self.history, new_event_id="revalidation-2",
            previous_validation_event_id="validation-1",
        )
        self.assertEqual(result["status"], "revalidation_completed")
        self.assertTrue(result["revalidation_executed"])
        self.assertTrue(result["history_persisted"])
        event = self.history.get_event("revalidation-2")
        self.assertEqual(
            event["report"]["validation_lineage"]["previous_validation_event_id"],
            "validation-1",
        )
        self.assertEqual(
            event["report"]["validation_lineage"]["new_validation_event_id"],
            "revalidation-2",
        )
        self.assertTrue(self.history.verify_chain("model-1")["valid"])

    def test_persistence_failure_is_not_reported_as_audited_success(self):
        class BrokenHistory:
            def append_report(self, report, *, event_id):
                raise OSError("disk unavailable")
        result = revalidate_after_evidence_change(
            model(), previous_freshness_report=freshness(),
            current_freshness_report=freshness("stale"),
            validation_history=BrokenHistory(), new_event_id="failed-run",
        )
        self.assertEqual(result["status"], "revalidation_persistence_failed")
        self.assertTrue(result["revalidation_executed"])
        self.assertFalse(result["history_persisted"])

    def test_rejects_model_identity_mismatch(self):
        with self.assertRaises(ValueError):
            revalidate_after_evidence_change(
                {"model_id": "different"}, previous_freshness_report=freshness(),
                current_freshness_report=freshness(),
                validation_history=self.history, new_event_id="bad-model",
            )

    def test_rejects_empty_event_id(self):
        with self.assertRaises(ValueError):
            revalidate_after_evidence_change(
                model(), previous_freshness_report=freshness(),
                current_freshness_report=freshness("stale"),
                validation_history=self.history, new_event_id="",
            )


if __name__ == "__main__":
    unittest.main()
