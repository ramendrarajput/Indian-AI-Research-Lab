import sqlite3
from concurrent.futures import ThreadPoolExecutor
import tempfile
import unittest
from pathlib import Path

from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_revalidation_queue import (
    SQLiteScientificRevalidationQueue,
)
from ENGINEERING.KNOWLEDGE.DOMAIN_REASONING.scientific_revalidation_executor import (
    ScientificRevalidationExecutor,
)


class Decision:
    def __init__(self, allowed, reason="ok"):
        self.allowed = allowed
        self.reason = reason


class TestScientificRevalidationExecutor(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.calls = []

        def authorize(**request):
            self.calls.append(request)
            if request["action"] == "scientific_validation.revalidation.execute":
                return Decision(request.get("approval_reference") == "human-approved")
            return Decision(True)

        self.queue = SQLiteScientificRevalidationQueue(
            Path(self.temp.name) / "queue.db",
            authorizer=authorize,
            principal_id="agent:executor",
        )
        self.queue.enqueue_plan({
            "execution_started": False,
            "revalidation_plan": [{
                "model_id": "model-1", "priority": 0,
                "execution_authorized": False,
            }],
        }, idempotency_key="impact-1")

    def test_execution_requires_approval_and_claims_atomically(self):
        executor = ScientificRevalidationExecutor(
            queue=self.queue, runner=lambda plan: {"model_id": plan["model_id"], "ok": True},
        )
        with self.assertRaises(PermissionError):
            executor.execute_next(approval_reference="bad-reference")
        result = executor.execute_next(approval_reference="human-approved")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["job"]["status"], "completed")
        self.assertEqual(result["result"]["model_id"], "model-1")
        actions = [call["action"] for call in self.calls]
        self.assertIn("scientific_validation.revalidation.execute", actions)
        self.assertIn("scientific_validation.revalidation.complete", actions)

    def test_failed_job_retries_then_dead_letters(self):
        executor = ScientificRevalidationExecutor(
            queue=self.queue,
            runner=lambda plan: (_ for _ in ()).throw(RuntimeError("temporary failure")),
        )
        first = executor.execute_next(approval_reference="human-approved", max_attempts=2)
        self.assertEqual(first["status"], "queued")
        second = executor.execute_next(approval_reference="human-approved", max_attempts=2)
        self.assertEqual(second["status"], "dead_letter")
        self.assertEqual(second["job"]["attempt_count"], 2)
        job_id = second["job"]["job_id"]
        chain = self.queue.verify_event_chain(job_id=job_id)
        self.assertTrue(chain["valid"])
        self.assertEqual(chain["verified_events"], 5)
        self.assertEqual(
            [event["event_type"] for event in self.queue.list_events(job_id=job_id)],
            ["enqueued", "claimed", "execution_failed", "claimed", "execution_failed"],
        )

    def test_lease_expiry_recovery_requeues_or_dead_letters(self):
        executor = ScientificRevalidationExecutor(
            queue=self.queue, runner=lambda plan: {"ok": True},
        )
        job = executor.claim_next(approval_reference="human-approved", lease_seconds=5, max_attempts=2)
        with sqlite3.connect(self.queue.database) as db:
            db.execute(
                "UPDATE scientific_revalidation_jobs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE job_id=?",
                (job["job_id"],),
            )
        reclaimed = executor.claim_next(approval_reference="human-approved", lease_seconds=5, max_attempts=2)
        self.assertEqual(reclaimed["job_id"], job["job_id"])
        self.assertEqual(reclaimed["attempt_count"], 2)

    def test_expired_lease_recovery_requires_execution_authorization(self):
        executor = ScientificRevalidationExecutor(
            queue=self.queue, runner=lambda plan: {"ok": True},
        )
        job = executor.claim_next(
            approval_reference="human-approved", lease_seconds=5, max_attempts=1,
        )
        with sqlite3.connect(self.queue.database) as db:
            db.execute(
                "UPDATE scientific_revalidation_jobs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE job_id=?",
                (job["job_id"],),
            )
        with self.assertRaises(PermissionError):
            executor.claim_next(approval_reference="bad-reference")
        with sqlite3.connect(self.queue.database) as db:
            row = db.execute(
                "SELECT status, lease_owner, last_error FROM scientific_revalidation_jobs WHERE job_id=?",
                (job["job_id"],),
            ).fetchone()
        # Denied recovery must roll back the lease-expiry transition.
        self.assertEqual(row[0], "running")
        self.assertEqual(row[1], job["lease_owner"])
        self.assertIsNone(row[2])

    def test_corrupt_later_expired_journal_rolls_back_entire_recovery_batch(self):
        # The existing model-1 job has priority 0. Add a second job so recovery
        # first transitions a valid lease, then encounters a corrupt later journal.
        self.queue.enqueue_plan({
            "execution_started": False,
            "revalidation_plan": [{
                "model_id": "model-2", "priority": 1,
                "execution_authorized": False,
            }],
        }, idempotency_key="impact-2")
        executor = ScientificRevalidationExecutor(
            queue=self.queue, runner=lambda plan: {"ok": True},
        )
        first = executor.claim_next(
            approval_reference="human-approved", lease_seconds=5, max_attempts=3,
        )
        second = executor.claim_next(
            approval_reference="human-approved", lease_seconds=5, max_attempts=3,
        )
        self.assertEqual(first["plan"]["model_id"], "model-1")
        self.assertEqual(second["plan"]["model_id"], "model-2")
        with sqlite3.connect(self.queue.database) as db:
            db.execute(
                "UPDATE scientific_revalidation_jobs SET lease_expires_at='2000-01-01T00:00:00+00:00'"
            )
            db.execute(
                "UPDATE scientific_revalidation_job_events SET event_type='tampered' WHERE job_id=?",
                (second["job_id"],),
            )

        with self.assertRaisesRegex(RuntimeError, "event journal integrity"):
            executor.claim_next(approval_reference="human-approved")

        # Even though the valid first lease is processed before the corrupt
        # second journal, the enclosing transaction must restore both leases.
        with sqlite3.connect(self.queue.database) as db:
            rows = db.execute(
                "SELECT model_id, status, lease_owner, lease_expires_at, last_error "
                "FROM scientific_revalidation_jobs ORDER BY priority, model_id"
            ).fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][0], "model-1")
        self.assertEqual(rows[0][1], "running")
        self.assertEqual(rows[0][2], first["lease_owner"])
        self.assertEqual(rows[0][3], "2000-01-01T00:00:00+00:00")
        self.assertIsNone(rows[0][4])
        self.assertEqual(rows[1][0], "model-2")
        self.assertEqual(rows[1][1], "running")
        self.assertEqual(rows[1][2], second["lease_owner"])
        self.assertEqual(rows[1][3], "2000-01-01T00:00:00+00:00")
        self.assertIsNone(rows[1][4])
        self.assertTrue(self.queue.verify_event_chain(job_id=first["job_id"])["valid"])

    def test_stale_worker_cannot_complete_reclaimed_job(self):
        executor = ScientificRevalidationExecutor(
            queue=self.queue, runner=lambda plan: {"ok": True},
        )
        old = executor.claim_next(approval_reference="human-approved", lease_seconds=5, max_attempts=2)
        with sqlite3.connect(self.queue.database) as db:
            db.execute(
                "UPDATE scientific_revalidation_jobs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE job_id=?",
                (old["job_id"],),
            )
        new = executor.claim_next(approval_reference="human-approved", lease_seconds=5, max_attempts=2)
        with self.assertRaises(PermissionError):
            executor._finish(
                old, status="completed", event="completed",
                reason="stale_worker", result={"ok": True},
            )
        self.assertNotEqual(old["lease_owner"], new["lease_owner"])
        self.assertEqual(new["lease_generation"], old["lease_generation"] + 1)
        events = self.queue.list_events(job_id=old["job_id"])
        self.assertEqual(
            [event["lease_generation"] for event in events],
            [
                0,
                old["lease_generation"],
                old["lease_generation"],  # lease-expiry recovery event
                new["lease_generation"],
            ],
        )

    def test_non_finite_runner_result_cannot_complete_job(self):
        executor = ScientificRevalidationExecutor(
            queue=self.queue, runner=lambda plan: {"confidence": float("nan")},
        )
        result = executor.execute_next(approval_reference="human-approved")
        self.assertEqual(result["status"], "queued")
        self.assertIn("Out of range float values", result["error"])
        with sqlite3.connect(self.queue.database) as db:
            row = db.execute(
                "SELECT status, result_json FROM scientific_revalidation_jobs WHERE job_id=?",
                (result["job"]["job_id"],),
            ).fetchone()
        self.assertEqual(row[0], "queued")
        self.assertIsNone(row[1])
    def test_concurrent_workers_cannot_claim_the_same_job(self):
        executors = [
            ScientificRevalidationExecutor(queue=self.queue, runner=lambda plan: {"ok": True})
            for _ in range(2)
        ]
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(executor.claim_next, approval_reference="human-approved")
                for executor in executors
            ]
            claims = [future.result() for future in futures]
        claimed = [claim for claim in claims if claim is not None]
        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed[0]["status"], "running")
        self.assertEqual(claimed[0]["attempt_count"], 1)
    def test_corrupt_journal_blocks_execution_claim(self):
        executor = ScientificRevalidationExecutor(
            queue=self.queue, runner=lambda plan: {"ok": True},
        )
        job = self.queue.list_jobs()[0]
        with sqlite3.connect(self.queue.database) as db:
            db.execute(
                "UPDATE scientific_revalidation_job_events SET event_type='tampered' WHERE job_id=?",
                (job["job_id"],),
            )
        with self.assertRaisesRegex(RuntimeError, "event journal integrity"):
            executor.claim_next(approval_reference="human-approved")
        self.assertEqual(self.queue.list_jobs(status="queued")[0]["job_id"], job["job_id"])
    def test_empty_queue_returns_none(self):
        executor = ScientificRevalidationExecutor(
            queue=self.queue, runner=lambda plan: {"ok": True},
        )
        executor.execute_next(approval_reference="human-approved")
        self.assertIsNone(executor.execute_next(approval_reference="human-approved"))


if __name__ == "__main__":
    unittest.main()
