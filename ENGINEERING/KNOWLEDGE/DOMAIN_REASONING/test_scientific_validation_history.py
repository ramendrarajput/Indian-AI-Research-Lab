import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_validation_history import (
    SQLiteScientificValidationHistory,
)


class TestScientificValidationHistory(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "history.sqlite"
        self.store = SQLiteScientificValidationHistory(self.path)
        self.when = datetime(2026, 12, 9, tzinfo=timezone.utc)

    def report(self, status="validated_for_supplied_values"):
        return {"model_id": "model-A", "status": status,
                "validation": {"record_count": 1, "physical_truth_determined": False}}

    def test_appends_separate_snapshots_and_verifies_chain(self):
        first = self.store.append_report(self.report(), event_id="event-1",
                                         recorded_at=self.when)
        second = self.store.append_report(self.report("validation_findings"),
                                          event_id="event-2",
                                          recorded_at=self.when)
        self.assertIsNone(first["previous_event_hash"])
        self.assertEqual(second["previous_event_hash"], first["event_hash"])
        self.assertEqual(self.store.verify_chain("model-A")["valid"], True)
        self.assertEqual(len(self.store.list_events("model-A")), 2)

    def test_report_is_returned_as_independent_snapshot(self):
        original = self.report()
        self.store.append_report(original, event_id="event-1", recorded_at=self.when)
        original["status"] = "tampered-in-memory"
        self.assertEqual(self.store.get_event("event-1")["status"],
                         "validated_for_supplied_values")

    def test_same_event_id_and_report_is_idempotent_on_retry(self):
        first = self.store.append_report(self.report(), event_id="retry-1",
                                         recorded_at=self.when)
        second = self.store.append_report(self.report(), event_id="retry-1")
        self.assertEqual(first["event_hash"], second["event_hash"])
        self.assertEqual(len(self.store.list_events("model-A")), 1)

    def test_rejects_duplicate_event_id_with_different_payload(self):
        self.store.append_report(self.report(), event_id="event-1",
                                 recorded_at=self.when)
        with self.assertRaises(ValueError):
            self.store.append_report(self.report("validation_findings"),
                                     event_id="event-1", recorded_at=self.when)

    def test_database_rejects_update_and_delete(self):
        self.store.append_report(self.report(), event_id="event-1",
                                 recorded_at=self.when)
        with sqlite3.connect(self.path) as connection:
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "UPDATE scientific_validation_events SET status='changed' WHERE event_id='event-1'"
                )
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "DELETE FROM scientific_validation_events WHERE event_id='event-1'"
                )

    def test_detects_tampered_report(self):
        self.store.append_report(self.report(), event_id="event-1",
                                 recorded_at=self.when)
        with sqlite3.connect(self.path) as connection:
            # Simulate a privileged database operator bypassing the application
            # append-only guard. The hash chain must still detect the tampering.
            connection.execute(
                "DROP TRIGGER trg_scientific_validation_no_update"
            )
            connection.execute(
                "UPDATE scientific_validation_events SET report_json=? WHERE event_id=?",
                ('{"model_id":"model-A","status":"tampered"}', "event-1"),
            )
        result = self.store.verify_chain("model-A")
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"], "report_digest_mismatch")

    def test_models_have_independent_chains(self):
        first = self.store.append_report(self.report(), event_id="a-1",
                                         recorded_at=self.when)
        other = {"model_id": "model-B", "status": "validation_findings"}
        second = self.store.append_report(other, event_id="b-1",
                                          recorded_at=self.when)
        self.assertIsNone(first["previous_event_hash"])
        self.assertIsNone(second["previous_event_hash"])
        self.assertTrue(self.store.verify_chain("model-A")["valid"])
        self.assertTrue(self.store.verify_chain("model-B")["valid"])

    def test_rejects_naive_timestamp_and_non_json_report(self):
        with self.assertRaises(ValueError):
            self.store.append_report(self.report(), event_id="bad-time",
                                     recorded_at=datetime(2026, 12, 9))
        with self.assertRaises(ValueError):
            self.store.append_report(
                {"model_id": "model-A", "status": "ok", "bad": object()},
                event_id="bad-json", recorded_at=self.when,
            )


if __name__ == "__main__":
    unittest.main()
