import tempfile
import unittest
from pathlib import Path

from ENGINEERING.AGENTS.authority_audit import AuditLedger
from ENGINEERING.AGENTS.approval_engine import (
    AGENT_PERMISSIONS,
    ApprovalError,
    ApprovalExpired,
    ApprovalStore,
)


class ApprovalEngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        path = Path(self.temp.name) / "authority.sqlite3"
        self.audit = AuditLedger(path)
        self.store = ApprovalStore(path, self.audit)

    def tearDown(self):
        self.temp.cleanup()

    def _request(self):
        return self.store.create(
            requester_id="web-agent-client",
            agent_id="engineering",
            action_type="code_commit",
            action_summary="Commit reviewed patch to feature branch",
            expires_in_minutes=60,
        )

    def test_every_agent_has_least_privilege_profile(self):
        self.assertEqual(len(AGENT_PERMISSIONS), 12)
        for profile in AGENT_PERMISSIONS.values():
            self.assertNotIn("shell", profile["allowed"])
            self.assertIn("deployment", profile["denied"])
            self.assertIn("code_commit", profile["approval_required_for"])

    def test_approval_is_pending_until_human_decision(self):
        request = self._request()
        self.assertEqual(request["status"], "pending")
        self.assertEqual(self.store.list(status="pending")[0]["approval_id"], request["approval_id"])

    def test_approval_requires_exact_scope_and_is_one_time(self):
        request = self._request()
        approved = self.store.decide(
            request["approval_id"], decision="approve", actor="admin", note="Reviewed"
        )
        self.assertEqual(approved["status"], "approved")
        with self.assertRaises(ApprovalError):
            self.store.consume(
                request["approval_id"], agent_id="engineering",
                action_type="deployment", action_summary="Commit reviewed patch to feature branch"
            )
        consumed = self.store.consume(
            request["approval_id"], agent_id="engineering",
            action_type="code_commit", action_summary="Commit reviewed patch to feature branch"
        )
        self.assertEqual(consumed["status"], "consumed")
        with self.assertRaises(ApprovalError):
            self.store.consume(
                request["approval_id"], agent_id="engineering",
                action_type="code_commit", action_summary="Commit reviewed patch to feature branch"
            )

    def test_rejected_approval_cannot_be_consumed(self):
        request = self._request()
        self.store.decide(request["approval_id"], decision="reject", actor="admin")
        with self.assertRaises(ApprovalError):
            self.store.consume(
                request["approval_id"], agent_id="engineering",
                action_type="code_commit", action_summary="Commit reviewed patch to feature branch"
            )

    def test_revoke_approved_unused_request(self):
        request = self._request()
        self.store.decide(request["approval_id"], decision="approve", actor="admin")
        revoked = self.store.decide(request["approval_id"], decision="revoke", actor="admin")
        self.assertEqual(revoked["status"], "revoked")

    def test_expired_approval_cannot_be_consumed(self):
        request = self._request()
        self.store.decide(request["approval_id"], decision="approve", actor="admin")
        with self.store._connect() as db:
            db.execute(
                "UPDATE approval_requests SET expires_at=0 WHERE approval_id=?",
                (request["approval_id"],),
            )
        with self.assertRaises(ApprovalExpired):
            self.store.consume(
                request["approval_id"], agent_id="engineering",
                action_type="code_commit", action_summary="Commit reviewed patch to feature branch"
            )

    def test_unknown_agent_and_invalid_expiry_are_rejected(self):
        with self.assertRaises(ValueError):
            self.store.create(
                requester_id="u", agent_id="root", action_type="deployment",
                action_summary="deploy", expires_in_minutes=60
            )
        with self.assertRaises(ValueError):
            self.store.create(
                requester_id="u", agent_id="engineering", action_type="deployment",
                action_summary="deploy", expires_in_minutes=1
            )


if __name__ == "__main__":
    unittest.main()
