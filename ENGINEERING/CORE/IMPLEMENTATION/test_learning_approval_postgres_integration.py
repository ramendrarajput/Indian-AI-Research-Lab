"""Real PostgreSQL integration tests for the Learning approval ledger.

Requires BRAHMA_TEST_POSTGRES_DSN and psycopg 3. Uses an isolated schema per
test so the repository's shared CI database is not mutated outside that schema.
"""
from __future__ import annotations
import os
from pathlib import Path
import threading
import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4

try:
    import psycopg
except ImportError:  # pragma: no cover - optional outside CI
    psycopg = None

from ENGINEERING.CORE.IMPLEMENTATION.learning_approval_ledger import (
    PostgreSQLLearningApprovalLedger,
)


DSN = os.environ.get("BRAHMA_TEST_POSTGRES_DSN")
MIGRATION = Path(__file__).with_name("migrations") / "002_create_learning_approval_ledger.sql"


@unittest.skipUnless(DSN and psycopg, "requires BRAHMA_TEST_POSTGRES_DSN and psycopg 3")
class LearningApprovalPostgreSQLIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.schema = "brahma_learning_test_" + uuid4().hex
        with psycopg.connect(DSN, autocommit=True) as conn:
            conn.execute(f'CREATE SCHEMA "{self.schema}"')
        self.dsn = psycopg.conninfo.make_conninfo(DSN, options=f"-c search_path={self.schema}")
        with psycopg.connect(self.dsn) as conn:
            conn.execute(MIGRATION.read_text(encoding="utf-8"))
        self.ledger = PostgreSQLLearningApprovalLedger(
            connection_factory=lambda: psycopg.connect(self.dsn)
        )
        self.now = datetime.now(timezone.utc)
        self.digest = "b" * 64
        self.resource = "learning-proposal:sha256:" + self.digest
        self.approval = "approval-" + uuid4().hex
        with psycopg.connect(self.dsn) as conn:
            conn.execute(
                """INSERT INTO brahma_learning_approvals
                   (approval_reference,proposal_id,proposal_digest,proposer_id,
                    reviewer_id,action,resource,policy_version,issued_at,expires_at,status)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'ISSUED')""",
                (self.approval, "proposal-1", self.digest, "agent-1", "reviewer-1",
                 self.ledger.ACTION, self.resource, "policy-v1",
                 self.now-timedelta(minutes=1), self.now+timedelta(minutes=10)),
            )

    def tearDown(self):
        with psycopg.connect(DSN, autocommit=True) as conn:
            conn.execute(f'DROP SCHEMA IF EXISTS "{self.schema}" CASCADE')

    def request(self, key):
        return self.ledger.authorize_and_consume(
            approval_reference=self.approval, idempotency_key=key,
            principal_id="agent-1", reviewer_id="reviewer-1",
            proposal_id="proposal-1", proposal_digest=self.digest,
            action=self.ledger.ACTION, resource=self.resource,
            policy_version="policy-v1", now=self.now,
        )

    def test_two_concurrent_same_key_requests_resolve_to_one_event(self):
        barrier = threading.Barrier(2)
        results, errors = [], []
        def call():
            try:
                barrier.wait(timeout=5)
                results.append(self.request("same-key"))
            except Exception as exc:
                errors.append(exc)
        threads = [threading.Thread(target=call) for _ in range(2)]
        for thread in threads: thread.start()
        for thread in threads: thread.join(timeout=15)
        self.assertFalse(errors, errors)
        self.assertEqual(len(results), 2)
        self.assertTrue(all(r.allowed for r in results))
        self.assertEqual(len({r.event_id for r in results}), 1)
        self.assertEqual(sum(r.idempotent_replay for r in results), 1)
        with psycopg.connect(self.dsn) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM brahma_learning_authorization_events").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT count(*) FROM brahma_learning_audit_outbox").fetchone()[0], 1)

    def test_distinct_keys_cannot_consume_one_approval_twice(self):
        barrier = threading.Barrier(2)
        results, errors = [], []
        def call(key):
            try:
                barrier.wait(timeout=5)
                results.append(self.request(key))
            except Exception as exc:
                errors.append(exc)
        threads = [threading.Thread(target=call, args=(key,)) for key in ("key-a", "key-b")]
        for thread in threads: thread.start()
        for thread in threads: thread.join(timeout=15)
        self.assertFalse(errors, errors)
        self.assertEqual(sum(r.allowed for r in results), 1)
        with psycopg.connect(self.dsn) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM brahma_learning_authorization_events").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT count(*) FROM brahma_learning_audit_outbox").fetchone()[0], 1)

    def test_outbox_insert_failure_rolls_back_approval_and_event(self):
        with psycopg.connect(self.dsn) as conn:
            conn.execute("""
                CREATE FUNCTION reject_learning_outbox() RETURNS trigger
                LANGUAGE plpgsql AS $$
                BEGIN RAISE EXCEPTION 'simulated outbox outage'; END; $$;
                CREATE TRIGGER reject_learning_outbox BEFORE INSERT
                ON brahma_learning_audit_outbox FOR EACH ROW
                EXECUTE FUNCTION reject_learning_outbox();
            """)
        with self.assertRaises(Exception):
            self.request("rollback-key")
        with psycopg.connect(self.dsn) as conn:
            status = conn.execute(
                "SELECT status FROM brahma_learning_approvals WHERE approval_reference=%s",
                (self.approval,),
            ).fetchone()[0]
            self.assertEqual(status, "ISSUED")
            self.assertEqual(conn.execute("SELECT count(*) FROM brahma_learning_authorization_events").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT count(*) FROM brahma_learning_audit_outbox").fetchone()[0], 0)

    def test_event_and_outbox_payloads_are_immutable(self):
        result = self.request("immutable-key")
        self.assertTrue(result.allowed)
        with psycopg.connect(self.dsn) as conn:
            with self.assertRaises(psycopg.errors.RaiseException):
                conn.execute(
                    "UPDATE brahma_learning_authorization_events SET decision='DENY' WHERE event_id=%s",
                    (result.event_id,),
                )
            conn.rollback()
            with self.assertRaises(psycopg.errors.RaiseException):
                conn.execute(
                    "UPDATE brahma_learning_audit_outbox SET canonical_payload='{}'::jsonb WHERE event_id=%s",
                    (result.event_id,),
                )


    def test_revoked_approval_cannot_be_consumed(self):
        self.assertTrue(self.ledger.revoke(
            approval_reference=self.approval, revoked_by="security-admin", now=self.now
        ))
        result = self.request("after-revoke")
        self.assertFalse(result.allowed)
        with psycopg.connect(self.dsn) as conn:
            status = conn.execute(
                "SELECT status FROM brahma_learning_approvals WHERE approval_reference=%s",
                (self.approval,),
            ).fetchone()[0]
            self.assertEqual(status, "REVOKED")
            self.assertEqual(conn.execute(
                "SELECT count(*) FROM brahma_learning_authorization_events"
            ).fetchone()[0], 0)

    def test_revocation_and_consumption_race_has_exactly_one_winner(self):
        barrier = threading.Barrier(2)
        outcomes, errors = [], []
        def consume():
            try:
                barrier.wait(timeout=5)
                outcomes.append(("consume", self.request("race-key").allowed))
            except Exception as exc:
                errors.append(exc)
        def revoke():
            try:
                barrier.wait(timeout=5)
                outcomes.append(("revoke", self.ledger.revoke(
                    approval_reference=self.approval, revoked_by="security-admin",
                    now=self.now,
                )))
            except Exception as exc:
                errors.append(exc)
        threads = [threading.Thread(target=consume), threading.Thread(target=revoke)]
        for thread in threads: thread.start()
        for thread in threads: thread.join(timeout=15)
        self.assertFalse(errors, errors)
        self.assertEqual(len(outcomes), 2)
        self.assertEqual(sum(bool(value) for _, value in outcomes), 1)
        with psycopg.connect(self.dsn) as conn:
            status = conn.execute(
                "SELECT status FROM brahma_learning_approvals WHERE approval_reference=%s",
                (self.approval,),
            ).fetchone()[0]
            events = conn.execute(
                "SELECT count(*) FROM brahma_learning_authorization_events"
            ).fetchone()[0]
            outbox = conn.execute(
                "SELECT count(*) FROM brahma_learning_audit_outbox"
            ).fetchone()[0]
            if status == "REVOKED":
                self.assertEqual(events, 0)
                self.assertEqual(outbox, 0)
            else:
                self.assertEqual(status, "CONSUMED")
                self.assertEqual(events, 1)
                self.assertEqual(outbox, 1)


if __name__ == "__main__":
    unittest.main()
