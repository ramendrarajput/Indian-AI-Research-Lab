"""Tests for the narrow policy-gated Memory facade."""
import unittest
from types import SimpleNamespace

from ENGINEERING.MEMORY.memory_access_facade import MemoryAccessFacade
from ENGINEERING.MEMORY.memory_classification import MemoryClassification
from ENGINEERING.AGENTS.ORCHESTRATION.verified_memory_gateway import VerifiedExecutionRecord


class FakeLongTerm:
    def __init__(self, records):
        self.records = records

    def recall(self, query):
        return list(self.records)


class FakeMemoryEngine:
    def __init__(self):
        self.long_term = FakeLongTerm([
            SimpleNamespace(
                uid="mem-1",
                classification=MemoryClassification.INTERNAL,
                metadata={},
                content="approved",
            )
        ])
        self.stored = []
    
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

    def test_invalid_runtime_principal_rejected(self):
        with self.assertRaises(ValueError):
            MemoryAccessFacade(
                memory=FakeMemoryEngine(),
                principal_id=" ",
                read_authorizer=lambda **_: True,
                write_authorizer=lambda **_: True,
                audit_sink=lambda _: None,
            )


if __name__ == "__main__":
    unittest.main()
