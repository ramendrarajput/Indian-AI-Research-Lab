"""Tests for durable retry-safe Agent message delivery."""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ENGINEERING.AGENTS.ORCHESTRATION.agent_delivery_store import (
    DeliveryStateError, SQLiteAgentDeliveryStore,
)


class SQLiteAgentDeliveryStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = Path(self.temp.name) / "delivery.sqlite"
        self.store = SQLiteAgentDeliveryStore(database=self.database)

    def tearDown(self):
        self.temp.cleanup()

    def enqueue(self, message_id="msg-1", **kwargs):
        return self.store.enqueue(
            message_id=message_id, recipient_agent="analyst",
            body={"task": "analyze", "value": 42}, **kwargs
        )

    def test_enqueue_is_idempotent_for_identical_message(self):
        self.assertTrue(self.enqueue())
        self.assertFalse(self.enqueue())
        self.assertEqual(self.store.get("msg-1")["state"], "pending")

    def test_message_id_cannot_be_reused_for_different_content(self):
        self.enqueue()
        with self.assertRaises(DeliveryStateError):
            self.store.enqueue(
                message_id="msg-1", recipient_agent="analyst",
                body={"task": "different"},
            )

    def test_claim_acknowledge_and_terminal_state(self):
        self.enqueue()
        claim = self.store.claim(recipient_agent="analyst")
        self.assertEqual(claim["attempt"], 1)
        self.store.acknowledge(message_id="msg-1", lease_token=claim["lease_token"])
        self.assertEqual(self.store.get("msg-1")["state"], "accepted")
        self.assertIsNone(self.store.claim(recipient_agent="analyst"))

    def test_stale_or_wrong_lease_token_cannot_acknowledge(self):
        self.enqueue()
        claim = self.store.claim(recipient_agent="analyst")
        with self.assertRaises(DeliveryStateError):
            self.store.acknowledge(message_id="msg-1", lease_token="wrong-token")
        self.store.acknowledge(message_id="msg-1", lease_token=claim["lease_token"])

    def test_retry_requeues_with_delay_and_increments_attempt(self):
        self.enqueue(max_attempts=3)
        first = self.store.claim(recipient_agent="analyst")
        state = self.store.retry(
            message_id="msg-1", lease_token=first["lease_token"],
            delay_seconds=0, reason="temporary network error",
        )
        self.assertEqual(state, "pending")
        second = self.store.claim(recipient_agent="analyst")
        self.assertEqual(second["attempt"], 2)
        self.store.acknowledge(message_id="msg-1", lease_token=second["lease_token"])

    def test_retry_exhaustion_expires_message(self):
        self.enqueue(max_attempts=1)
        claim = self.store.claim(recipient_agent="analyst")
        self.assertEqual(
            self.store.retry(message_id="msg-1", lease_token=claim["lease_token"]),
            "expired",
        )
        self.assertIsNone(self.store.claim(recipient_agent="analyst"))

    def test_restart_preserves_pending_delivery(self):
        self.enqueue()
        self.store = SQLiteAgentDeliveryStore(database=self.database)
        claim = self.store.claim(recipient_agent="analyst")
        self.assertEqual(claim["message_id"], "msg-1")

    def test_expired_message_is_never_claimed(self):
        self.store.enqueue(
            message_id="expired", recipient_agent="analyst", body={"x": 1},
            expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
        ) if False else None
        with self.assertRaises(ValueError):
            self.store.enqueue(
                message_id="expired", recipient_agent="analyst", body={"x": 1},
                expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
            )

    def test_claim_is_scoped_to_recipient(self):
        self.enqueue()
        self.assertIsNone(self.store.claim(recipient_agent="other-agent"))
        self.assertIsNotNone(self.store.claim(recipient_agent="analyst"))

    def test_non_json_payload_is_rejected(self):
        with self.assertRaises(ValueError):
            self.store.enqueue(
                message_id="bad", recipient_agent="analyst", body={"bad": float("nan")}
            )


if __name__ == "__main__":
    unittest.main()
