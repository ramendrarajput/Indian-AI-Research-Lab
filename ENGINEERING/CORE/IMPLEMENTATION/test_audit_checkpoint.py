"""Tests for independently stored delegation audit checkpoints."""
import unittest

from ENGINEERING.CORE.IMPLEMENTATION.audit_checkpoint import (
    AuditAnchorConflictError,
    AuditAnchorError,
    AuditAnchorRollbackError,
    DelegationAuditAnchor,
)

class FakeRegistry:
    def __init__(self, events=(), head="0" * 64):
        self.events = list(events)
        self.head = head
        self.fail_integrity = False
    def audit_events(self):
        if self.fail_integrity:
            raise ValueError("audit chain verification failed")
        return list(self.events)
    def audit_head(self):
        if self.fail_integrity:
            raise ValueError("audit chain verification failed")
        return self.head

class FakeExternalStore:
    def __init__(self):
        self.checkpoint = None
        self.fail_compare_and_set = False
        self.write_count = 0
    def read_checkpoint(self):
        return dict(self.checkpoint) if self.checkpoint is not None else None
    def compare_and_set(self, *, expected_head_digest, checkpoint):
        current = self.checkpoint.get("head_digest") if self.checkpoint else None
        if self.fail_compare_and_set or current != expected_head_digest:
            return False
        self.checkpoint = dict(checkpoint)
        self.write_count += 1
        return True

class DelegationAuditAnchorTests(unittest.TestCase):
    def setUp(self):
        self.registry = FakeRegistry([{"event_id": 1}, {"event_id": 2}], "a" * 64)
        self.store = FakeExternalStore()
        self.anchor = DelegationAuditAnchor(registry=self.registry, store=self.store)

    def test_first_checkpoint_is_published(self):
        result = self.anchor.publish()
        self.assertEqual(result["status"], "PUBLISHED")
        self.assertEqual(result["event_count"], 2)
        self.assertEqual(self.store.checkpoint["head_digest"], "a" * 64)

    def test_same_checkpoint_is_idempotent(self):
        self.anchor.publish()
        result = self.anchor.publish()
        self.assertEqual(result["status"], "ALREADY_CURRENT")
        self.assertEqual(self.store.write_count, 1)

    def test_newer_checkpoint_advances_anchor(self):
        self.anchor.publish()
        self.registry.events.append({"event_id": 3})
        self.registry.head = "b" * 64
        result = self.anchor.publish()
        self.assertEqual(result["status"], "PUBLISHED")
        self.assertEqual(result["event_count"], 3)

    def test_older_local_journal_is_detected_as_rollback(self):
        self.anchor.publish()
        self.registry.events = [{"event_id": 1}]
        self.registry.head = "c" * 64
        with self.assertRaises(AuditAnchorRollbackError):
            self.anchor.publish()

    def test_same_count_with_different_digest_is_detected(self):
        self.anchor.publish()
        self.registry.head = "d" * 64
        with self.assertRaises(AuditAnchorRollbackError):
            self.anchor.publish()

    def test_compare_and_set_race_fails_closed(self):
        self.store.fail_compare_and_set = True
        with self.assertRaises(AuditAnchorConflictError):
            self.anchor.publish()

    def test_empty_journal_can_be_anchored(self):
        result = DelegationAuditAnchor(registry=FakeRegistry(), store=self.store).publish()
        self.assertEqual(result["event_count"], 0)
        self.assertEqual(result["last_event_id"], 0)

    def test_invalid_external_checkpoint_is_rejected(self):
        self.store.checkpoint = {"format_version": 1, "event_count": 5, "last_event_id": 5, "head_digest": "z" * 64}
        with self.assertRaises(AuditAnchorError):
            self.anchor.publish()

    def test_registry_integrity_failure_prevents_external_write(self):
        self.registry.fail_integrity = True
        with self.assertRaises(ValueError):
            self.anchor.publish()
        self.assertEqual(self.store.write_count, 0)

if __name__ == "__main__":
    unittest.main()


class PostgreSQLAuditCheckpointStoreTests(unittest.TestCase):
    class Cursor:
        def __init__(self, returned):
            self.returned = returned
            self.statements = []
        def execute(self, query, params=None):
            self.statements.append((query, params))
        def fetchone(self):
            return self.returned

    class Connection:
        def __init__(self, returned):
            self.cur = PostgreSQLAuditCheckpointStoreTests.Cursor(returned)
            self.commits = 0
            self.rollbacks = 0
            self.closed = False
        def cursor(self):
            return self.cur
        def commit(self):
            self.commits += 1
        def rollback(self):
            self.rollbacks += 1
        def close(self):
            self.closed = True

    def _store(self, returned):
        from ENGINEERING.CORE.IMPLEMENTATION.audit_checkpoint import PostgreSQLAuditCheckpointStore
        connection = self.Connection(returned)
        store = PostgreSQLAuditCheckpointStore(connection_factory=lambda: connection)
        return store, connection

    def test_initial_checkpoint_uses_insert_only_if_absent(self):
        store, connection = self._store((1,))
        checkpoint = {"format_version": 1, "event_count": 2,
                      "last_event_id": 2, "head_digest": "a" * 64}
        self.assertTrue(store.compare_and_set(
            expected_head_digest=None, checkpoint=checkpoint,
        ))
        sql, params = connection.cur.statements[0]
        self.assertIn("ON CONFLICT (singleton) DO NOTHING", sql)
        self.assertEqual(params[-2], "a" * 64)
        self.assertEqual(connection.commits, 1)
        self.assertTrue(connection.closed)

    def test_advance_uses_exact_head_compare_and_set_and_monotonic_count(self):
        store, connection = self._store((1,))
        checkpoint = {"format_version": 1, "event_count": 3,
                      "last_event_id": 3, "head_digest": "b" * 64}
        self.assertTrue(store.compare_and_set(
            expected_head_digest="a" * 64, checkpoint=checkpoint,
        ))
        sql, params = connection.cur.statements[0]
        self.assertIn("WHERE singleton=1 AND head_digest=%s", sql)
        self.assertIn("event_count < %s", sql)
        self.assertIn("head_digest <> %s", sql)
        self.assertEqual(params[-3:], ("a" * 64, 3, "b" * 64))

    def test_compare_and_set_conflict_returns_false(self):
        store, connection = self._store(None)
        checkpoint = {"format_version": 1, "event_count": 1,
                      "last_event_id": 1, "head_digest": "c" * 64}
        self.assertFalse(store.compare_and_set(
            expected_head_digest="b" * 64, checkpoint=checkpoint,
        ))
        self.assertEqual(connection.commits, 1)

    def test_invalid_checkpoint_is_rejected_before_connecting(self):
        from ENGINEERING.CORE.IMPLEMENTATION.audit_checkpoint import PostgreSQLAuditCheckpointStore
        store = PostgreSQLAuditCheckpointStore(connection_factory=lambda: self.fail("connected"))
        with self.assertRaises(AuditAnchorError):
            store.compare_and_set(
                expected_head_digest=None,
                checkpoint={"format_version": 1, "event_count": -1,
                            "last_event_id": -1, "head_digest": "d" * 64},
            )

    def test_read_checkpoint_validates_persisted_payload(self):
        import json
        checkpoint = {"format_version": 1, "event_count": 4,
                      "last_event_id": 4, "head_digest": "e" * 64}
        store, connection = self._store((json.dumps(checkpoint),))
        self.assertEqual(store.read_checkpoint(), checkpoint)
        self.assertEqual(connection.commits, 1)
        self.assertTrue(connection.closed)

    def test_table_identifier_is_validated(self):
        from ENGINEERING.CORE.IMPLEMENTATION.audit_checkpoint import PostgreSQLAuditCheckpointStore
        with self.assertRaisesRegex(ValueError, "simple SQL identifier"):
            PostgreSQLAuditCheckpointStore(
                connection_factory=lambda: None, table_name="x; DROP TABLE y",
            )


    @unittest.skipUnless(__import__("os").getenv("BRAHMA_TEST_POSTGRES_DSN"),
                         "requires disposable PostgreSQL test database")
    def test_live_postgresql_compare_and_set_rejects_stale_writer(self):
        import os
        try:
            import psycopg
        except ImportError:
            self.skipTest("psycopg is not installed")
        import uuid
        from ENGINEERING.CORE.IMPLEMENTATION.audit_checkpoint import PostgreSQLAuditCheckpointStore

        table = "brahma_audit_anchor_test_" + uuid.uuid4().hex
        dsn = os.environ["BRAHMA_TEST_POSTGRES_DSN"]
        def connect():
            return psycopg.connect(dsn)
        setup = connect()
        try:
            setup.execute(
                f"CREATE TABLE {table} ("
                "singleton SMALLINT PRIMARY KEY CHECK(singleton=1),"
                "format_version INTEGER NOT NULL CHECK(format_version=1),"
                "event_count BIGINT NOT NULL CHECK(event_count>=0),"
                "last_event_id BIGINT NOT NULL CHECK(last_event_id=event_count),"
                "head_digest CHAR(64) NOT NULL CHECK(head_digest ~ '^[0-9a-f]{64}$'),"
                "checkpoint_json TEXT NOT NULL)"
            )
            setup.commit()
        finally:
            setup.close()
        store = PostgreSQLAuditCheckpointStore(connection_factory=connect, table_name=table)
        first = {"format_version": 1, "event_count": 1,
                 "last_event_id": 1, "head_digest": "1" * 64}
        second = {"format_version": 1, "event_count": 2,
                  "last_event_id": 2, "head_digest": "2" * 64}
        third = {"format_version": 1, "event_count": 3,
                 "last_event_id": 3, "head_digest": "3" * 64}
        try:
            self.assertTrue(store.compare_and_set(expected_head_digest=None, checkpoint=first))
            self.assertTrue(store.compare_and_set(
                expected_head_digest="1" * 64, checkpoint=second,
            ))
            self.assertFalse(store.compare_and_set(
                expected_head_digest="1" * 64, checkpoint=third,
            ))
            self.assertEqual(store.read_checkpoint(), second)
        finally:
            cleanup = connect()
            try:
                cleanup.execute(f"DROP TABLE IF EXISTS {table}")
                cleanup.commit()
            finally:
                cleanup.close()
