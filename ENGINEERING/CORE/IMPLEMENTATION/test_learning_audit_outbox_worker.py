"""Unit tests for leased Learning audit outbox delivery."""
import hashlib
import json
import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock

from ENGINEERING.CORE.IMPLEMENTATION.learning_audit_outbox_worker import (
    LearningAuditOutboxWorker,
)


class LearningAuditOutboxWorkerTests(unittest.TestCase):
    def setUp(self):
        self.payload = {"event_id": "event-1", "decision": "ALLOW"}
        raw = json.dumps(self.payload, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False)
        self.digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        self.now = datetime.now(timezone.utc)
        self.publisher = MagicMock()
        self.worker = LearningAuditOutboxWorker(
            connection_factory=MagicMock(), publisher=self.publisher,
        )

    def test_empty_queue_is_noop(self):
        self.worker._claim = MagicMock(return_value=None)
        self.assertIsNone(self.worker.run_once(now=self.now))
        self.publisher.assert_not_called()

    def test_successful_publish_acknowledges_claimed_lease(self):
        self.worker._claim = MagicMock(return_value=(
            "event-1", self.payload, self.digest, "lease-1"))
        self.worker._mark_delivered = MagicMock(return_value=True)
        result = self.worker.run_once(now=self.now)
        self.assertTrue(result.delivered)
        self.publisher.assert_called_once_with("event-1", self.payload, self.digest)
        self.worker._mark_delivered.assert_called_once_with("event-1", "lease-1", self.now)

    def test_publish_failure_schedules_retry(self):
        self.worker._claim = MagicMock(return_value=(
            "event-1", self.payload, self.digest, "lease-1"))
        self.publisher.side_effect = OSError("sink offline")
        self.worker._mark_failed = MagicMock()
        result = self.worker.run_once(now=self.now)
        self.assertFalse(result.delivered)
        self.worker._mark_failed.assert_called_once()
        self.assertIn("sink offline", self.worker._mark_failed.call_args.args[2])

    def test_payload_digest_mismatch_is_not_published(self):
        self.worker._claim = MagicMock(return_value=(
            "event-1", self.payload, "0" * 64, "lease-1"))
        self.worker._mark_failed = MagicMock()
        result = self.worker.run_once(now=self.now)
        self.assertFalse(result.delivered)
        self.publisher.assert_not_called()
        self.worker._mark_failed.assert_called_once()

    def test_lost_lease_after_publish_is_reported(self):
        self.worker._claim = MagicMock(return_value=(
            "event-1", self.payload, self.digest, "lease-1"))
        self.worker._mark_delivered = MagicMock(return_value=False)
        result = self.worker.run_once(now=self.now)
        self.assertFalse(result.delivered)
        self.assertEqual(result.reason, "lease_lost_after_publish")

    def test_naive_datetime_is_rejected(self):
        from datetime import datetime
        with self.assertRaises(ValueError):
            self.worker.run_once(now=datetime(2026, 1, 1))


if __name__ == "__main__":
    unittest.main()
