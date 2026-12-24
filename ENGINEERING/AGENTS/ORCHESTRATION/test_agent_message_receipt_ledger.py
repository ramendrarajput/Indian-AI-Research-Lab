"""Tests for durable Agent message replay protection."""
import tempfile
import threading
import unittest
from pathlib import Path

from ENGINEERING.AGENTS.ORCHESTRATION.agent_message_envelope import AgentMessageEnvelope
from ENGINEERING.AGENTS.ORCHESTRATION.agent_message_receipt_ledger import (
    MessageIdentityConflict, MessageReplayError, SQLiteMessageReceiptLedger,
)


class SQLiteMessageReceiptLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = Path(self.temp.name) / "receipts.sqlite"
        self.ledger = SQLiteMessageReceiptLedger(database=self.database)
        self.message = AgentMessageEnvelope.create(
            orchestration_id="orch-ledger", task_id="task-1",
            sender_agent="researcher", recipient_agent="analyst",
            payload={"result": ["verified"]},
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_first_acceptance_persists_receipt(self):
        accepted_at = self.ledger.accept(self.message)
        self.assertTrue(accepted_at)
        self.assertTrue(self.ledger.was_accepted(self.message.message_id))
        receipt = self.ledger.get_receipt(self.message.message_id)
        self.assertEqual(receipt["sender_agent"], "researcher")
        self.assertEqual(receipt["recipient_agent"], "analyst")

    def test_duplicate_message_id_is_rejected(self):
        self.ledger.accept(self.message)
        with self.assertRaises(MessageReplayError):
            self.ledger.accept(self.message)

    def test_same_message_id_with_changed_content_is_conflict(self):
        self.ledger.accept(self.message)
        changed = AgentMessageEnvelope(
            schema_version=self.message.schema_version,
            message_id=self.message.message_id,
            orchestration_id=self.message.orchestration_id,
            task_id=self.message.task_id,
            sender_agent=self.message.sender_agent,
            recipient_agent=self.message.recipient_agent,
            message_type=self.message.message_type,
            created_at=self.message.created_at,
            provenance_task_ids=self.message.provenance_task_ids,
            payload={"result": ["substituted"]},
        )
        with self.assertRaises(MessageIdentityConflict):
            self.ledger.accept(changed)

    def test_restart_preserves_replay_state(self):
        self.ledger.accept(self.message)
        self.ledger = SQLiteMessageReceiptLedger(database=self.database)
        with self.assertRaises(MessageReplayError):
            self.ledger.accept(self.message)

    def test_concurrent_duplicate_delivery_accepts_exactly_once(self):
        barrier = threading.Barrier(8)
        outcomes = []
        lock = threading.Lock()
        def deliver():
            barrier.wait()
            try:
                result = self.ledger.accept(self.message)
                value = ("accepted", result)
            except MessageReplayError:
                value = ("rejected", None)
            with lock:
                outcomes.append(value)
        threads = [threading.Thread(target=deliver) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertEqual(sum(kind == "accepted" for kind, _ in outcomes), 1)
        self.assertEqual(sum(kind == "rejected" for kind, _ in outcomes), 7)

    def test_missing_receipt_and_invalid_lookup(self):
        self.assertIsNone(self.ledger.get_receipt(self.message.message_id))
        with self.assertRaises(ValueError):
            self.ledger.was_accepted(" ")


if __name__ == "__main__":
    unittest.main()
