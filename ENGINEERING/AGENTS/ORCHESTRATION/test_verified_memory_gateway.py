"""Security tests for the verified execution memory gateway."""
import unittest
from unittest.mock import patch

from ENGINEERING.AGENTS.ORCHESTRATION.verified_memory_gateway import (
    MemoryClassification,
    MemoryWriteAuditRecord,
    SQLiteMemoryWriteAuditStore,
    VerifiedExecutionRecord,
    VerifiedMemoryGateway,
)


class FakeMemory:
    def __init__(self):
        self.writes = []

    def store(self, content, *, metadata):
        self.writes.append((content, dict(metadata)))
        return "memory-ref-1"


class VerifiedMemoryGatewayTests(unittest.TestCase):
    def setUp(self):
        self.memory = FakeMemory()
        self.calls = []
        self.audit = []
        self.gateway = VerifiedMemoryGateway(
            memory=self.memory,
            write_authorizer=lambda **kwargs: self.calls.append(kwargs) or True,
            write_audit_sink=self.audit.append,
            principal_id="agent:test",
        )

    def make_record(self, **overrides):
        values = dict(
            task_id="task-1",
            agent_name="research-agent",
            output={"answer": 42},
            verified=True,
            authorization_reference="sael-decision-17",
            source_provenance="source://report-1",
            classification=MemoryClassification.INTERNAL,
            metadata={"trust_level": "UNTRUSTED", "task_id": "spoofed"},
        )
        values.update(overrides)
        return VerifiedExecutionRecord(**values)

    def test_verified_authorized_record_is_stored_with_protected_metadata(self):
        result = self.gateway.store_verified(self.make_record())
        self.assertTrue(result.stored)
        self.assertEqual(result.memory_reference, "memory-ref-1")
        self.assertEqual(len(self.memory.writes), 1)
        metadata = self.memory.writes[0][1]
        self.assertEqual(metadata["trust_level"], "VERIFIED")
        self.assertEqual(metadata["task_id"], "task-1")
        self.assertEqual(metadata["authorization_reference"], "sael-decision-17")
        self.assertEqual(self.calls[0]["action"], "memory.write")

    def test_unverified_record_never_reaches_authorizer_or_memory(self):
        result = self.gateway.store_verified(self.make_record(verified=False))
        self.assertFalse(result.stored)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.memory.writes, [])

    def test_denied_or_exceptional_authorization_fails_closed(self):
        denied = VerifiedMemoryGateway(
            memory=self.memory, write_authorizer=lambda **_: False,
            write_audit_sink=self.audit.append, principal_id="agent:test"
        )
        self.assertFalse(denied.store_verified(self.make_record()).stored)
        exceptional = VerifiedMemoryGateway(
            memory=self.memory,
            write_authorizer=lambda **_: (_ for _ in ()).throw(RuntimeError("policy offline")),
            write_audit_sink=self.audit.append, principal_id="agent:test",
        )
        self.assertFalse(exceptional.store_verified(self.make_record()).stored)
        self.assertEqual(self.memory.writes, [])

    def test_invalid_provenance_and_classification_are_rejected(self):
        self.assertFalse(self.gateway.store_verified(self.make_record(source_provenance=" ")).stored)
        self.assertFalse(self.gateway.store_verified(self.make_record(classification="PUBLIC")).stored)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.memory.writes, [])

    def test_native_brahma_memory_engine_persists_memory_record(self):
        from ENGINEERING.MEMORY.memory_engine import MemoryEngine
        from ENGINEERING.MEMORY.memory_type import MemoryType

        class FakeLongTerm:
            def __init__(self):
                self.records = []
                self.storage = self
            def load_all(self):
                return []
            def load(self, records):
                self.records.extend(records)
                return self.records
            def add(self, record):
                self.records.append(record)
                return record

        with patch("ENGINEERING.MEMORY.memory_engine.LongTermMemory", FakeLongTerm):
            engine = MemoryEngine()
        result = VerifiedMemoryGateway(
            memory=engine, write_authorizer=lambda **_: True,
            write_audit_sink=self.audit.append, principal_id="agent:test",
        ).store_verified(self.make_record())
        self.assertTrue(result.stored)
        self.assertEqual(len(engine.long_term.records), 1)
        saved = engine.long_term.records[0]
        self.assertEqual(saved.category, MemoryType.EXPERIENCE)
        self.assertEqual(saved.metadata["task_id"], "task-1")
        self.assertEqual(saved.metadata["trust_level"], "VERIFIED")
        self.assertIn('"answer": 42', saved.content)


    def test_missing_audit_sink_blocks_memory_write(self):
        gateway = VerifiedMemoryGateway(
            memory=self.memory, write_authorizer=lambda **_: True,
            principal_id="agent:test",
        )
        result = gateway.store_verified(self.make_record())
        self.assertFalse(result.stored)
        self.assertEqual(self.memory.writes, [])

    def test_audit_intent_failure_blocks_memory_write(self):
        def broken(_):
            raise OSError("audit unavailable")
        gateway = VerifiedMemoryGateway(
            memory=self.memory, write_authorizer=lambda **_: True,
            write_audit_sink=broken, principal_id="agent:test",
        )
        result = gateway.store_verified(self.make_record())
        self.assertFalse(result.stored)
        self.assertEqual(self.memory.writes, [])

    def test_successful_write_has_pending_and_stored_audit(self):
        result = self.gateway.store_verified(self.make_record())
        self.assertTrue(result.stored)
        self.assertEqual([r.outcome for r in self.audit], ["pending", "stored"])

    def test_terminal_audit_failure_returns_ambiguous_result_without_retry(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            durable_store = SQLiteMemoryWriteAuditStore(Path(directory) / "audit.db")

            class FailingTerminalAudit:
                def __call__(self, record):
                    if record.outcome == "stored":
                        raise OSError("audit database unavailable")
                    durable_store(record)

                def has_unresolved_pending(self, task_id):
                    return durable_store.has_unresolved_pending(task_id)

            gateway = VerifiedMemoryGateway(
                memory=self.memory, write_authorizer=lambda **_: True,
                write_audit_sink=FailingTerminalAudit(), principal_id="agent:test",
            )
            result = gateway.store_verified(self.make_record())
            self.assertFalse(result.stored)
            self.assertIsNotNone(result.memory_reference)
            self.assertIn("reconciliation required", result.reason)
            self.assertEqual(len(self.memory.writes), 1)
            self.assertTrue(durable_store.has_unresolved_pending("task-1"))

            retry = gateway.store_verified(self.make_record())
            self.assertFalse(retry.stored)
            self.assertIn("reconciliation required", retry.reason)
            self.assertEqual(len(self.memory.writes), 1)

    def test_sqlite_write_audit_persists_across_reopen(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "write-audit.db"
            store = SQLiteMemoryWriteAuditStore(path)
            result = VerifiedMemoryGateway(
                memory=self.memory, write_authorizer=lambda **_: True,
                write_audit_sink=store, principal_id="agent:test",
            ).store_verified(self.make_record())
            self.assertTrue(result.stored)
            records = SQLiteMemoryWriteAuditStore(path).list_records(task_id="task-1")
            self.assertEqual([item.outcome for item in records], ["stored", "pending"])

    def test_memory_adapter_failure_is_reported_without_false_success(self):
        class BrokenMemory:
            def store(self, content, *, metadata):
                raise OSError("disk unavailable")
        gateway = VerifiedMemoryGateway(
            memory=BrokenMemory(), write_authorizer=lambda **_: True,
            write_audit_sink=self.audit.append, principal_id="agent:test",
        )
        result = gateway.store_verified(self.make_record())
        self.assertFalse(result.stored)
        self.assertIn("failed", result.reason)


if __name__ == "__main__":
    unittest.main()
