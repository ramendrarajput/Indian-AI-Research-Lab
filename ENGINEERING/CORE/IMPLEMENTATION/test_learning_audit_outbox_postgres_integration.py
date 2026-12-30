"""PostgreSQL integration tests for durable Learning audit outbox workers."""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import threading
import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4

try:
    import psycopg
except ImportError:  # pragma: no cover
    psycopg = None

from ENGINEERING.CORE.IMPLEMENTATION.learning_approval_ledger import PostgreSQLLearningApprovalLedger
from ENGINEERING.CORE.IMPLEMENTATION.learning_audit_outbox_worker import LearningAuditOutboxWorker

DSN = os.environ.get("BRAHMA_TEST_POSTGRES_DSN")
MIGRATION = Path(__file__).with_name("migrations") / "002_create_learning_approval_ledger.sql"


@unittest.skipUnless(DSN and psycopg, "requires BRAHMA_TEST_POSTGRES_DSN and psycopg 3")
class LearningOutboxPostgreSQLTests(unittest.TestCase):
    def setUp(self):
        self.schema = "brahma_outbox_test_" + uuid4().hex
        with psycopg.connect(DSN, autocommit=True) as conn:
            conn.execute(f'CREATE SCHEMA "{self.schema}"')
        self.dsn = psycopg.conninfo.make_conninfo(DSN, options=f"-c search_path={self.schema}")
        with psycopg.connect(self.dsn) as conn:
            conn.execute(MIGRATION.read_text(encoding="utf-8"))
        self.now = datetime.now(timezone.utc)
        digest = "c" * 64
        resource = "learning-proposal:sha256:" + digest
        ledger = PostgreSQLLearningApprovalLedger(connection_factory=lambda: psycopg.connect(self.dsn))
        self.approval = "approval-" + uuid4().hex
        with psycopg.connect(self.dsn) as conn:
            conn.execute(
                """INSERT INTO brahma_learning_approvals
                   (approval_reference,proposal_id,proposal_digest,proposer_id,reviewer_id,
                    action,resource,policy_version,issued_at,expires_at,status)
                   VALUES (%s,'proposal-1',%s,'agent-1','reviewer-1',%s,%s,'policy-v1',%s,%s,'ISSUED')""",
                (self.approval,digest,ledger.ACTION,resource,self.now-timedelta(minutes=1),self.now+timedelta(minutes=5)),
            )
        result = ledger.authorize_and_consume(
            approval_reference=self.approval,idempotency_key="outbox-key",
            principal_id="agent-1",reviewer_id="reviewer-1",proposal_id="proposal-1",
            proposal_digest=digest,action=ledger.ACTION,resource=resource,
            policy_version="policy-v1",now=self.now,
        )
        self.assertTrue(result.allowed)
        self.event_id = result.event_id
        # The DB default uses CURRENT_TIMESTAMP, which can be slightly later
        # than the frozen test clock. Make the event immediately eligible.
        with psycopg.connect(self.dsn) as conn:
            conn.execute(
                """UPDATE brahma_learning_audit_outbox
                   SET next_attempt_at=%s WHERE event_id=%s""",
                (self.now - timedelta(seconds=1), self.event_id),
            )
        self.factory = lambda: psycopg.connect(self.dsn)

    def tearDown(self):
        with psycopg.connect(DSN, autocommit=True) as conn:
            conn.execute(f'DROP SCHEMA IF EXISTS "{self.schema}" CASCADE')

    def worker(self, publisher, **kwargs):
        return LearningAuditOutboxWorker(connection_factory=self.factory,publisher=publisher,**kwargs)

    def test_worker_delivers_and_marks_outbox_delivered(self):
        published=[]
        result=self.worker(lambda *args: published.append(args)).run_once(now=self.now)
        self.assertTrue(result.delivered)
        self.assertEqual(len(published),1)
        with self.factory() as conn:
            row=conn.execute("SELECT delivery_status,lease_token,delivered_at FROM brahma_learning_audit_outbox WHERE event_id=%s",(self.event_id,)).fetchone()
        self.assertEqual(row[0],"DELIVERED")
        self.assertIsNone(row[1])
        self.assertIsNotNone(row[2])

    def test_failed_publish_is_retryable_after_backoff(self):
        worker=self.worker(lambda *args: (_ for _ in ()).throw(OSError("offline")),base_retry_seconds=5)
        failed=worker.run_once(now=self.now)
        self.assertFalse(failed.delivered)
        self.assertIsNone(worker.run_once(now=self.now+timedelta(seconds=4)))
        with self.factory() as conn:
            conn.execute("UPDATE brahma_learning_audit_outbox SET next_attempt_at=%s WHERE event_id=%s",(self.now,self.event_id))
        delivered=self.worker(lambda *args: None).run_once(now=self.now+timedelta(seconds=6))
        self.assertTrue(delivered.delivered)

    def test_expired_lease_recovers_after_worker_crash(self):
        first=self.worker(lambda *args: None,lease_seconds=2)
        claimed=first._claim(self.now)
        self.assertIsNotNone(claimed)
        with self.factory() as conn:
            conn.execute("UPDATE brahma_learning_audit_outbox SET lease_expires_at=%s WHERE event_id=%s",(self.now-timedelta(seconds=1),self.event_id))
        published=[]
        recovered=self.worker(lambda *args: published.append(args)).run_once(now=self.now)
        self.assertTrue(recovered.delivered)
        self.assertEqual(len(published),1)

    def test_parallel_workers_claim_event_only_once(self):
        barrier=threading.Barrier(2)
        claims=[]
        def claim():
            worker=self.worker(lambda *args: None)
            barrier.wait(timeout=5)
            claims.append(worker._claim(self.now))
        threads=[threading.Thread(target=claim) for _ in range(2)]
        for t in threads:t.start()
        for t in threads:t.join(timeout=15)
        self.assertEqual(sum(item is not None for item in claims),1)

    def test_retry_budget_moves_event_to_dead_letter(self):
        worker=self.worker(lambda *args: (_ for _ in ()).throw(OSError("offline")),max_attempts=1)
        result=worker.run_once(now=self.now)
        self.assertFalse(result.delivered)
        with self.factory() as conn:
            row=conn.execute("SELECT delivery_status,attempts FROM brahma_learning_audit_outbox WHERE event_id=%s",(self.event_id,)).fetchone()
        self.assertEqual(row,("DEAD",1))
        self.assertIsNone(worker.run_once(now=self.now+timedelta(days=1)))


if __name__ == "__main__":
    unittest.main()
