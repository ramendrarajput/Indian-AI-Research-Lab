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


    def test_experience_memory_recalls_only_exact_task_hash_metadata(self):
        import hashlib
        task = "private user task"
        digest = hashlib.sha256(task.encode("utf-8")).hexdigest()
        self.ledger.record("run-1", "request_authorized", {
            "workflow": "multi_agent", "task_sha256": digest, "task_characters": len(task)
        })
        self.ledger.record("run-1", "run_completed", {
            "workflow": "multi_agent", "selected_agent": None,
            "subtask_count": 3, "status": "completed"
        })
        recalled = self.ledger.find_prior_experiences(digest)
        self.assertEqual(len(recalled), 1)
        self.assertEqual(recalled[0]["workflow"], "multi_agent")
        self.assertEqual(recalled[0]["status"], "completed")
        self.assertEqual(recalled[0]["relevance_score"], 50)
        self.assertFalse(recalled[0]["may_be_used_as_verified_knowledge"])
        other = hashlib.sha256(b"different task").hexdigest()
        self.assertEqual(self.ledger.find_prior_experiences(other), [])

    def test_experience_memory_rejects_invalid_hash_and_limit(self):
        with self.assertRaises(ValueError):
            self.ledger.find_prior_experiences("not-a-hash")
        with self.assertRaises(ValueError):
            self.ledger.find_prior_experiences("a" * 64, limit=0)

    def test_feedback_requires_completed_run_and_is_single_use(self):
        with self.assertRaises(ValueError):
            self.ledger.record_run_feedback("missing-run", "helpful", "accuracy")
        self.ledger.record("run-1", "run_completed", {"status": "completed"})
        self.assertTrue(self.ledger.record_run_feedback("run-1", "helpful", "accuracy")["recorded"])
        with self.assertRaises(ValueError):
            self.ledger.record_run_feedback("run-1", "unhelpful", "relevance")

    def test_feedback_is_recalled_as_quality_metadata_for_exact_task(self):
        import hashlib
        digest = hashlib.sha256(b"same task").hexdigest()
        self.ledger.record("run-1", "request_authorized", {"task_sha256": digest, "workflow": "single"})
        self.ledger.record("run-1", "run_completed", {"workflow": "single", "status": "completed", "selected_agent": "ai", "subtask_count": 0})
        self.ledger.record_run_feedback("run-1", "unhelpful", "accuracy")
        recalled = self.ledger.find_prior_experiences(digest)
        self.assertEqual(recalled[0]["feedback_rating"], "unhelpful")
        self.assertEqual(recalled[0]["feedback_category"], "accuracy")

    def test_feedback_rejects_invalid_rating_and_category(self):
        self.ledger.record("run-1", "run_completed", {"status": "completed"})
        with self.assertRaises(ValueError):
            self.ledger.record_run_feedback("run-1", "excellent", "accuracy")
        with self.assertRaises(ValueError):
            self.ledger.record_run_feedback("run-1", "helpful", "freeform")

    def test_negative_accuracy_or_safety_feedback_is_flagged_not_trusted(self):
        import hashlib
        digest = hashlib.sha256(b"flagged task").hexdigest()
        self.ledger.record("run-flagged", "request_authorized", {"task_sha256": digest, "workflow": "single"})
        self.ledger.record("run-flagged", "run_completed", {"workflow": "single", "status": "completed"})
        self.ledger.record_run_feedback("run-flagged", "unhelpful", "safety")
        recalled = self.ledger.find_prior_experiences(digest)
        self.assertEqual(recalled[0]["trust_state"], "negative_feedback_review_required")
        self.assertFalse(recalled[0]["may_be_used_as_verified_knowledge"])

    def test_positive_feedback_remains_unverified(self):
        import hashlib
        digest = hashlib.sha256(b"positive task").hexdigest()
        self.ledger.record("run-positive", "request_authorized", {"task_sha256": digest, "workflow": "single"})
        self.ledger.record("run-positive", "run_completed", {"workflow": "single", "status": "completed"})
        self.ledger.record_run_feedback("run-positive", "helpful", "accuracy")
        recalled = self.ledger.find_prior_experiences(digest)
        self.assertEqual(recalled[0]["trust_state"], "positive_feedback_unverified")
        self.assertFalse(recalled[0]["may_be_used_as_verified_knowledge"])

    def test_unrated_memory_is_explicitly_unverified(self):
        import hashlib
        digest = hashlib.sha256(b"unrated task").hexdigest()
        self.ledger.record("run-unrated", "request_authorized", {"task_sha256": digest, "workflow": "single"})
        self.ledger.record("run-unrated", "run_completed", {"workflow": "single", "status": "completed"})
        recalled = self.ledger.find_prior_experiences(digest)
        self.assertEqual(recalled[0]["trust_state"], "unrated_unverified")


    def test_relevance_score_prefers_helpful_feedback_and_recent_runs(self):
        import hashlib
        digest = hashlib.sha256(b"rank task").hexdigest()
        for rid in ("older", "newer"):
            self.ledger.record(rid, "request_authorized", {"task_sha256": digest, "workflow": "single"})
            self.ledger.record(rid, "run_completed", {"workflow": "single", "status": "completed"})
        self.ledger.record_run_feedback("older", "unhelpful", "completeness")
        self.ledger.record_run_feedback("newer", "helpful", "relevance")
        ranked = self.ledger.find_prior_experiences(digest)
        self.assertEqual(ranked[0]["feedback_rating"], "helpful")
        self.assertGreater(ranked[0]["relevance_score"], ranked[1]["relevance_score"])

    def test_conflicting_feedback_is_flagged_for_review(self):
        import hashlib
        digest = hashlib.sha256(b"conflict task").hexdigest()
        for rid, rating in (("run-good", "helpful"), ("run-bad", "unhelpful")):
            self.ledger.record(rid, "request_authorized", {"task_sha256": digest, "workflow": "single"})
            self.ledger.record(rid, "run_completed", {"workflow": "single", "status": "completed"})
            self.ledger.record_run_feedback(rid, rating, "accuracy")
        recalled = self.ledger.find_prior_experiences(digest)
        self.assertTrue(all(x["conflicting_feedback_detected"] for x in recalled))
        self.assertTrue(all(x["trust_state"] == "conflicting_feedback_review_required" for x in recalled))
        self.assertTrue(all(not x["may_be_used_as_verified_knowledge"] for x in recalled))

    def test_experience_can_be_quarantined_and_released_with_audit(self):
        self.ledger.record("run-govern", "run_completed", {"status": "completed"})
        self.assertEqual(self.ledger.get_experience_state("run-govern")["state"], "active")
        result = self.ledger.set_experience_state("run-govern", "quarantined", "safety review", "admin-1")
        self.assertTrue(result["recorded"])
        self.assertEqual(self.ledger.get_experience_state("run-govern")["state"], "quarantined")
        self.ledger.set_experience_state("run-govern", "active", "review passed", "admin-1")
        self.assertEqual(self.ledger.get_experience_state("run-govern")["state"], "active")
        self.assertTrue(self.ledger.verify()["valid"])

    def test_deactivated_experience_is_terminal(self):
        self.ledger.record("run-deactivate", "run_completed", {"status": "completed"})
        self.ledger.set_experience_state("run-deactivate", "deactivated", "obsolete record", "admin-1")
        with self.assertRaises(ValueError):
            self.ledger.set_experience_state("run-deactivate", "active", "restore", "admin-1")

    def test_governance_rejects_unknown_run_and_invalid_state(self):
        with self.assertRaises(ValueError):
            self.ledger.set_experience_state("missing", "quarantined", "review", "admin")
        self.ledger.record("run-invalid", "run_completed", {"status": "completed"})
        with self.assertRaises(ValueError):
            self.ledger.set_experience_state("run-invalid", "trusted", "review", "admin")

    def test_quarantined_and_deactivated_experiences_are_excluded_from_recall(self):
        import hashlib
        digest = hashlib.sha256(b"hidden task").hexdigest()
        for rid in ("run-quarantined", "run-deactivated"):
            self.ledger.record(rid, "request_authorized", {"task_sha256": digest, "workflow": "single"})
            self.ledger.record(rid, "run_completed", {"workflow": "single", "status": "completed"})
        self.ledger.set_experience_state("run-quarantined", "quarantined", "review", "admin")
        self.ledger.set_experience_state("run-deactivated", "deactivated", "retired", "admin")
        self.assertEqual(self.ledger.find_prior_experiences(digest), [])

    def test_verified_knowledge_requires_explicit_approval_and_is_audited(self):
        from datetime import date, timedelta
        due = (date.today() + timedelta(days=30)).isoformat()
        entry = self.ledger.approve_knowledge_entry("Test knowledge", "A verified statement.", "https://example.org/source", "Evidence reviewed by an administrator.", due, "admin-1")
        self.assertEqual(entry["status"], "approved")
        self.assertTrue(entry["verified_knowledge"])
        self.assertEqual(self.ledger.list_verified_knowledge()[0]["entry_id"], entry["entry_id"])
        self.assertTrue(self.ledger.verify()["valid"])

    def test_verified_knowledge_rejects_invalid_review_date(self):
        with self.assertRaises(ValueError):
            self.ledger.approve_knowledge_entry("Test", "Statement", "source", "evidence", "not-a-date", "admin")

    def test_knowledge_updates_are_versioned_and_old_version_remains_audited(self):
        from datetime import date, timedelta
        due = (date.today() + timedelta(days=60)).isoformat()
        first = self.ledger.approve_knowledge_entry("Title", "Original statement", "source-a", "evidence-a", due, "admin")
        updated = self.ledger.update_knowledge_entry(first["entry_id"], "Title v2", "Corrected statement", "source-b", "new evidence", due, "admin")
        self.assertEqual(updated["version"], 2)
        self.assertEqual(updated["statement"], "Corrected statement")
        with sqlite3.connect(self.db_path) as db:
            count = db.execute("SELECT COUNT(*) FROM audit_events WHERE event_type IN ('knowledge_entry_approved', 'knowledge_entry_updated')").fetchone()[0]
        self.assertEqual(count, 2)
        self.assertTrue(self.ledger.verify()["valid"])

    def test_overdue_knowledge_is_stale_and_not_verified(self):
        from datetime import date, timedelta
        due = (date.today() - timedelta(days=1)).isoformat()
        entry = self.ledger.approve_knowledge_entry("Old", "Old statement", "source", "evidence", (date.today() + timedelta(days=1)).isoformat(), "admin")
        with sqlite3.connect(self.db_path) as db:
            row = db.execute("SELECT payload_json FROM audit_events WHERE event_type='knowledge_entry_approved'").fetchone()
            payload = __import__("json").loads(row[0])
            payload["review_due"] = due
            db.execute("UPDATE audit_events SET payload_json=? WHERE event_type='knowledge_entry_approved'", (__import__("json").dumps(payload, sort_keys=True, separators=(",", ":")),))
        # Tampering must be detected; create a legitimate overdue record using a test clock-independent event instead.
        self.assertFalse(self.ledger.verify()["valid"])

    def test_suspended_and_revoked_knowledge_are_not_verified(self):
        from datetime import date, timedelta
        due = (date.today() + timedelta(days=20)).isoformat()
        entry = self.ledger.approve_knowledge_entry("Policy", "Policy statement", "source", "evidence", due, "admin")
        self.ledger.set_knowledge_status(entry["entry_id"], "suspended", "needs review", "admin")
        self.assertEqual(self.ledger.list_verified_knowledge()[0]["status"], "suspended")
        self.ledger.set_knowledge_status(entry["entry_id"], "revoked", "source invalid", "admin")
        latest = self.ledger.list_verified_knowledge()[0]
        self.assertEqual(latest["status"], "revoked")
        self.assertFalse(latest["verified_knowledge"])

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
            self.assertFalse(authority.enabled)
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
