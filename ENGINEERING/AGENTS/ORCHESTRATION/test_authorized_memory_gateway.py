"""Tests for per-record SAEL authorization on memory retrieval."""
import unittest
from types import SimpleNamespace

from tempfile import TemporaryDirectory

from ENGINEERING.AGENTS.ORCHESTRATION.authorized_memory_gateway import (
    AuthorizedMemoryGateway,
    SQLiteMemoryReadAuditStore,
    MemoryMutationAuditRecord,
    SQLiteMemoryMutationAuditStore,
)


class FakeLongTerm:
    def __init__(self, records):
        self.records = records
        self.queries = []

    def recall(self, query):
        self.queries.append(query)
        return list(self.records)


class FakeMemory:
    def __init__(self, records):
        self.long_term = FakeLongTerm(records)


def record(uid, classification="INTERNAL"):
    metadata = {}
    if classification is not None:
        metadata["classification"] = classification
    return SimpleNamespace(uid=uid, metadata=metadata, content=f"content-{uid}")


class AuthorizedMemoryGatewayTests(unittest.TestCase):
    def test_returns_only_records_explicitly_allowed_by_sael(self):
        public = record("m-1", "INTERNAL")
        restricted = record("m-2", "RESTRICTED")
        calls = []

        def authorize(**request):
            calls.append(request)
            return request["memory_uid"] == "m-1"

        gateway = AuthorizedMemoryGateway(
            memory=FakeMemory([public, restricted]),
            read_authorizer=authorize,
            audit_sink=lambda _: None,
        )
        result = gateway.retrieve("project", principal_id="agent-1")

        self.assertEqual(result.records, (public,))
        self.assertEqual(result.denied_count, 1)
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(call["action"] == "memory.read" for call in calls))
        self.assertEqual(calls[0]["principal_id"], "agent-1")

    def test_missing_or_unknown_classification_is_denied_by_default(self):
        legacy = record("legacy", None)
        unknown = record("unknown", "TOP_SECRET")
        calls = []
        gateway = AuthorizedMemoryGateway(
            memory=FakeMemory([legacy, unknown]),
            read_authorizer=lambda **request: calls.append(request) or True,
        )
        result = gateway.retrieve("anything", principal_id="agent-1")
        self.assertEqual(result.records, ())
        self.assertEqual(result.denied_count, 2)
        self.assertEqual(calls, [])

    def test_authorizer_exception_fails_closed_for_that_record(self):
        item = record("m-1")
        gateway = AuthorizedMemoryGateway(
            memory=FakeMemory([item]),
            read_authorizer=lambda **_: (_ for _ in ()).throw(RuntimeError("SAEL offline")),
        )
        result = gateway.retrieve("query", principal_id="agent-1")
        self.assertEqual(result.records, ())
        self.assertEqual(result.denied_count, 1)

    def test_missing_principal_never_queries_memory(self):
        memory = FakeMemory([record("m-1")])
        gateway = AuthorizedMemoryGateway(memory=memory, read_authorizer=lambda **_: True)
        result = gateway.retrieve("query", principal_id=" ")
        self.assertEqual(result.records, ())
        self.assertEqual(result.denied_count, 1)
        self.assertEqual(memory.long_term.queries, [])

    def test_audit_sink_is_required_for_authorized_records(self):
        item = record("m-1")
        gateway = AuthorizedMemoryGateway(
            memory=FakeMemory([item]),
            read_authorizer=lambda **_: True,
        )
        result = gateway.retrieve("query", principal_id="agent-1")
        self.assertEqual(result.records, ())
        self.assertEqual(result.denied_count, 1)

    def test_sqlite_audit_survives_reopening_store(self):
        item = record("m-1")
        with TemporaryDirectory() as directory:
            database = f"{directory}/audit.db"
            sink = SQLiteMemoryReadAuditStore(database)
            gateway = AuthorizedMemoryGateway(
                memory=FakeMemory([item]),
                read_authorizer=lambda **_: True,
                audit_sink=sink,
            )
            result = gateway.retrieve("query", principal_id="agent-1")
            self.assertEqual(result.records, (item,))

            import sqlite3
            with sqlite3.connect(database) as connection:
                rows = connection.execute(
                    "SELECT principal_id, memory_uid, action, allowed FROM memory_read_audit"
                ).fetchall()
            self.assertEqual(rows, [("agent-1", "m-1", "memory.read", 1)])

    def test_sqlite_audit_history_supports_bounded_filters(self):
        with TemporaryDirectory() as directory:
            sink = SQLiteMemoryReadAuditStore(f"{directory}/audit.db")
            gateway = AuthorizedMemoryGateway(
                memory=FakeMemory([record("m-1")]),
                read_authorizer=lambda **_: True,
                audit_sink=sink,
            )
            gateway.retrieve("query", principal_id="agent-1")
            records = sink.list_records(principal_id="agent-1", allowed=True, limit=10)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0].memory_uid, "m-1")
            self.assertTrue(records[0].allowed)
            self.assertEqual(records[0].action, "memory.read")

    def test_sqlite_audit_history_rejects_invalid_limit(self):
        with TemporaryDirectory() as directory:
            sink = SQLiteMemoryReadAuditStore(f"{directory}/audit.db")
            with self.assertRaises(ValueError):
                sink.list_records(limit=0)

    def test_sqlite_mutation_audit_persists_lifecycle_and_filters(self):
        with TemporaryDirectory() as directory:
            sink = SQLiteMemoryMutationAuditStore(f"{directory}/mutations.db")
            now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
            for outcome in ("pending", "success"):
                sink(MemoryMutationAuditRecord(
                    principal_id="agent-9",
                    memory_uid="mem-9",
                    action="memory.delete",
                    resource="memory/internal/mem-9",
                    outcome=outcome,
                    reason=f"test_{outcome}",
                    timestamp=now,
                ))
            events = sink.list_records(
                principal_id="agent-9", memory_uid="mem-9", outcome="success"
            )
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0].outcome, "success")
            self.assertEqual(events[0].action, "memory.delete")

    def test_sqlite_mutation_audit_rejects_unknown_outcome(self):
        with TemporaryDirectory() as directory:
            sink = SQLiteMemoryMutationAuditStore(f"{directory}/mutations.db")
            now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
            with self.assertRaises(ValueError):
                sink(MemoryMutationAuditRecord(
                    principal_id="agent-9",
                    memory_uid="mem-9",
                    action="memory.delete",
                    resource="memory/internal/mem-9",
                    outcome="mystery",
                    reason="invalid",
                    timestamp=now,
                ))

    def test_invalid_query_returns_empty_result(self):
        memory = FakeMemory([record("m-1")])
        gateway = AuthorizedMemoryGateway(memory=memory, read_authorizer=lambda **_: True)
        result = gateway.retrieve(" ", principal_id="agent-1")
        self.assertEqual(result.records, ())
        self.assertEqual(memory.long_term.queries, [])

    def test_allowed_and_denied_decisions_are_audited(self):
        item = record("m-1")
        audit = []
        gateway = AuthorizedMemoryGateway(
            memory=FakeMemory([item]),
            read_authorizer=lambda **_: True,
            audit_sink=audit.append,
        )
        result = gateway.retrieve("query", principal_id="agent-1")
        self.assertEqual(result.records, (item,))
        self.assertEqual(len(audit), 1)
        self.assertEqual(audit[0].action, "memory.read")
        self.assertTrue(audit[0].allowed)
        self.assertEqual(audit[0].principal_id, "agent-1")

    def test_audit_sink_failure_fails_closed(self):
        item = record("m-1")
        gateway = AuthorizedMemoryGateway(
            memory=FakeMemory([item]),
            read_authorizer=lambda **_: True,
            audit_sink=lambda _: (_ for _ in ()).throw(RuntimeError("audit unavailable")),
        )
        result = gateway.retrieve("query", principal_id="agent-1")
        self.assertEqual(result.records, ())
        self.assertEqual(result.denied_count, 1)


if __name__ == "__main__":
    unittest.main()
