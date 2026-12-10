import sqlite3
import tempfile
import unittest
from pathlib import Path

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_revalidation_queue import (
    SQLiteScientificRevalidationQueue,
)


class Decision:
    def __init__(self, allowed):
        self.allowed = allowed


class TestScientificRevalidationQueue(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.decisions = []
        self.queue = SQLiteScientificRevalidationQueue(
            Path(self.temp.name) / "queue.db",
            principal_id="agent:planner",
            authorizer=self.authorize,
        )

    def authorize(self, **request):
        self.decisions.append(request)
        return Decision(True)

    def plan(self):
        return {
            "execution_started": False,
            "revalidation_plan": [
                {"model_id": "model-B", "priority": 2,
                 "execution_authorized": False, "revalidation_required": True},
                {"model_id": "model-A", "priority": 0,
                 "execution_authorized": False, "revalidation_required": True},
            ],
        }

    def test_enqueue_orders_jobs_and_persists_journal(self):
        result = self.queue.enqueue_plan(self.plan(), idempotency_key="impact-001")
        self.assertEqual(result["status"], "queued")
        self.assertEqual([job["model_id"] for job in result["jobs"]], ["model-A", "model-B"])
        self.assertTrue(all(job["created"] for job in result["jobs"]))
        self.assertFalse(result["execution_started"])
        events = self.queue.list_events(job_id=result["jobs"][0]["job_id"])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event_type"], "enqueued")
        self.assertEqual(events[0]["new_status"], "queued")

    def test_event_hash_chain_detects_tampering(self):
        result = self.queue.enqueue_plan(self.plan(), idempotency_key="hash-chain")
        job_id = result["jobs"][0]["job_id"]
        verified = self.queue.verify_event_chain(job_id=job_id)
        self.assertTrue(verified["valid"])
        self.assertEqual(verified["verified_events"], 1)
        with sqlite3.connect(self.queue.database) as db:
            db.execute(
                "UPDATE scientific_revalidation_job_events SET event_type='tampered' WHERE job_id=?",
                (job_id,),
            )
        corrupted = self.queue.verify_event_chain(job_id=job_id)
        self.assertFalse(corrupted["valid"])
        self.assertEqual(corrupted["failed_sequence"], 1)
    def test_corrupt_event_chain_blocks_future_append(self):
        result = self.queue.enqueue_plan(self.plan(), idempotency_key="append-after-tamper")
        job_id = result["jobs"][0]["job_id"]
        with sqlite3.connect(self.queue.database) as db:
            db.execute(
                "UPDATE scientific_revalidation_job_events SET event_type='tampered' WHERE job_id=?",
                (job_id,),
            )
        with self.assertRaisesRegex(RuntimeError, "event journal integrity"):
            with self.queue._connect() as db:
                self.queue.append_event(
                    db, job_id=job_id, event_type="claimed",
                    previous_status="queued", new_status="running",
                    principal_id="agent:planner",
                    authorization_reason="test", created_at="2026-12-10T00:00:00+00:00",
                )
    def test_idempotent_enqueue_does_not_duplicate_jobs(self):
        first = self.queue.enqueue_plan(self.plan(), idempotency_key="impact-002")
        second = self.queue.enqueue_plan(self.plan(), idempotency_key="impact-002")
        self.assertEqual(len(self.queue.list_jobs()), 2)
        self.assertTrue(all(job["created"] for job in first["jobs"]))
        self.assertTrue(all(not job["created"] for job in second["jobs"]))

    def test_idempotency_key_cannot_be_reused_for_different_plan(self):
        self.queue.enqueue_plan(self.plan(), idempotency_key="impact-003")
        changed = self.plan()
        changed["revalidation_plan"][0]["priority"] = 9
        with self.assertRaises(ValueError):
            self.queue.enqueue_plan(changed, idempotency_key="impact-003")

    def test_denied_enqueue_and_read_fail_closed(self):
        denied = SQLiteScientificRevalidationQueue(
            Path(self.temp.name) / "denied.db",
            principal_id="agent:denied",
            authorizer=lambda **request: Decision(False),
        )
        with self.assertRaises(PermissionError):
            denied.enqueue_plan(self.plan(), idempotency_key="denied")
        with self.assertRaises(PermissionError):
            denied.list_jobs()

    def test_rejects_plan_claiming_execution_or_authority(self):
        plan = self.plan()
        plan["execution_started"] = True
        with self.assertRaises(ValueError):
            self.queue.enqueue_plan(plan, idempotency_key="unsafe")
        plan = self.plan()
        plan["revalidation_plan"][0]["execution_authorized"] = True
        with self.assertRaises(ValueError):
            self.queue.enqueue_plan(plan, idempotency_key="unsafe-2")

    def test_batch_enqueue_is_atomic_when_later_model_is_denied(self):
        denied_models = {"model-B"}

        def selective_authorizer(**request):
            return Decision(not any(
                request["resource"].endswith(f"/{model}/revalidation-queue")
                for model in denied_models
            ))

        queue = SQLiteScientificRevalidationQueue(
            Path(self.temp.name) / "atomic.db",
            principal_id="agent:planner",
            authorizer=selective_authorizer,
        )
        with self.assertRaises(PermissionError):
            queue.enqueue_plan(self.plan(), idempotency_key="atomic-denied")
        self.assertEqual(queue.list_jobs(), [])

    def test_non_finite_plan_payload_is_rejected_before_authorization_or_writes(self):
        plan = self.plan()
        plan["revalidation_plan"][0]["metadata"] = {"confidence": float("nan")}
        before = len(self.decisions)
        with self.assertRaises(ValueError):
            self.queue.enqueue_plan(plan, idempotency_key="non-finite")
        self.assertEqual(len(self.decisions), before)
        self.assertEqual(self.queue.list_jobs(), [])
    def test_duplicate_model_in_batch_is_rejected_before_writes(self):
        plan = self.plan()
        plan["revalidation_plan"].append(dict(plan["revalidation_plan"][0]))
        with self.assertRaisesRegex(ValueError, "duplicate model_id"):
            self.queue.enqueue_plan(plan, idempotency_key="duplicate-model")
        self.assertEqual(self.queue.list_jobs(), [])

    def test_rejects_invalid_priority_and_identifier(self):
        plan = self.plan()
        plan["revalidation_plan"][0]["priority"] = -1
        with self.assertRaises(ValueError):
            self.queue.enqueue_plan(plan, idempotency_key="bad-priority")
        with self.assertRaises(ValueError):
            self.queue.enqueue_plan(self.plan(), idempotency_key="")


if __name__ == "__main__":
    unittest.main()
