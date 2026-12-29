import sqlite3
import tempfile
import unittest
from pathlib import Path

from ENGINEERING.AGENTS.authority_audit import (
    AuditIntegrityError,
    AuditLedger,
    ExecutionAuthority,
    ExecutionDisabledError,
)


class AuthorityAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "audit.sqlite3"
        self.ledger = AuditLedger(self.db_path)

    def tearDown(self):
        self.temp.cleanup()

    def test_hash_chain_verifies_after_appends(self):
        self.ledger.record("run-1", "request_authorized", {"task_sha256": "abc"})
        self.ledger.record("run-1", "run_completed", {"status": "ok"})
        result = self.ledger.verify()
        self.assertTrue(result["valid"])
        self.assertEqual(result["event_count"], 2)

    def test_update_and_delete_are_blocked(self):
        self.ledger.record("run-1", "request_authorized", {"safe": True})
        with sqlite3.connect(self.db_path) as db:
            with self.assertRaises(sqlite3.DatabaseError):
                db.execute("UPDATE audit_events SET event_type='tampered'")
            with self.assertRaises(sqlite3.DatabaseError):
                db.execute("DELETE FROM audit_events")

    def test_hash_chain_detects_direct_database_tampering(self):
        self.ledger.record("run-1", "request_authorized", {"safe": True})
        with sqlite3.connect(self.db_path) as db:
            db.execute("DROP TRIGGER audit_events_no_update")
            db.execute("UPDATE audit_events SET payload_json='{}'")
        with self.assertRaises(AuditIntegrityError):
            self.ledger.verify()

    def test_emergency_stop_blocks_requests(self):
        authority = ExecutionAuthority(self.ledger)
        authority.emergency_stop("test")
        self.assertFalse(authority.enabled)
        with self.assertRaises(ExecutionDisabledError):
            authority.authorize_request(run_id="r1", task="hello", workflow="single")

    def test_emergency_stop_persists_across_authority_instances(self):
        first = ExecutionAuthority(self.ledger)
        first.emergency_stop("test")
        second = ExecutionAuthority(self.ledger)
        self.assertFalse(second.enabled)
        with self.assertRaises(ExecutionDisabledError):
            second.authorize_request(run_id="r2", task="hello", workflow="single")

    def test_deployment_kill_switch_cannot_be_overridden_by_resume(self):
        import os
        previous = os.environ.get("BRAHMA_AGENT_EXECUTION_ENABLED")
        os.environ["BRAHMA_AGENT_EXECUTION_ENABLED"] = "false"
        try:
            authority = ExecutionAuthority(self.ledger)
            with self.assertRaises(ExecutionDisabledError):
                authority.resume("test")
            self.assertFalse(self.ledger.execution_enabled())
        finally:
            if previous is None:
                os.environ.pop("BRAHMA_AGENT_EXECUTION_ENABLED", None)
            else:
                os.environ["BRAHMA_AGENT_EXECUTION_ENABLED"] = previous

    def test_request_audit_stores_hash_not_prompt(self):
        authority = ExecutionAuthority(self.ledger)
        authority.authorize_request(run_id="r1", task="private prompt text", workflow="single")
        with sqlite3.connect(self.db_path) as db:
            payload = db.execute("SELECT payload_json FROM audit_events").fetchone()[0]
        self.assertNotIn("private prompt text", payload)
        self.assertIn("task_sha256", payload)


if __name__ == "__main__":
    unittest.main()
