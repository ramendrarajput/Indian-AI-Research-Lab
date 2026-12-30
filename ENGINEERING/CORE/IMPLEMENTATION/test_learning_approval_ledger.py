"""Tests for Learning approval transaction sequencing and fail-closed behavior."""
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock
from ENGINEERING.CORE.IMPLEMENTATION.learning_approval_ledger import PostgreSQLLearningApprovalLedger


class LearningApprovalLedgerTests(unittest.TestCase):
    def setUp(self):
        self.conn = MagicMock()
        self.cur = self.conn.cursor.return_value
        self.ledger = PostgreSQLLearningApprovalLedger(connection_factory=lambda: self.conn)
        self.now = datetime.now(timezone.utc)
        self.digest = "a" * 64
        self.resource = "learning-proposal:sha256:" + self.digest

    def args(self):
        return dict(approval_reference="approval-1", idempotency_key="key-1",
                    principal_id="agent-1", reviewer_id="reviewer-1",
                    proposal_id="proposal-1", proposal_digest=self.digest,
                    action=self.ledger.ACTION, resource=self.resource,
                    policy_version="policy-v1", now=self.now)

    def approval_row(self, proposer="agent-1", status="ISSUED"):
        return ("approval-1", "proposal-1", self.digest, proposer, "reviewer-1",
                self.ledger.ACTION, self.resource, "policy-v1",
                self.now-timedelta(minutes=1), self.now+timedelta(minutes=5), status)

    def test_invalid_request_does_not_open_connection(self):
        factory = MagicMock()
        ledger = PostgreSQLLearningApprovalLedger(connection_factory=factory)
        args = self.args()
        args["approval_reference"] = ""
        self.assertFalse(ledger.authorize_and_consume(**args).allowed)
        factory.assert_not_called()

    def test_committed_retry_is_idempotent(self):
        self.cur.fetchone.return_value = (
            "event-1", "approval-1", "proposal-1", self.digest,
            "agent-1", "reviewer-1", self.ledger.ACTION, self.resource, "policy-v1")
        result = self.ledger.authorize_and_consume(**self.args())
        self.assertTrue(result.allowed)
        self.assertTrue(result.idempotent_replay)
        self.assertEqual(result.event_id, "event-1")
        self.conn.commit.assert_called_once()

    def test_idempotency_key_cannot_be_rebound(self):
        self.cur.fetchone.return_value = (
            "event-1", "different-approval", "proposal-1", self.digest,
            "agent-1", "reviewer-1", self.ledger.ACTION, self.resource, "policy-v1")
        result = self.ledger.authorize_and_consume(**self.args())
        self.assertFalse(result.allowed)
        self.assertEqual(result.reason, "idempotency_key_conflict")
        self.conn.rollback.assert_called_once()

    def test_missing_approval_fails_closed(self):
        self.cur.fetchone.side_effect = [None, None]
        result = self.ledger.authorize_and_consume(**self.args())
        self.assertFalse(result.allowed)
        self.assertEqual(result.reason, "approval_not_found")
        self.conn.rollback.assert_called_once()

    def test_audit_event_outbox_and_consumption_share_one_commit(self):
        self.cur.fetchone.side_effect = [None, self.approval_row()]
        self.cur.rowcount = 1
        result = self.ledger.authorize_and_consume(**self.args())
        self.assertTrue(result.allowed)
        self.assertEqual(result.reason, "committed")
        self.assertEqual(self.cur.execute.call_count, 5)
        self.conn.commit.assert_called_once()
        self.conn.rollback.assert_not_called()

    def test_outbox_insert_failure_rolls_back_transaction(self):
        self.cur.fetchone.side_effect = [None, self.approval_row()]
        self.cur.execute.side_effect = [None, None, None, RuntimeError("outbox unavailable")]
        with self.assertRaisesRegex(RuntimeError, "outbox unavailable"):
            self.ledger.authorize_and_consume(**self.args())
        self.conn.rollback.assert_called_once()
        self.conn.commit.assert_not_called()

    def test_self_approval_is_rejected(self):
        self.cur.fetchone.side_effect = [None, self.approval_row(proposer="reviewer-1")]
        result = self.ledger.authorize_and_consume(**self.args())
        self.assertFalse(result.allowed)
        self.assertEqual(result.reason, "self_approval_forbidden")


if __name__ == "__main__":
    unittest.main()
