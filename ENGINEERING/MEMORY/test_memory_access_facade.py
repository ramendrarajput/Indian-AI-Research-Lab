"""Tests for the narrow policy-gated Memory facade."""
import unittest
from types import SimpleNamespace

from ENGINEERING.MEMORY.memory_access_facade import MemoryAccessFacade
from ENGINEERING.MEMORY.memory_classification import MemoryClassification
from ENGINEERING.MEMORY.memory_record import MemoryRecord
from ENGINEERING.AGENTS.ORCHESTRATION.verified_memory_gateway import VerifiedExecutionRecord, HMACProvenanceKeyring


class FakeLongTerm:
    def __init__(self, records):
        self.records = records

    def recall(self, query):
        return list(self.records)


class FakeMemoryEngine:
    def __init__(self):
        self.long_term = FakeLongTerm([
            MemoryRecord(
                uid="mem-1",
                classification=MemoryClassification.INTERNAL,
                metadata={},
                content="approved",
            )
        ])
        self.stored = []

    def update_memory(self, record):
        for index, existing in enumerate(self.long_term.records):
            if existing.uid == record.uid:
                self.long_term.records[index] = record
                return record
        return None

    def get_long_term_by_uid(self, uid):
        return next((item for item in self.long_term.records if item.uid == uid), None)

    def delete_memory(self, uid):
        before = len(self.long_term.records)
        self.long_term.records = [item for item in self.long_term.records if item.uid != uid]
        return len(self.long_term.records) < before

    def remember_verified(self, content, **kwargs):
        self.stored.append((content, kwargs))
        return "mem-new"

    def summary(self):
        return {"working": 0, "session": 0, "long_term": len(self.long_term.records)}


class MemoryAccessFacadeTests(unittest.TestCase):
    def make_facade(self, memory=None):
        memory = memory or FakeMemoryEngine()
        audit = []
        facade = MemoryAccessFacade(
            memory=memory,
            principal_id="runtime-agent-7",
            read_authorizer=lambda **_: True,
            write_authorizer=lambda **_: True,
            audit_sink=audit.append,
            mutation_authorizer=lambda **_: True,
            mutation_audit=audit.append,
            write_audit_sink=audit.append,
            provenance_keyring=HMACProvenanceKeyring(keys={"facade-test-v1": b"F" * 32}, active_key_id="facade-test-v1"),
        )
        return facade, memory, audit

    def test_retrieve_returns_authorized_records_and_audits(self):
        facade, _, audit = self.make_facade()
        result = facade.retrieve("approved")
        self.assertEqual([item.uid for item in result.records], ["mem-1"])
        self.assertEqual(len(audit), 1)
        self.assertEqual(audit[0].principal_id, "runtime-agent-7")

    def test_verified_write_uses_gateway(self):
        facade, memory, _ = self.make_facade()
        record = VerifiedExecutionRecord(
            task_id="task-8",
            agent_name="research-agent",
            output="validated finding",
            verified=True,
            authorization_reference="auth-8",
            source_provenance="test-suite",
            classification=MemoryClassification.CONFIDENTIAL,
        )
        result = facade.store_verified(record)
        self.assertTrue(result.stored)
        self.assertEqual(result.memory_reference, "mem-new")
        self.assertEqual(memory.stored[0][1]["classification"], MemoryClassification.CONFIDENTIAL)

    def test_summary_exposes_counts_not_raw_memory_handles(self):
        facade, _, _ = self.make_facade()
        self.assertEqual(facade.summary()["long_term"], 1)
        self.assertFalse(hasattr(facade, "memory"))
        self.assertFalse(hasattr(facade, "long_term"))
        self.assertFalse(hasattr(facade, "storage"))

    def test_update_requires_authorization_and_records_audit(self):
        facade, memory, audit = self.make_facade()
        existing = memory.long_term.records[0]
        record = MemoryRecord(
            uid=existing.uid,
            classification=existing.classification,
            metadata=dict(existing.metadata),
            content="updated",
        )
        updated = facade.update(record)
        self.assertEqual(updated.content, "updated")
        self.assertEqual(audit[-1].action, "memory.update")
        self.assertEqual(audit[-1].outcome, "success")

    def test_delete_requires_authorization_and_records_audit(self):
        facade, memory, audit = self.make_facade()
        self.assertTrue(facade.delete("mem-1"))
        self.assertIsNone(memory.get_long_term_by_uid("mem-1"))
        self.assertEqual(audit[-1].action, "memory.delete")
        self.assertEqual(audit[-1].outcome, "success")

    def test_denied_mutation_does_not_change_memory(self):
        memory = FakeMemoryEngine()
        audit = []
        facade = MemoryAccessFacade(
            memory=memory,
            principal_id="runtime-agent-7",
            read_authorizer=lambda **_: True,
            write_authorizer=lambda **_: True,
            audit_sink=audit.append,
            mutation_authorizer=lambda **_: False,
            mutation_audit=audit.append,
            write_audit_sink=audit.append,
            provenance_keyring=HMACProvenanceKeyring(keys={"facade-test-v1": b"F" * 32}, active_key_id="facade-test-v1"),
        )
        with self.assertRaises(PermissionError):
            facade.delete("mem-1")
        self.assertIsNotNone(memory.get_long_term_by_uid("mem-1"))
        self.assertEqual(audit[-1].outcome, "denied")

    def test_mutation_audit_failure_blocks_update(self):
        memory = FakeMemoryEngine()
        existing = memory.long_term.records[0]
        record = MemoryRecord(
            uid=existing.uid,
            classification=existing.classification,
            metadata=dict(existing.metadata),
            content="must not persist",
        )
        def broken_audit(_):
            raise OSError("audit unavailable")
        facade = MemoryAccessFacade(
            memory=memory,
            principal_id="runtime-agent-7",
            read_authorizer=lambda **_: True,
            write_authorizer=lambda **_: True,
            audit_sink=lambda _: None,
            mutation_authorizer=lambda **_: True,
            mutation_audit=broken_audit,
            write_audit_sink=lambda _: None,
            provenance_keyring=HMACProvenanceKeyring(keys={"facade-test-v1": b"F" * 32}, active_key_id="facade-test-v1"),
        )
        with self.assertRaises(OSError):
            facade.update(record)
        self.assertEqual(memory.get_long_term_by_uid("mem-1").content, "approved")

    def test_classification_cannot_be_downgraded_by_update(self):
        facade, memory, audit = self.make_facade()
        existing = memory.long_term.records[0]
        existing.classification = MemoryClassification.RESTRICTED
        record = MemoryRecord(
            uid=existing.uid,
            classification=MemoryClassification.INTERNAL,
            metadata={},
            content="attempted downgrade",
        )
        with self.assertRaises(PermissionError):
            facade.update(record)
        self.assertEqual(memory.get_long_term_by_uid("mem-1").classification, MemoryClassification.RESTRICTED)
        self.assertEqual(audit, [])

    def test_read_returns_detached_copy_not_mutable_storage_object(self):
        facade, memory, _ = self.make_facade()
        returned = facade.retrieve("approved").records[0]
        self.assertIsNot(returned, memory.get_long_term_by_uid("mem-1"))
        returned.content = "tampered outside facade"
        self.assertEqual(memory.get_long_term_by_uid("mem-1").content, "approved")

    def test_invalid_runtime_principal_rejected(self):
        with self.assertRaises(ValueError):
            MemoryAccessFacade(
                memory=FakeMemoryEngine(),
                principal_id=" ",
                read_authorizer=lambda **_: True,
                write_authorizer=lambda **_: True,
                audit_sink=lambda _: None,
                mutation_authorizer=lambda **_: True,
                mutation_audit=lambda _: None,
            )


if __name__ == "__main__":
    unittest.main()
