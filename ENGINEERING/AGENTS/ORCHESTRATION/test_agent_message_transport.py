"""End-to-end tests for signed Agent message durable transport."""
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ENGINEERING.AGENTS.ORCHESTRATION.agent_delivery_store import SQLiteAgentDeliveryStore
from ENGINEERING.AGENTS.ORCHESTRATION.agent_key_registry import SQLiteAgentKeyRegistry
from ENGINEERING.AGENTS.ORCHESTRATION.agent_message_auth import sign_agent_message
from ENGINEERING.AGENTS.ORCHESTRATION.agent_message_envelope import AgentMessageEnvelope
from ENGINEERING.AGENTS.ORCHESTRATION.agent_message_receipt_ledger import SQLiteMessageReceiptLedger
from ENGINEERING.AGENTS.ORCHESTRATION.agent_message_transport import AgentMessageTransport


class AgentMessageTransportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.delivery = SQLiteAgentDeliveryStore(database=root / "delivery.sqlite")
        self.registry = SQLiteAgentKeyRegistry(database=root / "keys.sqlite")
        self.receipts = SQLiteMessageReceiptLedger(database=root / "receipts.sqlite")
        self.private_key = Ed25519PrivateKey.generate()
        self.registry.enroll(
            agent_id="researcher", key_id="researcher-v1",
            public_key=self.private_key.public_key(),
        )
        self.transport = AgentMessageTransport(
            delivery_store=self.delivery,
            key_registry=self.registry,
            receipt_ledger=self.receipts,
        )
        self.envelope = AgentMessageEnvelope.create(
            orchestration_id="orch-transport", task_id="task-2",
            sender_agent="researcher", recipient_agent="analyst",
            payload={"answer": 42},
        )
        self.signed = sign_agent_message(
            self.envelope, key_id="researcher-v1",
            signing_key=self.private_key,
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_signed_message_round_trip_and_durable_receipt(self):
        self.assertTrue(self.transport.enqueue_signed(
            signed_message=self.signed, recipient_agent="analyst",
        ))
        received = self.transport.receive_next(recipient_agent="analyst")
        self.assertEqual(received.message_id, self.envelope.message_id)
        self.assertTrue(self.receipts.was_accepted(self.envelope.message_id))
        self.assertEqual(self.delivery.get(self.envelope.message_id)["state"], "accepted")
        self.assertIsNone(self.transport.receive_next(recipient_agent="analyst"))

    def test_enqueue_is_idempotent_but_changed_content_is_rejected(self):
        self.assertTrue(self.transport.enqueue_signed(
            signed_message=self.signed, recipient_agent="analyst",
        ))
        self.assertFalse(self.transport.enqueue_signed(
            signed_message=self.signed, recipient_agent="analyst",
        ))
        changed = dict(self.signed)
        changed["envelope"] = dict(self.signed["envelope"])
        changed["envelope"]["payload"] = {"answer": 43}
        with self.assertRaises(PermissionError):
            self.transport.enqueue_signed(
                signed_message=changed, recipient_agent="analyst",
            )

    def test_tampered_signature_is_rejected_without_receipt(self):
        tampered = dict(self.signed)
        tampered["envelope"] = dict(self.signed["envelope"])
        tampered["envelope"]["payload"] = {"answer": 0}
        self.transport.enqueue_signed(
            signed_message=tampered, recipient_agent="analyst",
        )
        with self.assertRaises(PermissionError):
            self.transport.receive_next(recipient_agent="analyst")
        self.assertFalse(self.receipts.was_accepted(self.envelope.message_id))
        self.assertEqual(self.delivery.get(self.envelope.message_id)["state"], "rejected")

    def test_receipt_commit_then_ack_failure_recovers_after_lease_expiry(self):
        self.transport.enqueue_signed(
            signed_message=self.signed, recipient_agent="analyst",
        )
        original_ack = self.delivery.acknowledge
        calls = {"count": 0}
        def fail_first_ack(**kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                raise OSError("simulated crash after receipt commit")
            return original_ack(**kwargs)
        self.delivery.acknowledge = fail_first_ack
        with self.assertRaisesRegex(OSError, "simulated crash"):
            self.transport.receive_next(recipient_agent="analyst", lease_seconds=1)
        self.assertTrue(self.receipts.was_accepted(self.envelope.message_id))
        self.assertEqual(self.delivery.get(self.envelope.message_id)["state"], "leased")
        self.delivery.acknowledge = original_ack

        # Force the lease deadline into the past to model worker/process restart.
        import sqlite3
        with sqlite3.connect(self.delivery.database) as db:
            db.execute(
                "UPDATE agent_message_delivery SET lease_until='2000-01-01T00:00:00+00:00' WHERE message_id=?",
                (self.envelope.message_id,),
            )
        received = self.transport.receive_next(recipient_agent="analyst")
        self.assertEqual(received.message_id, self.envelope.message_id)
        self.assertEqual(self.delivery.get(self.envelope.message_id)["state"], "accepted")

    def test_wrong_registered_key_is_rejected(self):
        other = Ed25519PrivateKey.generate()
        wrong_signed = sign_agent_message(
            self.envelope, key_id="researcher-v1", signing_key=other,
        )
        self.transport.enqueue_signed(
            signed_message=wrong_signed, recipient_agent="analyst",
        )
        with self.assertRaises(PermissionError):
            self.transport.receive_next(recipient_agent="analyst")
        self.assertFalse(self.receipts.was_accepted(self.envelope.message_id))


if __name__ == "__main__":
    unittest.main()
